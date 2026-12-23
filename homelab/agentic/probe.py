#!/usr/bin/env python3
"""
probe.py — detect which coding-agent tooling is installed on THIS host and whether the
workspace is correctly wired to the agentic folder, then write the result to
`homelab/agentic/status/<hostname>.json` so the rpi webapp can display it.

Why per-host: the webapp runs on rpi and the workspace lives on opti, but a coding agent
(Claude Code, Codex, Cursor, ...) runs on whatever workstation you're at (e.g. tux). Only
that host can see its own installed tooling, so each host drops its own status file. The
files live under the (mounted) agentic folder, so the webapp reads them without reaching
back across machines.

Tool detection is a **modular registry** (DETECTORS below): add a dict to support a new
tool. Wiring checks are file-based against the repo root, so they're accurate on any host
that can see the workspace.

Usage:
  python3 homelab/agentic/probe.py                 # detect + write status/<host>.json
  python3 homelab/agentic/probe.py --print         # print, don't write
  python3 homelab/agentic/probe.py --wire claude   # create the Claude wiring, then re-probe
"""

import json
import os
import re
import shutil
import socket
import subprocess
import sys
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))   # homelab/agentic -> repo root
STATUS_DIR = os.path.join(HERE, "status")
AGENTIC_REL = "homelab/agentic"

CANONICAL_BASENAMES = ("ptm4",)
EXPECTED_REMOTE = "github.com/ptm4/ptm4"


# ── helpers ─────────────────────────────────────────────────────────────────────

def sh(*args):
    try:
        out = subprocess.run(args, capture_output=True, text=True, timeout=8)
        return (out.returncode, (out.stdout or out.stderr).strip())
    except Exception as e:
        return (127, str(e))


def which(cmd):
    return shutil.which(cmd)


def skill_names():
    d = os.path.join(REPO_ROOT, AGENTIC_REL, "skills")
    if not os.path.isdir(d):
        return []
    return sorted(n for n in os.listdir(d) if os.path.isdir(os.path.join(d, n)))


def rule_names():
    """Standing rules, as bare filenames. These become .claude/rules/<name>, which
    Claude Code auto-loads every session (a rule without `paths:` frontmatter loads
    unconditionally), so this is the always-on context layer of the harness."""
    d = os.path.join(REPO_ROOT, AGENTIC_REL, "rules")
    if not os.path.isdir(d):
        return []
    return sorted(n for n in os.listdir(d) if n.endswith(".md"))


def hook_specs():
    """The harness hooks we wire into .claude/settings.json.

    Kept here (rather than only in settings.json) so `--wire claude` can rebuild the
    harness from scratch — settings.json and the whole .claude/ tree are gitignored and
    have been lost once already.
    """
    hooks_rel = f"{AGENTIC_REL}/harness/hooks"

    def run(script):
        # One command for both boots of the workstation, which share this checkout.
        # `python3` cannot be named directly: on Windows it is the Microsoft Store
        # stub, which prints "Python was not found" and exits 49, and a hook that
        # fails that way stops enforcing without blocking anything (found 2026-12-17:
        # the guard had been dead on ptm). So run the script under each name in turn
        # and move on only when the interpreter itself was absent: 49 is that stub,
        # 127 is "command not found". Neither reads stdin, so the payload is still
        # there for the next one. Any other exit code is the script's own and is
        # passed through. Deliberately no "does it start" probe first: a process
        # spawn costs ~300 ms on Windows and the guard runs before every tool call.
        path = f'"$CLAUDE_PROJECT_DIR/{hooks_rel}/{script}"'
        return (f'for p in python python3 py; do "$p" {path}; rc=$?; '
                'case $rc in 49|127) ;; *) exit $rc ;; esac; done; '
                f'echo "{script}: no working python on PATH" >&2; exit 1')

    return {
        # Layer 2 — deterministic context injection. Cannot block; just guarantees the
        # homelab facts are present without the agent spending calls to discover them.
        "SessionStart": [{
            "hooks": [{
                "type": "command",
                "command": run("session-context.py"),
            }],
        }],
        # Layer 3 — real enforcement. Returns permissionDecision:"deny" for the
        # known-wrong actions, and injects a runbook pointer when a host is named.
        "PreToolUse": [{
            "matcher": "Bash|Edit|Write|NotebookEdit",
            "hooks": [{
                "type": "command",
                "command": run("homelab-guard.py"),
            }],
        }],
    }


