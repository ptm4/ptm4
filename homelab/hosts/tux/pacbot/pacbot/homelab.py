"""What makes pacbot a homelab assistant: the homelab's standing context, its read-only database, and SSH to its hosts.

Three sources, all of them already part of the homelab:
- Context: the rules, skills and runbooks under homelab/agentic in the ptm4 repo. A copy is kept locally
  (sync) so pacbot still knows the homelab when the repo disk or opti's share is not mounted.
- Database: homelab-db on opti (:9100), spoken to over its MCP endpoint. Read-only by design.
- SSH: the aliases in ~/.ssh/config. The ssh client runs on this machine, as you, one command at a time.

Nothing in here stores or prints a secret. The database token is read where it already lives.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

from .config import Config, config_home, data_home
from .workspace import clip

DOC_FOLDERS = ("rules", "skills", "runbooks")


class HomelabError(Exception):
    """A problem the model or the user can act on. The message is shown as it is."""


def snapshot_dir() -> Path:
    return data_home() / "homelab"


# ---------------------------------------------------------------- the database token

def token() -> str:
    """Finds HL_DB_TOKEN without copying it anywhere: the environment, pacbot's own file, then the shell profile."""
    value = os.environ.get("HL_DB_TOKEN", "").strip()
    if value:
        return value
    candidates = [config_home() / "homelab.env", Path.home() / ".bashrc", Path.home() / ".profile",
                  Path.home() / ".zshrc"]
    env_d = Path.home() / ".config/environment.d"
    if env_d.is_dir():
        candidates += sorted(env_d.glob("*.conf"))
    pattern = re.compile(r"^\s*(?:export\s+)?HL_DB_TOKEN=(['\"]?)([^'\"\s#]+)\1\s*(?:#.*)?$", re.M)
    for path in candidates:
        try:
            m = pattern.search(path.read_text(errors="replace"))
        except OSError:
            continue
        if m:
            return m.group(2)
    return ""


# ---------------------------------------------------------------- the database (MCP over HTTP)

