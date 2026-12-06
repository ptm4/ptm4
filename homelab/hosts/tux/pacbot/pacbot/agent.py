"""A conversation with the model. With a folder picked, the model can work in it through a small set of tools.

File tools act on the picked folder only. Commands never run on the host: they run in the workspace container.
Anything that changes a file or runs a command goes past approve() first.

With homelab mode on, the model also gets the homelab's context, its read-only database and SSH to its hosts.
SSH is the one tool that acts outside this machine, so every SSH command is asked about, whatever the settings.
"""
from __future__ import annotations

import datetime
import difflib
import getpass
import json
import os
import platform
import re
import shutil
import signal
import subprocess
from pathlib import Path

from . import homelab as hl
from .client import Chat, ChatError, ToolCallError
from .config import Config, config_home
from .service import ServiceError
from .workspace import Workspace, clip

MAX_STEPS = 30
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache", ".tox",
             "dist", "build", ".idea", ".terraform"}

BASE_PROMPT = """You are a local AI assistant running on the user's own workstation. The user is a systems \
administrator who works mostly with PowerShell, Azure and Linux. Answer directly and keep it short. Put code in \
fenced code blocks with a language tag, and make it complete enough to run. If you are not sure of something, \
say so instead of guessing."""

FOLDER_PROMPT = """
You are working inside one folder of the user's machine: {folder}
Use the tools to do the work yourself instead of describing what the user should do.

Rules:
- Look first. Use list_files, search and read_file to check what is really there before you answer or change it.
- Paths are relative to the folder. You cannot reach anything outside it.
- Change files with edit_file (a small exact replacement) or write_file (a new file or a full rewrite). Read a \
file before you edit it.
- run_command runs in a throwaway Linux container, not on the user's system. The folder is mounted there at \
/work. It has bash, PowerShell 7 (pwsh, with PSScriptAnalyzer and Pester), python3, git, rg, jq and shellcheck. \
Use it to test and lint what you write. It cannot manage the user's real services.
- Do not ask for permission before using a tool. The app asks the user itself when that is needed.
- Keep going until the task is done. Then finish with a short summary: what you changed, and what the user \
should check.

The top of the folder looks like this:
{listing}"""


SYSTEM_PROMPT = """
# This computer

System access is on, so you can reach the rest of this machine and not only the working folder:
- Paths may be absolute or start with ~ (for example /etc/fstab or ~/.config/app/settings.json). Reading, \
listing and searching anywhere is free.
- Changing a file outside the working folder shows the user the diff and waits for their OK, every time.
- host_command runs on the real system as the user {user}. The user sees each command and must allow it, \
every time. So make each one count, and say in a sentence beforehand what it is for.
- You are not root. sudo cannot ask for a password here. When a step needs root, give the user the exact \
sudo line to run themselves, then wait for them to say it is done.
- {sandbox_line}
- Private keys and password stores stay closed, and token or password values are blanked when you read \
a file. Do not try to get around either.
This machine: {machine}."""

# Places that stay closed even with system access on. Relative ones are under the home folder.
CLOSED_DIRS = (".ssh", ".gnupg", ".password-store", ".local/share/keyrings", ".local/share/kwalletd",
               ".config/Bitwarden", ".config/Bitwarden CLI", ".mozilla", ".config/google-chrome",
               ".config/chromium", ".config/BraveSoftware", ".config/vivaldi")
OPEN_IN_SSH = ("config", "known_hosts")
CLOSED_FILES = ("/etc/shadow", "/etc/gshadow", "/etc/hl-agents.env", "/etc/cifs-opti")
CLOSED_NAME = re.compile(r"(^id_(rsa|ed25519|ecdsa|dsa)$|\.(pem|key|kdbx|pfx|p12|jks)$)", re.I)
SECRET_VALUE = re.compile(r"""(?ix)
    ( ["']? [\w.-]* (?:token|secret|passwd|password|api[_-]?key|private[_-]?key|credential) [\w.-]* ["']? \s* [:=] \s* )
    ( "[^"]*" | '[^']*' | [^\s,;#]+ )""")
BEARER = re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]{12,}")


def redact(text: str) -> str:
    """Blanks the values of anything that is named like a token or a password."""
    return BEARER.sub(r"\1[hidden by pacbot]", SECRET_VALUE.sub(lambda m: m.group(1) + "[hidden by pacbot]", text))


def _tool(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required}}}