def check(_id, label, ok, detail=""):
    return {"id": _id, "label": label, "status": "pass" if ok else "fail", "detail": detail}


# ── modular tool detectors ──────────────────────────────────────────────────────
# Each detector: detect() -> {installed, version, path, extra}; wire_checks() -> [check,...]
# wire() -> (changed:bool, msg) is optional (only implemented where wiring is supported).

def _claude_detect():
    p = which("claude")
    ver = None
    if p:
        rc, out = sh("claude", "--version")
        if rc == 0:
            m = re.search(r"[\d.]+", out)
            ver = m.group(0) if m else out
    return {"installed": bool(p), "version": ver, "path": p, "extra": {}}


def _claude_wire_checks():
    checks = []
    # 1. CLAUDE.md pointing at agentic
    claude_md = os.path.join(REPO_ROOT, "CLAUDE.md")
    has_md = os.path.exists(claude_md)
    refs = has_md and (AGENTIC_REL in open(claude_md, encoding="utf-8", errors="ignore").read())
    checks.append(check("claude_md", "CLAUDE.md directs Claude to homelab/agentic",
                        refs, "present & references agentic" if refs else
                        ("CLAUDE.md exists but no agentic reference" if has_md else "no CLAUDE.md")))
    # 2. .claude/skills discovery entries for each agentic skill
    names = skill_names()
    skills_dir = os.path.join(REPO_ROOT, ".claude", "skills")
    present = [n for n in names if os.path.exists(os.path.join(skills_dir, n, "SKILL.md"))]
    ok = names and len(present) == len(names)
    checks.append(check("claude_skills", ".claude/skills registers all agentic skills",
                        ok, f"{len(present)}/{len(names)} discoverable" +
                        ("" if ok else f" (missing: {sorted(set(names)-set(present))})")))
    # 3. .claude/rules copies — the always-on context layer
    rnames = rule_names()
    rules_dir = os.path.join(REPO_ROOT, ".claude", "rules")
    rpresent = [n for n in rnames if os.path.exists(os.path.join(rules_dir, n))]
    rok = bool(rnames) and len(rpresent) == len(rnames)
    checks.append(check("claude_rules", ".claude/rules registers all agentic rules",
                        rok, f"{len(rpresent)}/{len(rnames)} auto-loaded" +
                        ("" if rok else f" (missing: {sorted(set(rnames)-set(rpresent))})")))
    # 4. settings present
    sl = os.path.join(REPO_ROOT, ".claude", "settings.local.json")
    checks.append(check("claude_settings", ".claude settings present", os.path.exists(sl),
                        "settings.local.json found" if os.path.exists(sl) else "none"))
    # 5. harness hooks actually wired — the only layer that can *enforce* anything, so
    #    drift here silently downgrades the harness to advice.
    settings = os.path.join(REPO_ROOT, ".claude", "settings.json")
    wired_events = []
    try:
        with open(settings, encoding="utf-8") as f:
            conf = json.load(f)
        for event in hook_specs():
            entries = conf.get("hooks", {}).get(event) or []
            joined = json.dumps(entries)
            if "harness/hooks" in joined:
                wired_events.append(event)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    want = list(hook_specs())
    hok = len(wired_events) == len(want)
    checks.append(check("claude_hooks", "harness hooks wired in .claude/settings.json", hok,
                        f"{len(wired_events)}/{len(want)} events wired" +
                        ("" if hok else f" (missing: {sorted(set(want)-set(wired_events))})")))
    # 6. the hook scripts exist and are syntactically valid — a hook that crashes is a
    #    hook that silently stops enforcing.
    missing_scripts = []
    hooks_dir = os.path.join(REPO_ROOT, AGENTIC_REL, "harness", "hooks")
    for script in ("session-context.py", "homelab-guard.py"):
        p = os.path.join(hooks_dir, script)
        if not os.path.exists(p):
            missing_scripts.append(script)
            continue
        rc, _ = sh(sys.executable, "-m", "py_compile", p)
        if rc != 0:
            missing_scripts.append(f"{script} (syntax error)")
    checks.append(check("claude_hook_scripts", "harness hook scripts present & valid",
                        not missing_scripts,
                        "ok" if not missing_scripts else f"problem: {missing_scripts}"))
    # 7. the homelab MCP server — .mcp.json is committed (unlike .claude/, it is not
    #    gitignored), so this checks the file rather than materializing it. Whether the
    #    server is actually up is reported as detail, never as a failure: opti being
    #    down is an operational fact, not workspace drift.
    checks.append(_claude_mcp_check())
    return checks