class Db:
    def __init__(self, cfg: Config):
        self.url = cfg.homelab.db_url
        self.cache = snapshot_dir() / "db-tools.json"

    def _rpc(self, method: str, params: dict | None = None, timeout: float = 30):
        tok = token()
        if not tok:
            raise HomelabError("the homelab database token (HL_DB_TOKEN) was not found on this machine.")
        body = {"jsonrpc": "2.0", "id": 1, "method": method}
        if params is not None:
            body["params"] = params
        req = urllib.request.Request(
            self.url, data=json.dumps(body).encode(), method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json",
                     "Authorization": f"Bearer {tok}"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise HomelabError("the homelab database refused the token (401).") from None
            raise HomelabError(f"the homelab database answered HTTP {e.code}.") from None
        except (OSError, ValueError) as e:
            raise HomelabError(f"the homelab database on opti cannot be reached ({e}). opti may be down.") from None
        if "error" in data:
            raise HomelabError(str(data["error"].get("message", data["error"])))
        return data.get("result") or {}

    def tools(self, refresh: bool = False) -> list[dict]:
        """The database's tools in the form the model is given them. Cached, so a chat can start while opti is slow."""
        if not refresh and self.cache.is_file():
            try:
                return json.loads(self.cache.read_text())
            except ValueError:
                pass
        listed = self._rpc("tools/list", timeout=10).get("tools") or []
        tools = [{"type": "function", "function": {
            "name": t["name"], "description": (t.get("description") or "").strip(),
            "parameters": t.get("inputSchema") or {"type": "object", "properties": {}}}} for t in listed]
        self.cache.parent.mkdir(parents=True, exist_ok=True)
        self.cache.write_text(json.dumps(tools, indent=1))
        return tools

    def call(self, name: str, args: dict) -> str:
        result = self._rpc("tools/call", {"name": name, "arguments": args}, timeout=60)
        text = "\n".join(c.get("text", "") for c in result.get("content") or [] if c.get("type") == "text").strip()
        if result.get("isError"):
            raise HomelabError(text or "the database reported an error.")
        return clip(text or "(no result)", 9000)


# ---------------------------------------------------------------- the context snapshot

def sync(cfg: Config, say=print) -> bool:
    """Copies rules, skills and runbooks from the ptm4 repo into pacbot's own folder. Returns False when no
    source is reachable; the previous copy then stays in use."""
    for source in cfg.homelab.sources:
        src = Path(source)
        try:
            if not (src / "rules").is_dir():
                continue
        except OSError:
            continue
        dest, fresh = snapshot_dir(), snapshot_dir().with_name("homelab.new")
        shutil.rmtree(fresh, ignore_errors=True)
        count = 0
        for folder in DOC_FOLDERS:
            for path in sorted((src / folder).rglob("*.md")):
                target = fresh / path.relative_to(src)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
                count += 1
        (fresh / "synced.json").write_text(json.dumps(
            {"source": str(src), "at": datetime.datetime.now().isoformat(timespec="seconds"), "files": count}))
        old_tools = dest / "db-tools.json"
        if old_tools.is_file():
            shutil.copyfile(old_tools, fresh / "db-tools.json")
        shutil.rmtree(dest, ignore_errors=True)
        fresh.rename(dest)
        say(f"Homelab context: copied {count} files from {src}")
        return True
    say("Homelab context: no source folder is reachable right now; keeping the copy from last time.")
    return False


def info(cfg: Config) -> dict:
    """What the status line and the window show about homelab mode. Never contains the token itself."""
    stamp = snapshot_dir() / "synced.json"
    synced = {}
    try:
        synced = json.loads(stamp.read_text())
    except (OSError, ValueError):
        pass
    return {"context": bool(synced), "synced_at": synced.get("at"), "source": synced.get("source"),
            "files": synced.get("files", 0), "token": bool(token()),
            "db_tools": (snapshot_dir() / "db-tools.json").is_file(), "hosts": cfg.homelab.ssh_hosts}


def _front_matter(text: str) -> dict:
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.S)
    out = {}
    if m:
        for line in m.group(1).splitlines():
            if ":" in line and not line.startswith(" "):
                key, value = line.split(":", 1)
                out[key.strip()] = value.strip().strip("\"'")
    return out


def docs() -> dict[str, list[tuple[str, str]]]:
    """The documents the model can ask for by name: {'skills': [(name, description)], 'runbooks': [...], 'rules': [...]}."""
    root, out = snapshot_dir(), {"skills": [], "runbooks": [], "rules": []}
    for skill in sorted((root / "skills").glob("*/SKILL.md")) if (root / "skills").is_dir() else []:
        meta = _front_matter(skill.read_text(errors="replace"))
        out["skills"].append((f"skills/{skill.parent.name}", meta.get("description", "")))
    for folder in ("runbooks", "rules"):
        for path in sorted((root / folder).glob("*.md")) if (root / folder).is_dir() else []:
            first = next((ln.lstrip("# ").strip() for ln in path.read_text(errors="replace").splitlines()
                          if ln.startswith("#")), "")
            out[folder].append((f"{folder}/{path.stem}", first))
    return out


def read_doc(name: str) -> str:
    """Returns one rule, runbook or skill from the local copy. name looks like 'runbooks/05-noblenumbat' or 'skills/homelab-ssh'."""
    root = snapshot_dir().resolve()
    name = (name or "").strip().strip("/").removesuffix(".md").removesuffix("/SKILL")
    candidates = [root / f"{name}.md", root / name / "SKILL.md"]
    if "/" not in name:
        candidates += [root / folder / f"{name}.md" for folder in ("runbooks", "rules")] + [root / "skills" / name / "SKILL.md"]
    for path in candidates:
        resolved = path.resolve()
        if root in resolved.parents and resolved.is_file():
            return clip(resolved.read_text(errors="replace"), 16000)
    known = ", ".join(n for group in docs().values() for n, _ in group)
    raise HomelabError(f"there is no homelab document called '{name}'. Known documents: {known}")