TOOLS = [
    _tool("list_files", "List files and folders under a path, as a tree.",
          {"path": {"type": "string", "description": "Folder to list, relative to the working folder. Default '.'"},
           "depth": {"type": "integer", "description": "How many levels deep. Default 2."}}, []),
    _tool("read_file", "Read a text file. Lines come back numbered.",
          {"path": {"type": "string"},
           "start_line": {"type": "integer", "description": "First line to return. Default 1."},
           "max_lines": {"type": "integer", "description": "How many lines to return. Default 300."}}, ["path"]),
    _tool("search", "Search file contents with a regular expression (ripgrep). Returns matching lines with file and line number.",
          {"pattern": {"type": "string"},
           "path": {"type": "string", "description": "Folder or file to search. Default '.'"},
           "glob": {"type": "string", "description": "Only files matching this glob, for example '*.ps1'."}}, ["pattern"]),
    _tool("edit_file", "Replace one exact piece of text in a file. old_text must appear exactly once, so include enough surrounding lines.",
          {"path": {"type": "string"}, "old_text": {"type": "string"}, "new_text": {"type": "string"}},
          ["path", "old_text", "new_text"]),
    _tool("write_file", "Create a file or replace its whole content.",
          {"path": {"type": "string"}, "content": {"type": "string"}}, ["path", "content"]),
    _tool("run_command", "Run a shell command (bash) in the sandbox container, in /work. Returns the exit code and output.",
          {"command": {"type": "string"},
           "timeout": {"type": "integer", "description": "Seconds before the command is stopped. Default 120."}},
          ["command"]),
]


# Files in the picked folder whose content becomes part of the model's instructions, like other coding tools do.
INSTRUCTION_FILES = ("PACBOT.md", "AGENTS.md", "CLAUDE.md")

PLAN_NOTE = ("\n\n(Plan first. Look around with the read-only tools as far as you need, then answer with a short "
             "numbered plan of what you would change and which commands you would run. Do not change anything "
             "yet. The user will tell you whether to go ahead.)")

COMPACT_PROMPT = ("Summarise this conversation so far so that you can continue it without the original messages. "
                  "Cover what the user wants, what has been done (files changed, commands run, what was found), "
                  "decisions that were made, and what is still open. Use short bullet points. Do not call any tool.")


def _read_only(name: str) -> bool:
    """Tools that cannot change anything. These are the ones offered while planning."""
    return name in ("list_files", "read_file", "search", "read_homelab_doc") or name.startswith("hl_")


HOST_TOOL = _tool(
    "host_command",
    "Run a shell command (bash) on the user's real system, as the user and without root. The user must approve "
    "every call. Returns the exit code and output.",
    {"command": {"type": "string"},
     "timeout": {"type": "integer", "description": "Seconds before the command is stopped. Default 120."}},
    ["command"])


class ToolError(Exception):
    """Something the model did wrong. The message goes back to the model so it can correct itself."""