MCP_CONFIG_REL = ".mcp.json"
MCP_SERVER_NAME = "homelab"


def _claude_mcp_check():
    path = os.path.join(REPO_ROOT, MCP_CONFIG_REL)
    try:
        with open(path, encoding="utf-8") as f:
            conf = json.load(f)
    except FileNotFoundError:
        return check("claude_mcp", f"{MCP_CONFIG_REL} registers the homelab MCP server",
                     False, "no .mcp.json")
    except (json.JSONDecodeError, OSError) as e:
        return check("claude_mcp", f"{MCP_CONFIG_REL} registers the homelab MCP server",
                     False, f"unreadable: {e}")

    server = (conf.get("mcpServers") or {}).get(MCP_SERVER_NAME)
    if not server:
        return check("claude_mcp", f"{MCP_CONFIG_REL} registers the homelab MCP server",
                     False, f"no '{MCP_SERVER_NAME}' entry")
    # A url entry without `type` is treated as a config error by Claude Code and the
    # server is skipped silently — worth catching here rather than wondering why the
    # tools never appear.
    if not server.get("type"):
        return check("claude_mcp", f"{MCP_CONFIG_REL} registers the homelab MCP server",
                     False, "entry has no 'type' (Claude Code skips it silently)")

    detail = f"{server.get('type')} {server.get('url', '')}"
    if "${" in json.dumps(server.get("headers") or {}):
        # The token is expanded from the environment; without it every call 401s.
        if not os.environ.get("HL_DB_TOKEN"):
            detail += " — HL_DB_TOKEN not set in this shell"
    detail += f"; {_mcp_reachable(server.get('url'))}"
    return check("claude_mcp", f"{MCP_CONFIG_REL} registers the homelab MCP server",
                 True, detail)


def _mcp_reachable(url):
    """One-second liveness probe, reported as detail only. Never blocks the report."""
    if not url:
        return "no url"
    try:
        import socket
        from urllib.parse import urlparse
        parsed = urlparse(url)
        host = parsed.hostname
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        with socket.create_connection((host, port), timeout=1.0):
            return f"reachable at {host}:{port}"
    except OSError:
        return "not reachable (opti down or service stopped)"


