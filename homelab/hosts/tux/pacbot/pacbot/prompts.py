"""Slash commands: short names for prompts you use again and again.

Three places are looked at, later ones winning: the built-in ones below, your own in
~/.config/pacbot/commands/NAME.md, and a folder's own in <folder>/.pacbot/commands/NAME.md.
A file's text is the prompt. $ARGS in it is replaced by whatever you type after the command.
"""
from __future__ import annotations

import re
from pathlib import Path

from .config import config_home

BUILTIN = {
    "review": "Review the changes made in this chat. If nothing was changed here and this folder is a git "
              "repository, review its uncommitted changes instead (git diff). Point out bugs, risks and anything "
              "unclear, most serious first. Do not change any file. $ARGS",
    "explain": "Explain what this folder is and how it is organised: what it does, the main parts, and where to "
               "start reading. Keep it short. $ARGS",
    "test": "Find how this project is tested or linted, run that in the sandbox, and fix what fails. Tell me what "
            "you ran and what you changed. $ARGS",
    "commit": "Look at what changed in this folder (git status and git diff). Write a short commit message and "
              "give me one single-line command of the form "
              "git add -- <paths> && git commit -m \"...\" -- <paths> && git push, limited to the changed paths. "
              "Do not run git add, commit or push yourself. $ARGS",
    "health": "How is the homelab right now? Check the homelab database first and give me a short status with "
              "anything that needs attention. $ARGS",
}

# Commands the window handles itself. They are listed here so /help can show them.
APP_COMMANDS = {
    "new": "start a new chat",
    "plan": "plan first, then ask before doing: /plan <what you want>",
    "compact": "summarise this chat to free the model's memory",
    "undo": "put back every file this chat changed",
    "help": "list the commands",
}


def available(folder: str | None) -> dict[str, str]:
    """Every prompt command by name, built-in ones first and the user's own on top."""
    out = dict(BUILTIN)
    places = [config_home() / "commands"]
    if folder:
        places.append(Path(folder) / ".pacbot" / "commands")
    for place in places:
        if not place.is_dir():
            continue
        for path in sorted(place.glob("*.md")):
            name = re.sub(r"[^a-z0-9_-]", "", path.stem.lower())
            try:
                text = path.read_text(errors="replace").strip()
            except OSError:
                continue
            if name and text and name not in APP_COMMANDS:
                out[name] = text
    return out


def parse(text: str) -> tuple[str, str] | None:
    """('name', 'the rest') when the text is a slash command, otherwise None."""
    m = re.match(r"^/([A-Za-z0-9_-]+)(?:\s+(.*))?$", text.strip(), re.S)
    return (m.group(1).lower(), (m.group(2) or "").strip()) if m else None


def expand(template: str, args: str) -> str:
    return (template.replace("$ARGS", args) if "$ARGS" in template else f"{template} {args}").strip()


def help_text(folder: str | None) -> str:
    lines = ["Commands you can type:"]
    lines += [f"  /{name}  {what}" for name, what in APP_COMMANDS.items()]
    for name, text in available(folder).items():
        first = " ".join(text.replace("$ARGS", "").split())
        lines.append(f"  /{name}  {first[:70]}{'...' if len(first) > 70 else ''}")
    lines.append("Add your own as ~/.config/pacbot/commands/NAME.md, or in a folder as .pacbot/commands/NAME.md.")
    return "\n".join(lines)
