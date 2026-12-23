#!/usr/bin/env python3
"""
SessionStart hook — layer 2 of the harness (deterministic context injection).

Wired by `probe.py --wire claude` into .claude/settings.json.

WHAT THIS DELIBERATELY DOES NOT DO
----------------------------------
It does not re-state the host table, SSH keys, or repo location. Those are static, and
static facts belong in `rules/01-homelab-context.md`, which Claude Code already auto-loads
into every session via `.claude/rules/`. Injecting them here too would just pay for the
same tokens twice.

What a static file *cannot* do is tell you the state of the homelab right now. So this hook
contributes only the perishable part:

  - per-host status from the newest homelab-doctor report, and how old that report is
  - which hosts are currently degraded or unreachable (android is routinely offline)
  - a warning when the report is stale enough that it shouldn't be trusted

That is the whole justification for using a hook instead of another markdown file.

WHERE THE STATE COMES FROM
--------------------------
homelab-db on opti (`/api/status`, the same data as the `hl_status` MCP tool), over HTTP
with the `HL_DB_TOKEN` bearer token. That needs no mount, so it behaves the same on both
boots of the workstation. The older source, `homelab-doctor-latest.json` on a mount of
opti's pool, is kept as a fallback: it only ever existed on the Linux side, which is why
this hook reported "unavailable" on Windows until 2026-12-17.

FAILURE POSTURE
---------------
A hook that hangs delays every session start; a hook that crashes silently removes the
context it was supposed to guarantee. If opti is down the HTTP call or the mount read can
block. Everything here is therefore wrapped, and both happen in a daemon thread with a
hard timeout — on any problem we emit a short "live state unavailable" note and exit 0.
Never fail the session.

Contract: stdin = SessionStart JSON; stdout = {"hookSpecificOutput": {...}}; exit 0.
"""

import json
import os
import sys
import threading
import urllib.request
from datetime import datetime, timezone

# Primary source. Same host and token as the `homelab` MCP server in .mcp.json; an IP,
# not a name, so a Pi-hole outage doesn't also blind the hook.
STATUS_URL = os.environ.get("HL_DB_STATUS_URL", "http://192.168.1.11:9100/api/status")

# opti's pool, as seen from wherever Claude Code is running. Ordered by preference:
# the CIFS mount on tux, the container mount, then opti's own local path.
AGENT_LOG_DIRS = [
    "/home/ptm/opti/ptm/agent-logs",
    "/agent-logs",
    "/srv/red/fs/ptm/agent-logs",
]
READ_TIMEOUT_S = 2.0
# Past this, the report describes a homelab that may have moved on.
STALE_HOURS = 6


def _read_json(path, sink):
    try:
        with open(path, encoding="utf-8") as f:
            sink["data"] = json.load(f)
    except Exception as exc:  # noqa: BLE001 — any failure degrades identically
        sink["error"] = str(exc)