def _claude_wire():
    """Create the wiring so Claude actually uses the agentic folder. Idempotent."""
    changed = []
    # ── CLAUDE.md pointer ──────────────────────────────────────────────────────
    # Delimited by start+end markers and rewritten in place, so the block can be
    # *updated*. The previous version only appended when the marker was absent, which
    # meant a stale block could never be corrected.
    claude_md = os.path.join(REPO_ROOT, "CLAUDE.md")
    marker, end_marker = "<!-- agentic-workspace -->", "<!-- /agentic-workspace -->"
    block = (
        f"{marker}\n"
        "# Agentic workspace\n\n"
        "This repo's agent operating material lives under `homelab/agentic/` and is the\n"
        "authoritative source for skills, rules, and runbooks. All of it is materialized\n"
        "into `.claude/` by `homelab/agentic/probe.py --wire claude`.\n\n"
        "- **Rules** — `homelab/agentic/rules/*.md`, copied to `.claude/rules/` and\n"
        "  therefore **auto-loaded every session**. Start with `01-homelab-context.md`:\n"
        "  it already carries the host table, both SSH key regimes, and where the repo\n"
        "  lives, so you should not need to grep for any of that.\n"
        "- **Skills** — `homelab/agentic/skills/<name>/SKILL.md`. When a task matches a\n"
        "  skill, follow that SKILL.md. Discovery copies land in `.claude/skills/`.\n"
        "- **Runbooks** — `homelab/agentic/runbooks/*.md` are per-host/subsystem reference,\n"
        "  read on demand when the always-on context isn't enough.\n"
        "- **Generated** — `homelab/agentic/generated/*.md` is regenerated nightly *on opti*\n"
        "  and is not in git. The local copy is only as fresh as the last\n"
        "  `probe.py --wire claude` (check each file's `Generated:` line), or use the\n"
        "  homelab MCP's `hl_search_docs`, which reads opti's copy. Prefer either over\n"
        "  re-probing a host.\n"
        "- **Harness** — `homelab/agentic/harness/README.md` explains the hooks that inject\n"
        "  that context and enforce the standing rules.\n\n"
        "See `homelab/agentic/workspace.json` for the machine-readable manifest.\n"
        f"{end_marker}\n"
    )
    existing = open(claude_md, encoding="utf-8").read() if os.path.exists(claude_md) else ""
    if marker in existing and end_marker in existing:
        head, _, rest = existing.partition(marker)
        _, _, tail = rest.partition(end_marker)
        updated = head + block.rstrip("\n") + tail
    elif marker in existing:
        # Legacy un-delimited block: replace from the marker to the end of file.
        updated = existing.partition(marker)[0] + block
    else:
        updated = (existing + ("\n" if existing and not existing.endswith("\n") else "")
                   + ("\n" if existing else "") + block)
    if updated != existing:
        with open(claude_md, "w", encoding="utf-8") as f:
            f.write(updated)
        changed.append("CLAUDE.md")

    # ── .claude/skills + .claude/rules (copies — symlinks need admin on NTFS, fail on CIFS) ──
    src = os.path.join(REPO_ROOT, AGENTIC_REL, "skills")
    dst = os.path.join(REPO_ROOT, ".claude", "skills")
    os.makedirs(dst, exist_ok=True)
    for name in skill_names():
        s, d = os.path.join(src, name), os.path.join(dst, name)
        if os.path.exists(d):
            shutil.rmtree(d)
        shutil.copytree(s, d)
        changed.append(f".claude/skills/{name}")
    # Prune copies whose source was removed or renamed — .claude/ holds only generated
    # copies, so an orphan here is a stale skill still being offered every session.
    for name in os.listdir(dst):
        if os.path.isdir(os.path.join(dst, name)) and name not in skill_names():
            shutil.rmtree(os.path.join(dst, name))
            changed.append(f".claude/skills/{name} (pruned)")

    rsrc = os.path.join(REPO_ROOT, AGENTIC_REL, "rules")
    rdst = os.path.join(REPO_ROOT, ".claude", "rules")
    if rule_names():
        os.makedirs(rdst, exist_ok=True)
    for name in rule_names():
        shutil.copyfile(os.path.join(rsrc, name), os.path.join(rdst, name))
        changed.append(f".claude/rules/{name}")
    # Same for rules: an orphaned rule keeps auto-loading into every session.
    if os.path.isdir(rdst):
        for name in os.listdir(rdst):
            if name.endswith(".md") and name not in rule_names():
                os.remove(os.path.join(rdst, name))
                changed.append(f".claude/rules/{name} (pruned)")

    # ── hooks into .claude/settings.json ──────────────────────────────────────────
    # Merge, never replace: only our harness entries are managed here, so any hook or
    # setting added by hand survives. Identified by the "harness/hooks" path.
    settings_path = os.path.join(REPO_ROOT, ".claude", "settings.json")
    try:
        with open(settings_path, encoding="utf-8") as f:
            conf = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        conf = {}
    before = json.dumps(conf, sort_keys=True)
    conf.setdefault("hooks", {})
    for event, entries in hook_specs().items():
        others = [e for e in (conf["hooks"].get(event) or [])
                  if "harness/hooks" not in json.dumps(e)]
        conf["hooks"][event] = others + entries
    if json.dumps(conf, sort_keys=True) != before:
        os.makedirs(os.path.dirname(settings_path), exist_ok=True)
        tmp = settings_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(conf, f, indent=2)
            f.write("\n")
        os.replace(tmp, settings_path)
        changed.append(".claude/settings.json (hooks)")

    # ── generated docs: pull opti's copy (not in git; see _pull_generated) ─────────
    pulled = _pull_generated()
    if pulled:
        changed.append(pulled)

    return (bool(changed), "wired: " + ", ".join(changed) if changed else "already wired")