class Session:
    """One chat. events(dict) reports progress; approve(kind, title, detail) returns 'yes', 'always' or 'no'."""

    def __init__(self, cfg: Config, folder: str | Path | None = None, homelab: bool = False,
                 system: bool = False, events=None, approve=None, ident: str = ""):
        self.cfg = cfg
        self.folder = Path(folder).resolve() if folder else None
        self.homelab = homelab
        self.system = system                 # may it reach the rest of this machine, not only the folder
        self.home = Path.home().resolve()
        self.events = events or (lambda e: None)
        self.approve = approve or (lambda kind, title, detail: "yes")
        self.chat = Chat(cfg.base_url)
        # Each chat gets a sandbox of its own, so two chats that are both working do not stop each other's.
        self.workspace = Workspace(cfg, self.folder, name=f"{cfg.workspace.container}-{ident}" if ident else None) \
            if self.folder else None
        self.always = {"edit": False, "command": False}
        self.effort = cfg.effort_default     # how long the model may think; can be changed between messages
        self.context = min(m.context for m in cfg.models.values())   # the window sets the running model's size
        self.used_tokens = 0                 # how full the model's memory was after its last answer
        self.cancelled = False
        self.ready = False
        self.added: list[str] = []           # "homelab" / "system" switched on after the chat had started
        self.tools: list[dict] = []
        self.db = hl.Db(cfg) if homelab else None
        self.messages: list[dict] = []
        self.changes: dict[str, dict] = {}   # file path -> {"before": text or None, "after": text}

    # ------------------------------------------------------------ the conversation

    def _prepare(self) -> None:
        """Builds the tool list and the instructions once, on the first message. It reads files and may ask the
        homelab database for its tool list, so it runs on the worker thread, not while the window is drawn.
        A chat that was reopened keeps the instructions it started with; only the tools are rebuilt."""
        if self.ready:
            return
        self.ready = True
        self.tools = []
        prompt = BASE_PROMPT
        parts: dict[str, str] = {}           # what each switchable capability adds to the instructions
        if self.folder:
            self.tools += TOOLS
            prompt += "\n" + FOLDER_PROMPT.format(folder=self.folder, listing=self._list_files(".", 1, limit=60))
        elif self.system:
            # No folder picked: the file tools still work, on absolute paths. There is no sandbox to run in.
            self.tools += [t for t in TOOLS if t["function"]["name"] != "run_command"]
        if self.system:
            self.tools.append(HOST_TOOL)
            sandbox = ("Use run_command (the sandbox) to test and lint code. Keep host_command for things that are "
                       "about this machine itself: its packages, services, settings and logs."
                       if self.folder else
                       "No working folder is picked, so relative paths start at the home folder " + str(self.home) + ".")
            parts["system"] = "\n" + SYSTEM_PROMPT.format(
                user=getpass.getuser(), sandbox_line=sandbox,
                machine=f"{platform.node()}, {_os_name()}, kernel {platform.release()}")
            prompt += parts["system"]
        if self.homelab:
            self.tools += hl.tools(self.cfg)
            parts["homelab"] = "\n" + hl.prompt(self.cfg)
            prompt += parts["homelab"]
            if not any(t["function"]["name"].startswith("hl_") for t in self.tools):
                self.events({"type": "note", "text": "The homelab database could not be reached, so its tools are "
                                                     "off for this chat. Documents and SSH still work."})
        if self.messages:
            # The chat already has its instructions. Only what was switched on since then is added to them.
            added, self.added = [k for k in self.added if k in parts], []
            if added and self.messages[0].get("role") == "system":
                for key in added:
                    heading = parts[key].strip().splitlines()[0]
                    if heading not in self.messages[0]["content"]:   # switched off and on again: once is enough
                        self.messages[0]["content"] += parts[key]
            return
        self.added = []
        extra, names = self._instructions()
        prompt += extra
        if names:
            self.events({"type": "note", "text": "Read your instructions from " + " and ".join(names) + "."})
        prompt += f"\n\nToday is {datetime.date.today().isoformat()}."
        self.messages.append({"role": "system", "content": prompt})

    def _instructions(self) -> tuple[str, list[str]]:
        """Standing instructions the user keeps in files: one personal file, and the usual ones in the folder."""
        found: list[tuple[str, str, Path]] = []
        personal = config_home() / "instructions.md"
        if personal.is_file():
            found.append(("your personal instructions", "Standing instructions from the user", personal))
        if self.folder:
            for name in INSTRUCTION_FILES:
                path = self.folder / name
                if path.is_file():
                    found.append((name, f"Instructions kept in this folder ({name})", path))
        text, names = "", []
        for name, title, path in found:
            try:
                body = path.read_text(errors="replace").strip()
            except OSError:
                continue
            if body:
                text += f"\n\n# {title}\n\n{clip(body, 8000)}"
                names.append(name)
        return text, names

    def set_capabilities(self, homelab: bool, system: bool) -> None:
        """Switches homelab and system access for the rest of this chat. It takes effect with the next message:
        the tools are rebuilt then, and the instructions for a newly switched-on capability are added."""
        if (homelab, system) == (self.homelab, self.system):
            return
        self.added += [name for name, now, before in (("homelab", homelab, self.homelab), ("system", system, self.system))
                       if now and not before and name not in self.added]
        self.homelab, self.system = homelab, system
        self.db = hl.Db(self.cfg) if homelab else None
        self.ready = False

    def restore(self, messages: list[dict], changes: dict[str, dict] | None = None) -> None:
        """Puts a saved chat back so it can be continued."""
        self.messages = list(messages)
        self.changes = dict(changes or {})

    def cancel(self) -> None:
        self.cancelled = True
        self.chat.cancel()

    def close(self) -> None:
        if self.workspace:
            self.workspace.stop()

    def send(self, text: str, plan: bool = False) -> None:
        """Runs one user turn to its end: the model answers, calls tools, sees results, until it is done.
        With plan=True the model only gets the tools that cannot change anything, and is asked for a plan."""
        self.cancelled = False
        try:
            self._prepare()
            self._mend()
            if self.used_tokens > self.context * 0.75 and len(self.messages) > 4:
                self.events({"type": "note", "text": "This chat was close to filling the model's memory, so the "
                                                     "earlier part is being summarised first."})
                self._compact()
            tools = [t for t in self.tools if _read_only(t["function"]["name"])] if plan else self.tools
            self.messages.append({"role": "user", "content": text + (PLAN_NOTE if plan else "")})
            for _ in range(MAX_STEPS):
                reply = self._ask_model(tools)
                if reply.content or reply.tool_calls:
                    self.messages.append(reply.as_message())
                self.used_tokens = (reply.usage or {}).get("total_tokens") or self.used_tokens
                self.events({"type": "reply_end", "timings": reply.timings, "usage": reply.usage})
                if self.cancelled or reply.finish_reason == "cancelled":
                    # A tool call that was still being written when the answer stopped is not complete JSON and
                    # never ran. Left in the conversation, it makes the server refuse every later message.
                    repair_history(self.messages)
                    self.events({"type": "turn_end", "note": "Stopped.", "plan": False})
                    return
                if not reply.tool_calls:
                    note = "The answer was cut off because it reached the length limit." \
                        if reply.finish_reason == "length" else ""
                    self.events({"type": "turn_end", "note": note, "plan": plan and bool(reply.content)})
                    return
                for call in reply.tool_calls:
                    result = STOPPED_RESULT if self.cancelled else self._run_tool(call, tools)
                    self.messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
                if self.cancelled:                   # stopped while a tool ran: do not ask the model again
                    self.events({"type": "turn_end", "note": "Stopped.", "plan": False})
                    return
                self._trim()
            self.events({"type": "turn_end", "note": f"Paused after {MAX_STEPS} steps. Say 'continue' to go on.",
                         "plan": False})
        except (ChatError, ServiceError) as e:
            self.events({"type": "error", "text": str(e)})
            self.events({"type": "turn_end", "note": "", "plan": False})

    def _mend(self) -> None:
        """Repairs what an interrupted answer left behind before the conversation is sent again, and says so.
        A stopped turn is repaired on the spot, so this finds something only in a chat saved before that."""
        if repair_history(self.messages):
            self.events({"type": "note", "text": "This chat held a tool call that was cut off before it was "
                                                 "complete, which the model server refuses to read. It was "
                                                 "repaired so the chat can continue."})

    def _ask_model(self, tools: list[dict]):
        """One request to the model with the conversation as it stands. Returns its reply."""
        def ask():
            return self.chat.stream(
                self.messages, tools=tools or None,
                on_text=lambda t: self.events({"type": "text", "text": t}),
                on_reasoning=lambda t: self.events({"type": "reasoning", "text": t}),
                extra=self.cfg.effort_params(self.effort))

        repair_history(self.messages)
        try:
            return ask()
        except ToolCallError:
            # The server could not read a tool call although each one is complete JSON by now. The same
            # conversation would be refused again on every retry, so the calls become plain text first.
            if not flatten_tool_calls(self.messages):
                raise
            self.events({"type": "note", "text": "The model server could not read the tool calls in this chat, "
                                                 "so they were rewritten as plain text and the question was "
                                                 "asked again."})
            return ask()

    def compact(self) -> None:
        """Replaces the conversation so far with the model's own summary of it, to free its memory."""
        self.cancelled = False
        try:
            self._prepare()
            self._mend()
            if len(self.messages) < 4:
                self.events({"type": "note", "text": "There is nothing to summarise yet."})
            else:
                self._compact()
        except (ChatError, ServiceError) as e:
            self.events({"type": "error", "text": str(e)})
        self.events({"type": "turn_end", "note": "", "plan": False})

    def _compact(self) -> None:
        reply = self.chat.stream(self.messages + [{"role": "user", "content": COMPACT_PROMPT}],
                                 tools=self.tools or None, extra=self.cfg.effort_params("off"), max_tokens=1500)
        summary = reply.content.strip()
        if not summary:
            self.events({"type": "note", "text": "The model returned no summary, so the chat was left as it is."})
            return
        self.messages = [self.messages[0],
                         {"role": "user", "content": "This is a summary of our conversation so far. The original "
                                                     "messages are gone.\n\n" + summary},
                         {"role": "assistant", "content": "Understood. I will continue from this summary."}]
        self.used_tokens = (reply.usage or {}).get("completion_tokens") or 0
        self.events({"type": "compacted", "text": summary})

    def _trim(self) -> None:
        """When the conversation nears the model's memory limit mid-task, old tool output is the first thing to go."""
        if self.used_tokens < self.context * 0.7:
            return
        tool_msgs = [m for m in self.messages if m["role"] == "tool"]
        for m in tool_msgs[:-4]:
            if len(m["content"]) > 200:
                m["content"] = m["content"][:120] + "\n[older output removed to save space]"

    # ------------------------------------------------------------ changes made in this chat

    def _record_change(self, p: Path, before: str | None, after: str) -> None:
        entry = self.changes.get(str(p))
        if entry is None:
            self.changes[str(p)] = {"before": before, "after": after}
        else:
            entry["after"] = after
        self.events({"type": "changes", "count": len(self.changes)})

    def change_diff(self, path: str) -> str:
        entry = self.changes[path]
        return _diff(entry["before"] or "", entry["after"], self._rel(Path(path)))

    def undo(self, path: str) -> None:
        """Puts one file back the way it was before this chat touched it. Refuses when the file has been changed
        again since, so nothing newer is lost."""
        entry = self.changes[path]
        p = Path(path)
        current = p.read_bytes().decode("utf-8", "replace") if p.is_file() else None
        if current != entry["after"]:
            raise ToolError(f"{p.name} has changed since pacbot last wrote it, so it was left alone.")
        if entry["before"] is None:
            p.unlink()
        else:
            p.write_bytes(entry["before"].encode("utf-8"))
        del self.changes[path]
        self.messages.append({"role": "user", "content": f"(The user undid your change to {self._rel(p)}. "
                                                         "The file is back to how it was before.)"})
        self.events({"type": "changes", "count": len(self.changes)})

    # ------------------------------------------------------------ tools

    def _run_tool(self, call: dict, allowed: list[dict] | None = None) -> str:
        name = call["function"]["name"]
        args = _arguments(call)
        if args is None:
            return ("Error: the arguments of this call were not one complete JSON object, so nothing was run. "
                    "They were probably cut off. Call the tool again with complete arguments. What arrived: "
                    + clip(str(call["function"].get("arguments")), 400))
        handler = getattr(self, "_tool_" + name, None)
        if handler is None and self.db is not None and name.startswith("hl_"):
            handler = lambda a, _n=name: self.db.call(_n, a)   # noqa: E731
        offered = self.tools if allowed is None else allowed
        if handler is None or not any(t["function"]["name"] == name for t in offered):
            if any(t["function"]["name"] == name for t in self.tools):
                return f"Error: {name} is not available while planning. Finish the plan with the read-only tools."
            return f"Error: there is no tool called {name}."
        self.events({"type": "tool_start", "id": call["id"], "name": name, "title": self._title(name, args)})
        try:
            result = handler(args)
            ok = True
        except ToolError as e:
            result, ok = f"Error: {e}", False
        except (ServiceError, hl.HomelabError) as e:
            result, ok = f"Error: {e}", False
        except OSError as e:
            result, ok = f"Error: {e.strerror or e}", False
        self.events({"type": "tool_end", "id": call["id"], "name": name, "ok": ok, "output": result})
        return result

    @staticmethod
    def _title(name: str, a: dict) -> str:
        if name == "list_files":
            return f"List {a.get('path', '.')}"
        if name == "read_file":
            return f"Read {a.get('path', '?')}"
        if name == "search":
            where = f" in {a['path']}" if a.get("path") not in (None, ".", "") else ""
            return f"Search for {a.get('pattern', '?')!r}{where}"
        if name == "edit_file":
            return f"Edit {a.get('path', '?')}"
        if name == "write_file":
            return f"Write {a.get('path', '?')}"
        if name == "run_command":
            return f"Run: {a.get('command', '?')}"
        if name == "host_command":
            return f"This computer: {a.get('command', '?')}"
        if name == "ssh_run":
            return f"SSH {a.get('host', '?')}: {a.get('command', '?')}"
        if name == "read_homelab_doc":
            return f"Read homelab doc {a.get('name', '?')}"
        if name.startswith("hl_"):
            detail = ", ".join(f"{k}={v!r}" for k, v in a.items() if v not in (None, ""))
            return f"Homelab database: {name[3:]}" + (f" ({detail})" if detail else "")
        return name

    def _path(self, rel) -> Path:
        if not isinstance(rel, str) or not rel.strip():
            raise ToolError("a path is needed.")
        rel = rel.strip()
        if self.folder and (rel == "/work" or rel.startswith("/work/")):
            rel = rel[5:].lstrip("/") or "."
        p = Path(os.path.expanduser(rel))
        if not p.is_absolute():
            p = (self.folder or self.home) / p
        p = p.resolve()
        if self._inside(p):
            return p
        if not self.system:
            raise ToolError(f"{rel} is outside the working folder. Use a path inside it.")
        self._check_open(p)
        return p

    def _inside(self, p: Path) -> bool:
        return self.folder is not None and (p == self.folder or self.folder in p.parents)

    def _check_open(self, p: Path) -> None:
        """Refuses the few places that stay closed even with system access on."""
        closed = str(p) in CLOSED_FILES or bool(CLOSED_NAME.search(p.name))
        for rel in CLOSED_DIRS:
            root = self.home / rel
            if p == root or root in p.parents:
                closed = not (rel == ".ssh" and p.parent == root and (p.name in OPEN_IN_SSH or p.suffix == ".pub"))
                closed = closed and not (rel == ".ssh" and p == root)
        if closed:
            raise ToolError(f"{p} holds keys or passwords and stays closed. Ask the user if you need something from it.")

    def _rel(self, p: Path) -> str:
        if self._inside(p):
            return "." if p == self.folder else str(p.relative_to(self.folder))
        return str(p)

    def _ask(self, kind: str, title: str, detail: str) -> None:
        if self.always.get(kind):
            return
        answer = self.approve(kind, title, detail)
        if answer == "always" and kind in self.always:
            self.always[kind] = True
        elif answer not in ("yes", "always"):
            raise ToolError("the user said no to this. Ask what they want instead, or try another way.")

    def _list_files(self, rel: str, depth: int, limit: int = 300) -> str:
        root = self._path(rel)
        if not root.is_dir():
            raise ToolError(f"{rel} is not a folder.")
        depth = max(1, min(int(depth or 2), 6))
        lines: list[str] = []

        def walk(folder: Path, level: int) -> None:
            try:
                entries = sorted(os.scandir(folder), key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
            except OSError:
                return
            for e in entries:
                if len(lines) >= limit:
                    return
                pad = "  " * level
                if e.is_dir(follow_symlinks=False):
                    if e.name in SKIP_DIRS:
                        lines.append(f"{pad}{e.name}/  (not listed)")
                        continue
                    lines.append(f"{pad}{e.name}/")
                    if level + 1 < depth:
                        walk(Path(e.path), level + 1)
                else:
                    try:
                        size = e.stat(follow_symlinks=False).st_size
                    except OSError:
                        size = 0
                    lines.append(f"{pad}{e.name}  ({_size(size)})")

        walk(root, 0)
        if len(lines) >= limit:
            lines.append(f"[stopped at {limit} entries; list a subfolder for more]")
        return "\n".join(lines) or "(empty folder)"

    def _tool_list_files(self, a: dict) -> str:
        return self._list_files(a.get("path") or ".", a.get("depth") or 2)

    def _tool_read_file(self, a: dict) -> str:
        p = self._path(a.get("path"))
        if not p.is_file():
            raise ToolError(f"{a.get('path')} is not a file. Use list_files to see what is there.")
        raw = p.read_bytes()
        if b"\0" in raw[:4096]:
            raise ToolError("this is a binary file and cannot be read as text.")
        lines = raw.decode("utf-8", "replace").splitlines()
        start = max(1, int(a.get("start_line") or 1))
        count = max(1, min(int(a.get("max_lines") or 300), 600))
        chunk = lines[start - 1:start - 1 + count]
        body = "\n".join(f"{n:>5}  {line}" for n, line in enumerate(chunk, start))
        end = start - 1 + len(chunk)
        tail = f"\n[lines {start}-{end} of {len(lines)}; call again with start_line={end + 1} for more]" \
            if end < len(lines) else f"\n[end of file, {len(lines)} lines]"
        if not self._inside(p):
            body = redact(body)
        return clip(body, 14000) + tail

    def _tool_search(self, a: dict) -> str:
        pattern = a.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise ToolError("a pattern is needed.")
        target = self._path(a.get("path") or ".")
        if not shutil.which("rg"):
            raise ToolError("ripgrep is not installed on this machine. Use run_command with grep instead.")
        argv = ["rg", "--line-number", "--no-heading", "--color", "never", "--smart-case",
                "--max-count", "30", "--max-columns", "220", "--max-columns-preview"]
        if a.get("glob"):
            argv += ["--glob", str(a["glob"])]
        argv += ["--regexp", pattern, self._rel(target)]
        try:
            r = subprocess.run(argv, cwd=self.folder or self.home, capture_output=True, text=True, timeout=30)
        except subprocess.TimeoutExpired:
            raise ToolError("the search took too long. Search a smaller folder.") from None
        if r.returncode == 1:
            return "No matches."
        if r.returncode != 0:
            raise ToolError(r.stderr.strip()[:400] or "the search failed.")
        lines = (r.stdout if self._inside(target) else redact(r.stdout)).splitlines()
        more = f"\n[{len(lines) - 120} more matching lines not shown; narrow the search]" if len(lines) > 120 else ""
        return clip("\n".join(lines[:120]), 9000) + more

    def _tool_edit_file(self, a: dict) -> str:
        p = self._path(a.get("path"))
        old, new = a.get("old_text"), a.get("new_text")
        if not isinstance(old, str) or not isinstance(new, str) or not old:
            raise ToolError("old_text and new_text are both needed, and old_text cannot be empty.")
        if not p.is_file():
            raise ToolError(f"{a.get('path')} does not exist. Use write_file to create it.")
        text = p.read_bytes().decode("utf-8", "replace")
        newline = "\r\n" if "\r\n" in text else "\n"
        if newline == "\r\n":
            old, new = old.replace("\r\n", "\n").replace("\n", "\r\n"), new.replace("\r\n", "\n").replace("\n", "\r\n")
        found = text.count(old)
        if found == 0:
            raise ToolError("old_text was not found in the file. Read the file again and copy the text exactly.")
        if found > 1:
            raise ToolError(f"old_text appears {found} times. Include more surrounding lines so it is unique.")
        updated = text.replace(old, new, 1)
        self._ask("edit" if self._inside(p) else "host_edit", f"Edit {self._rel(p)}", _diff(text, updated, self._rel(p)))
        p.write_bytes(updated.encode("utf-8"))
        self._record_change(p, text, updated)
        return f"Edited {self._rel(p)}."

    def _tool_write_file(self, a: dict) -> str:
        p = self._path(a.get("path"))
        content = a.get("content")
        if not isinstance(content, str):
            raise ToolError("content is needed.")
        if p.is_dir():
            raise ToolError(f"{a.get('path')} is a folder.")
        existed = p.is_file()
        before = p.read_bytes().decode("utf-8", "replace") if existed else ""
        if "\r\n" in before:
            content = content.replace("\r\n", "\n").replace("\n", "\r\n")
        title = f"{'Replace' if p.is_file() else 'Create'} {self._rel(p)}"
        self._ask("edit" if self._inside(p) else "host_edit", title, _diff(before, content, self._rel(p)))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content.encode("utf-8"))
        self._record_change(p, before if existed else None, content)
        return f"Wrote {self._rel(p)} ({len(content.splitlines())} lines)."

    def _tool_run_command(self, a: dict) -> str:
        command = a.get("command")
        if not isinstance(command, str) or not command.strip():
            raise ToolError("a command is needed.")
        self._ask("command", "Run a command in the sandbox", command)
        if not self.workspace.started:
            self.events({"type": "note", "text": "Starting the command sandbox ..."})
            self.workspace.start(say=lambda t: self.events({"type": "note", "text": t}))
        limit = max(5, min(int(a.get("timeout") or self.cfg.workspace.command_timeout), 900))
        code, out = self.workspace.exec(command, timeout=limit)
        return f"exit code {code}\n{out}" if out else f"exit code {code} (no output)"

    def _tool_host_command(self, a: dict) -> str:
        command = a.get("command")
        if not isinstance(command, str) or not command.strip():
            raise ToolError("a command is needed.")
        self._ask("host", "Run a command on this computer", command)
        limit = max(5, min(int(a.get("timeout") or self.cfg.workspace.command_timeout), 900))
        code, out = _host_run(command, self.folder or self.home, limit)
        out = clip(redact(out))
        return f"exit code {code}\n{out}" if out else f"exit code {code} (no output)"

    # ---- homelab tools (the database tools are passed straight through in _run_tool)

    def _tool_read_homelab_doc(self, a: dict) -> str:
        return hl.read_doc(a.get("name") or "")

    def _tool_ssh_run(self, a: dict) -> str:
        host, command = a.get("host"), a.get("command")
        if not isinstance(host, str) or not isinstance(command, str) or not command.strip():
            raise ToolError("host and command are both needed.")
        if host not in self.cfg.homelab.ssh_hosts:
            raise ToolError(f"'{host}' is not a homelab host. Use one of: {', '.join(self.cfg.homelab.ssh_hosts)}")
        self._ask("ssh", f"Run a command on {host} over SSH", command)
        code, out = hl.ssh_run(self.cfg, host, command, a.get("timeout"))
        return f"exit code {code}\n{out}" if out else f"exit code {code} (no output)"


