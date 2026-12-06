"""Draws the window off-screen with made-up events and saves pictures of it. No model and no Podman needed.

Run it on a throwaway display so the real desktop is not touched:

    kwin_wayland --virtual --width 1400 --height 950 --socket pacbot-test &
    WAYLAND_DISPLAY=pacbot-test GSK_RENDERER=cairo python3 dev/gui_check.py /tmp/shots

GSK_RENDERER=cairo matters: saving pictures through the GPU driver can crash while something else uses the GPU.
Settings, chats and the homelab copy all go to a temporary folder, so your own are not touched.
"""
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
SHOTS = Path(sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="pacbot-shots-"))
SHOTS.mkdir(parents=True, exist_ok=True)
SANDBOX = Path(tempfile.mkdtemp(prefix="pacbot-gui-"))
os.environ["XDG_CONFIG_HOME"] = str(SANDBOX / "config")
os.environ["XDG_DATA_HOME"] = str(SANDBOX / "data")

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from pacbot import chats, config, homelab, service  # noqa: E402
from pacbot.ui.window import Window  # noqa: E402

FAKE = {"state": "stopped"}


def fake_status(cfg):
    running = FAKE["state"] in ("running", "starting")
    return {"state": FAKE["state"], "problems": FAKE.get("problems", []),
            "model": "qwen" if running else None, "model_title": "Qwen3.6 35B-A3B" if running else None,
            "context": 32768, "url": cfg.base_url, "started_at": None, "default_model": "qwen",
            "gpu": {"used_mib": 10650 if running else 1170, "total_mib": 12282, "free_mib": 1632, "util_percent": 3,
                    "name": "test"},
            "models": {k: {"title": m.title, "note": m.note, "weights": "ready", "size_gb": 1} for k, m in cfg.models.items()}}


service.status = fake_status
# No network in a drawing test: the homelab copy and the database are left alone.
homelab.sync = lambda cfg, say=print: False
homelab.Db.tools = lambda self, refresh=False: []

ANSWER = """Here is a function that does it.

```powershell
function Get-LargestFile {
    param([string]$Path = '.', [int]$First = 10)
    Get-ChildItem -Path $Path -Recurse -File |
        Sort-Object Length -Descending |
        Select-Object -First $First FullName, Length
}
```

## How it works

- `Get-ChildItem -Recurse -File` walks the tree and **skips folders**.
- `Sort-Object Length -Descending` puts the *largest* first.

| Parameter | Default | Meaning |
| --- | --- | --- |
| `-Path` | `.` | Where to look |
| `-First` | `10` | How many files to return |

Run it with `Get-LargestFile -Path C:\\Logs`."""

DIFF = ("--- before/pacbot/__main__.py\n+++ after/pacbot/__main__.py\n@@ -20,3 +20,4 @@\n"
        "     st = service.status(cfg)\n-    print(st)\n+    if args.json:\n+        print(json.dumps(st))")


def shot(win, name):
    p = Gtk.WidgetPaintable.new(win)
    snap = Gtk.Snapshot()
    p.snapshot(snap, win.get_width(), win.get_height())
    node = snap.to_node()
    win.get_renderer().render_texture(node, None).save_to_png(str(SHOTS / name))
    print("saved", SHOTS / name)


def say(win, text, plan=False):
    """Puts a user message into the chat on screen the way sending does, without a model behind it."""
    live = win.live
    if win.intro is not None:
        win.transcript.remove(win.intro)
        win.intro = None
    win._put(live, {"t": "user", "text": text, "plan": plan})
    live.chat["title"] = live.chat["title"] or chats.title_from(text)
    live.running = True
    live.started = time.monotonic()
    live.think = live.answer = None
    win._save_chat(live)
    win._send_mode()
    win._reload_history()
    return live


def sidebar(win):
    """What the chat list says, as text: 'title [state]'."""
    out, row = [], win.history.get_first_child()
    while row:
        live = win.lives.get(row.chat_id)
        word = live.state_word() if live else ""
        out.append(row.get_tooltip_text()[:28] + (f" [{word}]" if word else ""))
        row = row.get_next_sibling()
    return out