# opti regenerates homelab/agentic/generated/*.md nightly (gen-agentic-docs.py at 00:20,
# ingest.py's daily maintenance) into its deploy snapshot. That copy is the only source:
# the folder is gitignored and opti-deploy.yml's rsync excludes it. Until 2026-11 it was
# tracked, went stale in September, and every deploy copied the stale files back over
# opti's fresh ones.
OPTI_GENERATED_DIR = "/srv/red/fs/ptm/repo/ptm4/homelab/agentic/generated"


def _pull_generated():
    """Copy opti's generated/*.md into this working copy. Never fatal: returns a short
    status string for the wire summary, or None when there was nothing to do."""
    import io
    import tarfile
    if socket.gethostname().split(".")[0].lower() == "opti":
        return None                      # opti's snapshot already IS the source
    ssh = which("ssh")
    if not ssh:
        return "generated docs NOT refreshed (no ssh client)"
    try:
        out = subprocess.run(
            [ssh, "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "opti",
             f"tar -C {OPTI_GENERATED_DIR} -cf - ."],
            capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"generated docs NOT refreshed (ssh opti failed: {e})"
    if out.returncode != 0 or not out.stdout:
        err = (out.stderr or b"").decode("utf-8", "replace").strip().splitlines()
        return f"generated docs NOT refreshed (ssh opti: {err[-1] if err else 'exit ' + str(out.returncode)})"
    dst = os.path.join(REPO_ROOT, AGENTIC_REL, "generated")
    os.makedirs(dst, exist_ok=True)
    names = []
    with tarfile.open(fileobj=io.BytesIO(out.stdout)) as tar:
        for m in tar.getmembers():
            name = os.path.basename(m.name)
            # flat *.md regular files only; never follow a path out of generated/
            if not m.isfile() or not name.endswith(".md") or m.name.strip("./") != name:
                continue
            data = tar.extractfile(m).read()
            tmp = os.path.join(dst, name + ".tmp")
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, os.path.join(dst, name))
            names.append(name)
    return f"generated docs pulled from opti ({len(names)}: {', '.join(sorted(names))})" if names \
        else "generated docs NOT refreshed (opti returned no .md files)"


def _codex_detect():
    p = which("codex")
    ver = None
    if p:
        rc, out = sh("codex", "--version")
        ver = re.search(r"[\d.]+", out).group(0) if (rc == 0 and re.search(r"[\d.]+", out)) else None
    return {"installed": bool(p), "version": ver, "path": p, "extra": {}}