# ---------------------------------------------------------------- keeping the conversation readable
#
# llama.cpp reads every tool call of the conversation again on each request and turns its arguments from text
# into an object for the model's template. One call whose arguments are not complete JSON makes it refuse the
# whole request with a 500 ("Failed to parse tool call arguments as JSON"), and it does so again on every
# retry, because the same conversation is sent each time. Such a call comes from an answer that ended while
# the call was still being written: Stop was pressed, the model was stopped or switched, or the answer hit
# the length limit.

STOPPED_RESULT = "Not run: the user stopped the task."


def _arguments(call: dict) -> dict | None:
    """The arguments of a tool call as a dictionary, or None when they are not one complete JSON object."""
    raw = (call.get("function") or {}).get("arguments")
    if isinstance(raw, dict):
        return raw
    try:
        args = json.loads(raw or "{}")
    except (ValueError, TypeError):
        return None
    return args if isinstance(args, dict) else None


def repair_history(messages: list[dict]) -> int:
    """Makes every tool call in the conversation one the model server accepts. Changes the list in place and
    returns how many unreadable calls it found.

    - A call that was never answered and is not complete (cut off while it was written) is removed.
    - A call that was answered but has unreadable arguments keeps its place with empty arguments; the result
      that follows it already tells the model what went wrong.
    - A complete call that was never answered gets the result "not run", so calls and results stay paired."""
    out: list[dict] = []
    found, i = 0, 0
    while i < len(messages):
        msg = messages[i]
        i += 1
        calls = msg.get("tool_calls") if msg.get("role") == "assistant" else None
        if not calls:
            out.append(msg)
            continue
        results = []
        while i < len(messages) and messages[i].get("role") == "tool":
            results.append(messages[i])
            i += 1
        answered = {r.get("tool_call_id") for r in results}
        kept = []
        for call in calls if isinstance(calls, list) else []:
            fn = call.get("function") if isinstance(call, dict) else None
            if not isinstance(fn, dict) or not fn.get("name") or not call.get("id"):
                found += 1
                continue
            raw = fn.get("arguments")
            if isinstance(raw, str) and raw.strip() and _arguments(call) is not None:
                kept.append(call)
            elif call["id"] in answered:
                found += _arguments(call) is None
                fn["arguments"] = json.dumps(_arguments(call) or {})
                kept.append(call)
            else:
                found += 1
        ids = {c["id"] for c in kept}
        results = [r for r in results if r.get("tool_call_id") in ids]
        results += [{"role": "tool", "tool_call_id": c["id"], "content": STOPPED_RESULT}
                    for c in kept if c["id"] not in answered]
        msg = {k: v for k, v in msg.items() if k != "tool_calls"}
        if kept:
            msg["tool_calls"] = kept
        if kept or (msg.get("content") or "").strip():
            out.append(msg)
        out += results
    messages[:] = out
    return found