def read_with_timeout(path, timeout=READ_TIMEOUT_S):
    """Read JSON without ever blocking the session. A hung CIFS mount is the case that
    matters; the mount is `soft` so it should error out, but don't rely on that."""
    sink = {}
    t = threading.Thread(target=_read_json, args=(path, sink), daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        return None, "timed out (opti unreachable?)"
    return sink.get("data"), sink.get("error")


def _fetch_status(url, token, sink):
    try:
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
        # No proxy: this is a LAN address, and a configured proxy would only delay it.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=READ_TIMEOUT_S) as resp:
            sink["data"] = json.load(resp)
    except Exception as exc:  # noqa: BLE001 — any failure degrades identically
        sink["error"] = str(exc)


def fetch_status():
    """homelab-db's /api/status, or (None, reason). Bounded the same way as the file read."""
    token = os.environ.get("HL_DB_TOKEN", "")
    if not token:
        return None, "HL_DB_TOKEN not set"
    sink = {}
    t = threading.Thread(target=_fetch_status, args=(STATUS_URL, token, sink), daemon=True)
    t.start()
    t.join(READ_TIMEOUT_S + 0.5)
    if t.is_alive():
        return None, "homelab-db timed out (opti unreachable?)"
    data = sink.get("data")
    if isinstance(data, dict) and data.get("hosts"):
        return data, None
    return None, f"homelab-db: {sink.get('error') or 'unexpected response'}"


def find_report():
    for d in AGENT_LOG_DIRS:
        path = os.path.join(d, "homelab-doctor-latest.json")
        try:
            if not os.path.exists(path):
                continue
        except OSError:
            continue
        data, err = read_with_timeout(path)
        if data:
            return data, None
        if err:
            return None, err
    return None, "no homelab-doctor report found"


def age_phrase(run_at):
    try:
        when = datetime.fromisoformat(str(run_at).replace("Z", "+00:00"))
        hours = (datetime.now(timezone.utc) - when).total_seconds() / 3600
    except Exception:  # noqa: BLE001
        return None, None
    if hours < 1:
        return f"{int(hours * 60)}m ago", hours
    if hours < 48:
        return f"{hours:.0f}h ago", hours
    return f"{hours / 24:.0f}d ago", hours


def context_from_status(status):
    """Render homelab-db's /api/status. Hosts carry a one-line summary instead of the
    per-container list the report file has, so a degraded host shows that summary."""
    doctor = status.get("doctor") or {}
    age, hours = age_phrase(doctor.get("run_at"))
    header = f"**Homelab live state** — homelab-doctor: {doctor.get('summary') or 'no summary'}"
    if age:
        header += f" (report {age})"
    lines = [header]

    fine = []
    for h in status.get("hosts") or []:
        name, state = h.get("host", "?"), (h.get("status") or "unknown")
        if state == "ok":
            fine.append(name)
        else:
            detail = h.get("summary")
            lines.append(f"- **{name}: {state}**" + (f" — {detail}" if detail else ""))
    if fine:
        lines.insert(1, f"- Healthy: {', '.join(fine)}")

    down = [s.get("name", "?") for s in status.get("services") or [] if not s.get("up")]
    if down:
        lines.append(f"- **Services down:** {', '.join(down)}")

    # Criticals only: warns wait for the digest (rules/alerting.md), and the same
    # finding repeats once per collector run, so dedupe on the message.
    criticals = []
    for f in status.get("open_findings") or []:
        msg = str(f.get("message") or "").split(" | ")[0]
        if f.get("severity") == "critical" and msg and msg not in criticals:
            criticals.append(msg)
    for msg in criticals[:5]:
        lines.append(f"- **critical:** {msg[:200]}")
    if len(criticals) > 5:
        lines.append(f"- …and {len(criticals) - 5} more criticals (`hl_status`)")

    if hours is not None and hours > STALE_HOURS:
        lines.append(f"- ⚠ This report last ran {age} — re-run the homelab-doctor runner "
                     f"(or check live) before trusting per-host detail.")

    lines.append("- Static facts (hosts, SSH keys, repo location) are already loaded from "
                 "`.claude/rules/01-homelab-context.md` — don't grep for them.")
    return "\n".join(lines)


def build_context():
    status, db_err = fetch_status()
    if status:
        return context_from_status(status)

    report, err = find_report()
    if not report:
        err = f"{db_err}; {err}"
        return (f"**Homelab live state:** unavailable ({err}). "
                f"The static context in `.claude/rules/01-homelab-context.md` still applies; "
                f"treat per-host status as unknown and verify before relying on it.")

    lines = []
    age, hours = age_phrase(report.get("run_at"))
    summary = report.get("summary") or "no summary"
    header = f"**Homelab live state** — homelab-doctor: {summary}"
    if age:
        header += f" (report {age})"
    lines.append(header)

    degraded, fine = [], []
    for h in report.get("hosts") or []:
        name, status = h.get("host", "?"), (h.get("status") or "unknown")
        containers = h.get("metrics", {}).get("containers") or []
        down = [c.get("name") for c in containers
                if not str(c.get("status", "")).lower().startswith("up")]
        if status == "ok" and not down:
            fine.append(f"{name} ({len(containers)} containers up)" if containers else name)
        else:
            bit = f"**{name}: {status}**"
            if down:
                bit += f" — not up: {', '.join(n for n in down if n)}"
            degraded.append(bit)

    if fine:
        lines.append(f"- Healthy: {', '.join(fine)}")
    for d in degraded:
        lines.append(f"- {d}")

    if hours is not None and hours > STALE_HOURS:
        lines.append(f"- ⚠ This report last ran {age} — re-run the homelab-doctor runner "
                     f"(or check live) before trusting per-host detail.")

    lines.append("- Static facts (hosts, SSH keys, repo location) are already loaded from "
                 "`.claude/rules/01-homelab-context.md` — don't grep for them.")
    return "\n".join(lines)


def main():
    try:
        sys.stdin.read()  # drain the payload; nothing here needs to branch on it
    except Exception:  # noqa: BLE001
        pass

    try:
        context = build_context()
    except Exception as exc:  # noqa: BLE001 — never break session start
        context = f"**Homelab live state:** unavailable (hook error: {exc})."

    json.dump({
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": context,
        }
    }, sys.stdout)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