def _codex_wire_checks():
    agents_md = os.path.join(REPO_ROOT, "AGENTS.md")
    refs = os.path.exists(agents_md) and (AGENTIC_REL in open(agents_md, encoding="utf-8", errors="ignore").read())
    return [check("codex_agents_md", "AGENTS.md directs Codex to homelab/agentic", refs,
                  "present & references agentic" if refs else "not wired (Phase 2)")]


def _cursor_detect():
    p = which("cursor") or which("cursor-agent")
    return {"installed": bool(p), "version": None, "path": p, "extra": {}}


def _cursor_wire_checks():
    rules_dir = os.path.join(REPO_ROOT, ".cursor", "rules")
    ok = os.path.isdir(rules_dir) and any(
        AGENTIC_REL in open(os.path.join(rules_dir, f), encoding="utf-8", errors="ignore").read()
        for f in os.listdir(rules_dir)
    ) if os.path.isdir(rules_dir) else False
    return [check("cursor_rules", ".cursor/rules reference homelab/agentic", ok,
                  "wired" if ok else "not wired (Phase 2)")]


DETECTORS = {
    "claude": {"label": "Claude Code", "detect": _claude_detect,
               "wire_checks": _claude_wire_checks, "wire": _claude_wire},
    "codex":  {"label": "Codex", "detect": _codex_detect,
               "wire_checks": _codex_wire_checks, "wire": None},
    "cursor": {"label": "Cursor", "detect": _cursor_detect,
               "wire_checks": _cursor_wire_checks, "wire": None},
}


# ── workspace check ─────────────────────────────────────────────────────────────

def workspace_status():
    root_real = os.path.realpath(REPO_ROOT)
    rc, remote = sh("git", "-C", REPO_ROOT, "remote", "get-url", "origin")
    remote_ok = rc == 0 and EXPECTED_REMOTE in remote
    return {
        "repo_root": REPO_ROOT,
        "repo_root_realpath": root_real,
        "basename_ok": os.path.basename(root_real.rstrip("/")) in CANONICAL_BASENAMES,
        "git_remote": remote if rc == 0 else None,
        "git_remote_ok": remote_ok,
        "agentic_dir_present": os.path.isdir(os.path.join(REPO_ROOT, AGENTIC_REL)),
    }


# ── build + write ───────────────────────────────────────────────────────────────

def build():
    tools = []
    for key, d in DETECTORS.items():
        info = d["detect"]()
        checks = d["wire_checks"]() if info["installed"] else []
        wired = bool(checks) and all(c["status"] == "pass" for c in checks)
        tools.append({
            "key": key, "name": d["label"], **info,
            "wireable": d.get("wire") is not None,
            "wiring": checks, "wired": wired if info["installed"] else None,
        })
    return {
        "host": socket.gethostname(),
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generated_by": "homelab/agentic/probe.py",
        "workspace": workspace_status(),
        "tools": tools,
    }


def main():
    argv = sys.argv[1:]
    if "--wire" in argv:
        i = argv.index("--wire")
        tool = argv[i + 1] if i + 1 < len(argv) else ""
        d = DETECTORS.get(tool)
        if not d or not d.get("wire"):
            print(f"no wiring available for tool '{tool}'"); sys.exit(2)
        changed, msg = d["wire"]()
        print(msg)
    data = build()
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    if "--print" in argv:
        sys.stdout.write(text); return
    os.makedirs(STATUS_DIR, exist_ok=True)
    out = os.path.join(STATUS_DIR, f"{data['host']}.json")
    with open(out, "w", encoding="utf-8") as f:
        f.write(text)
    inst = [t["name"] for t in data["tools"] if t["installed"]]
    print(f"wrote {out}")
    print(f"  host={data['host']} workspace_ok={data['workspace']['git_remote_ok']} installed={inst}")


if __name__ == "__main__":
    main()