def flatten_tool_calls(messages: list[dict]) -> bool:
    """The last resort when the server still refuses the conversation: every tool call and its result become
    plain text, which leaves the server nothing to parse. The model keeps what was found and loses only the
    structure. Changes the list in place; returns False when there was nothing to rewrite."""
    if not any(m.get("tool_calls") or m.get("role") == "tool" for m in messages):
        return False
    out: list[dict] = []
    called: dict[str, str] = {}
    note: dict | None = None             # the message that collects the results of one round of calls
    for msg in messages:
        role = msg.get("role")
        if role == "assistant" and msg.get("tool_calls"):
            for call in msg["tool_calls"]:
                fn = call.get("function") or {}
                called[call.get("id")] = f"{fn.get('name') or 'a tool'} {clip(str(fn.get('arguments') or ''), 600)}"
            if (msg.get("content") or "").strip():
                out.append({"role": "assistant", "content": msg["content"]})
            note = None
        elif role == "tool":
            if note is None:
                note = {"role": "user", "content": "(Results of the tools you called at this point, kept as text.)"}
                out.append(note)
            note["content"] += f"\n\n[{called.get(msg.get('tool_call_id'), 'a tool').strip()}]\n{msg.get('content') or ''}"
        else:
            out.append(msg)
            note = None
    messages[:] = out
    return True