def prompt(cfg: Config) -> str:
    """The homelab part of the model's instructions."""
    root = snapshot_dir()
    parts = ["""
# The homelab

You are also the assistant for the user's homelab. How to work on it:
1. Ask the database before you probe a host. hl_search_docs answers "how does X work here", hl_status gives \
current health, hl_host covers one machine, hl_incidents tells you whether a symptom was seen before. \
These are read-only and need no permission.
2. Log in only when the database cannot answer: ssh_run(host, command). The user sees every SSH command and \
must allow it before it runs, so make each one short and say in a sentence beforehand what it is for. \
Prefer read-only commands (status, logs, df -h, docker ps). Never chain an unrelated change onto a check.
3. For a procedure, read the matching skill or runbook with read_homelab_doc before acting.
4. The standing rules below are binding. In particular the "Never do these" list applies to you."""]
    listing = docs()
    for title, key in (("Skills (step-by-step procedures)", "skills"), ("Runbooks (reference per host or subsystem)", "runbooks")):
        if listing[key]:
            parts.append(f"\n{title}, readable with read_homelab_doc(name):")
            parts += [f"- {name}: {desc[:150]}" if desc else f"- {name}" for name, desc in listing[key]]
    for rel in cfg.homelab.prompt_files:
        path = root / rel
        if path.is_file():
            parts.append(f"\n----- {rel} -----\n{path.read_text(errors='replace').strip()}")
    if not (root / "rules").is_dir():
        parts.append("\n(The homelab's rules and runbooks have not been copied to this machine yet. "
                     "Tell the user to run: pacbot homelab sync)")
    return "\n".join(parts)


# ---------------------------------------------------------------- tools the model gets

SSH_TOOL = {"type": "function", "function": {
    "name": "ssh_run",
    "description": "Run one shell command on a homelab host over SSH. The user must approve every call. "
                   "Returns the exit code and output.",
    "parameters": {"type": "object", "properties": {
        "host": {"type": "string", "description": "The SSH alias of the host."},
        "command": {"type": "string", "description": "The command to run there."},
        "timeout": {"type": "integer", "description": "Seconds before it is stopped. Default 60."}},
        "required": ["host", "command"]}}}

DOC_TOOL = {"type": "function", "function": {
    "name": "read_homelab_doc",
    "description": "Read one homelab skill, runbook or rule in full, by its name from the list in your instructions.",
    "parameters": {"type": "object", "properties": {
        "name": {"type": "string", "description": "For example 'skills/homelab-ssh' or 'runbooks/05-noblenumbat'."}},
        "required": ["name"]}}}


def tools(cfg: Config) -> list[dict]:
    """Every homelab tool that can work right now. The database tools drop out when their list was never fetched."""
    out = [DOC_TOOL]
    ssh = json.loads(json.dumps(SSH_TOOL))
    ssh["function"]["parameters"]["properties"]["host"]["enum"] = list(cfg.homelab.ssh_hosts)
    out.append(ssh)
    try:
        out += Db(cfg).tools()
    except HomelabError:
        pass
    return out


def ssh_run(cfg: Config, host: str, command: str, timeout: int | None = None) -> tuple[int, str]:
    """Runs one command on one homelab host. The host must be one of the configured aliases; the command goes to
    the remote shell as a single argument, so nothing is interpreted by a shell on this machine."""
    if host not in cfg.homelab.ssh_hosts:
        raise HomelabError(f"'{host}' is not a homelab host. Use one of: {', '.join(cfg.homelab.ssh_hosts)}")
    limit = max(5, min(int(timeout or cfg.homelab.ssh_timeout), 600))
    argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "StrictHostKeyChecking=yes",
            host, "--", command]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=limit, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return 124, f"[stopped: no result from {host} after {limit} seconds]"
    except FileNotFoundError:
        raise HomelabError("the ssh client is not installed on this machine.") from None
    out = (r.stdout + (("\n" + r.stderr) if r.stderr.strip() else "")).strip()
    return r.returncode, clip(out)
