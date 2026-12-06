"""Saved chats: one JSON file per chat, so a chat can be reopened and continued after the window closes."""
from __future__ import annotations

import datetime
import json
import os
from pathlib import Path

from .config import data_home


def chats_dir() -> Path:
    return data_home() / "chats"


def new(folder: str | None, homelab: bool, system: bool) -> dict:
    now = datetime.datetime.now()
    return {"id": now.strftime("%Y%m%d-%H%M%S-%f")[:-3], "title": "", "created": now.isoformat(timespec="seconds"),
            "updated": now.isoformat(timespec="seconds"), "folder": folder, "homelab": homelab, "system": system,
            "messages": [], "records": [], "changes": {}}


def title_from(text: str) -> str:
    line = " ".join(text.strip().split())
    return line if len(line) <= 60 else line[:57].rstrip() + "..."


def save(chat: dict) -> None:
    """Writes the chat in one step, so a crash in the middle never leaves half a file."""
    if not chat.get("records"):
        return                                   # nothing was said yet; an empty chat is not worth keeping
    chat["updated"] = datetime.datetime.now().isoformat(timespec="seconds")
    folder = chats_dir()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{chat['id']}.json"
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(chat, ensure_ascii=False))
    os.replace(tmp, target)


def load(chat_id: str) -> dict | None:
    try:
        chat = json.loads((chats_dir() / f"{chat_id}.json").read_text())
    except (OSError, ValueError):
        return None
    for key, empty in (("messages", []), ("records", []), ("changes", {})):
        chat.setdefault(key, empty)
    return chat


def delete(chat_id: str) -> None:
    try:
        (chats_dir() / f"{chat_id}.json").unlink()
    except OSError:
        pass


def listing(limit: int = 200) -> list[dict]:
    """The saved chats, newest first, with just what the sidebar shows."""
    out = []
    folder = chats_dir()
    if not folder.is_dir():
        return out
    for path in sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]:
        try:
            chat = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        out.append({"id": chat.get("id", path.stem), "title": chat.get("title") or "Untitled chat",
                    "updated": chat.get("updated", ""), "folder": chat.get("folder")})
    return out


def when(stamp: str) -> str:
    """'14:05' for today, 'Yesterday', a weekday within the last week, otherwise the date."""
    try:
        then = datetime.datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return ""
    days = (datetime.date.today() - then.date()).days
    if days <= 0:
        return then.strftime("%H:%M")
    if days == 1:
        return "Yesterday"
    if days < 7:
        return then.strftime("%A")
    return then.strftime("%Y-%m-%d")