def _os_name() -> str:
    try:
        return platform.freedesktop_os_release().get("PRETTY_NAME", "Linux")
    except OSError:
        return platform.system()


def _host_run(command: str, cwd: Path, timeout: int) -> tuple[int, str]:
    """Runs one command on the real system as the current user. It gets no terminal, so anything that would
    stop to ask a question (sudo, an ssh password, git credentials) fails instead of hanging."""
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", SUDO_ASKPASS="/bin/false", PAGER="cat", SYSTEMD_PAGER="")
    proc = subprocess.Popen(["bash", "-c", command], cwd=cwd, env=env, text=True, errors="replace",
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            start_new_session=True)
    try:
        out, _ = proc.communicate(timeout=timeout)
        return proc.returncode, out.strip()
    except subprocess.TimeoutExpired:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                break
            try:
                out, _ = proc.communicate(timeout=3)
                break
            except subprocess.TimeoutExpired:
                out = ""
        return 124, (out or "").strip() + f"\n[stopped: the command ran longer than {timeout} seconds]"


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def _diff(before: str, after: str, name: str) -> str:
    lines = list(difflib.unified_diff(before.splitlines(), after.splitlines(), "before/" + name, "after/" + name,
                                      lineterm="", n=2))
    if len(lines) > 160:
        lines = lines[:160] + [f"[... {len(lines) - 160} more changed lines ...]"]
    return "\n".join(lines) or "(no change)"