def steps(win):
    yield 600
    shot(win, "1-stopped.png")

    FAKE["state"] = "unavailable"
    FAKE["problems"] = ["Podman or the NVIDIA container toolkit is not installed. Run: " + service.INSTALL_LINE]
    win._refresh_status()
    yield 500
    shot(win, "2-not-set-up.png")

    FAKE["state"], FAKE["problems"] = "running", []
    win._banner("")
    win._refresh_status()
    yield 500
    a = say(win, "Write a function that lists the ten largest files under a path.")
    win._on_event(a, {"type": "reasoning", "text": "The user wants a PowerShell function. Sort by Length."})
    for i in range(0, len(ANSWER), 23):
        win._on_event(a, {"type": "text", "text": ANSWER[i:i + 23]})
    win._on_event(a, {"type": "reply_end", "timings": {"predicted_per_second": 38.4}, "usage": {"total_tokens": 18100}})
    win._on_event(a, {"type": "turn_end", "note": "", "plan": False})
    yield 700
    shot(win, "3-chat-with-table.png")

    # ---- a second chat that goes on working while the first one is on screen again
    win._set_folder(str(HERE))
    b = say(win, "Add a --json flag to the status command.")
    win._on_event(b, {"type": "reasoning", "text": "I should read the command line module first."})
    win._on_event(b, {"type": "tool_start", "id": "a", "name": "read_file", "title": "Read pacbot/__main__.py"})
    yield 300
    win._open_chat(a.id)                         # click away while chat B is thinking and running a step
    yield 400
    print("after clicking away: B still running:", b.running, "| B cancelled:", b.session.cancelled,
          "| on screen:", win.live.chat["title"][:20])
    win._on_event(b, {"type": "tool_end", "id": "a", "name": "read_file", "ok": True, "output": "    1  import argparse"})
    win._on_event(b, {"type": "reasoning", "text": " Then add the flag."})
    win._on_event(b, {"type": "text", "text": "I will add the flag and print JSON when it is set. "})
    win._on_event(b, {"type": "tool_start", "id": "c", "name": "edit_file", "title": "Edit pacbot/__main__.py"})
    answers = []
    threading.Thread(target=lambda: answers.append(win._approve(b, "edit", "Edit pacbot/__main__.py", DIFF)),
                     daemon=True).start()
    yield 500
    print("chat list while B waits in the background:", sidebar(win))
    shot(win, "4-background-chat-needs-ok.png")

    win._open_chat(b.id)                         # come back: everything that happened meanwhile must be there
    yield 600
    shot(win, "5-back-in-the-working-chat.png")
    print("B kept:", [r["t"] for r in b.chat["records"]], "| answer so far:", repr(b.answer),
          "| card on screen:", win.v_card is not None)
    if win.v_card:
        win.v_card._pick("yes", "Allowed")
    yield 300
    target = str(HERE / "pacbot" / "__main__.py")
    b.session.changes[target] = {"before": "    st = service.status(cfg)\n    print(st)\n",
                                 "after": "    st = service.status(cfg)\n    if args.json:\n        print(json.dumps(st))\n"}
    win._on_event(b, {"type": "changes", "count": 1})
    win._on_event(b, {"type": "tool_end", "id": "c", "name": "edit_file", "ok": True, "output": "Edited pacbot/__main__.py."})
    win._on_event(b, {"type": "text", "text": "Done. `pacbot status --json` now prints the status as JSON."})
    win._on_event(b, {"type": "reply_end", "timings": {"predicted_per_second": 36.0}, "usage": {"total_tokens": 9000}})
    win._on_event(b, {"type": "turn_end", "note": "", "plan": False})
    yield 600
    shot(win, "6-folder-done.png")
    print("edit approval answered:", answers)

    win._review_changes()
    yield 700
    for top in Gtk.Window.get_toplevels():       # the review is its own window: photograph it, then close it
        if top is not win and top.get_visible():
            shot(top, "7-changes-dialog.png")
            top.close()
    b.session.changes.clear()
    win._show_changes()
    yield 300

    # ---- a chat that finishes while another one is on screen is marked in the list
    win._new_chat()
    c = say(win, "Is the pool on opti filling up?")
    win._on_event(c, {"type": "reasoning", "text": "Check the database."})
    win._open_chat(a.id)
    yield 300
    win._on_event(c, {"type": "text", "text": "The pool is at 67% and flat."})
    win._on_event(c, {"type": "reply_end", "timings": {}, "usage": {}})
    win._on_event(c, {"type": "turn_end", "note": "", "plan": False})
    yield 300
    print("chat list after a background chat finished:", sidebar(win))
    shot(win, "8-finished-in-background.png")
    win._open_chat(b.id)
    yield 200
    print("B is the same chat object after coming back:", win.live is b,
          "| C's answer was kept:", [r["text"] for r in c.chat["records"] if r["t"] == "answer"])

    # ---- Homelab and System switch inside a chat instead of starting a new one
    before = win.live.id
    win.system_chip.set_active(True)
    yield 300
    print("System switched in place:", win.live.id == before, "| session.system:", win.live.session.system,
          "| last note:", win.live.chat["records"][-1]["text"][:48])
    win.system_chip.set_active(False)
    yield 200

    # ---- the three modes: what goes through by itself and what still shows a card
    def decide(mode, kind, detail):
        win.mode = mode
        got = []
        t = threading.Thread(target=lambda: got.append(win._approve(win.live, kind, "title", detail)), daemon=True)
        t.start()
        t.join(0.4)
        return got[0] if got else "asks"

    for mode, kind, detail in [("ask", "edit", "diff"), ("after", "edit", "diff"), ("after", "ssh", "df -h"),
                               ("auto", "command", "rm -rf build"), ("auto", "ssh", "df -h"),
                               ("auto", "host", "sudo reboot")]:
        result = decide(mode, kind, detail)
        yield 150
        if win.v_card:
            win.v_card._pick("no", "Denied")
            yield 100
        print(f"mode {mode:<6} {kind:<8} {detail:<14} -> {result}")
    win.mode = "ask"

    # ---- a chat from an earlier run comes back from its file
    win.lives.pop(a.id)
    win._open_chat(a.id)
    yield 600
    shot(win, "9-reopened-from-disk.png")
    print("reopened from disk:", [r["t"] for r in win.live.chat["records"]])
    print("sandbox names differ per chat:", b.session.workspace.name != win.lives[c.id].session.workspace.name)

    FAKE["state"] = "stopped"
    win._closing = True
    win._shut_chats()
    win.close()


def main():
    cfg = config.load()
    app = Adw.Application(application_id="io.github.ptm4.Pacbot.GuiCheck", flags=Gio.ApplicationFlags.NON_UNIQUE)
    Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)

    def activate(a):
        win = Window(a, cfg)
        win.set_default_size(1300, 900)
        win.present()
        gen = steps(win)

        def advance():
            try:
                delay = next(gen)
            except StopIteration:
                a.quit()
                return False
            GLib.timeout_add(delay, advance)
            return False

        GLib.timeout_add(300, advance)

    app.connect("activate", activate)
    return app.run([])


if __name__ == "__main__":
    sys.exit(main())
