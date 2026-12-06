"""Checks against the model that is really running that a chat goes on working when you open another one.

It starts a chat, clicks away to a new chat while the first is still answering, asks there too, and waits for
both. Nothing is changed on disk outside a temporary folder: no folder is picked, Homelab and System are off.

    kwin_wayland --virtual --width 1400 --height 950 --socket pacbot-test &
    WAYLAND_DISPLAY=pacbot-test GSK_RENDERER=cairo python3 dev/real_check.py

The model must be running (pacbot up). The two questions are tiny, but they do push your own chat out of the
model's prompt cache, so its next answer starts a little slower.
"""
import os
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
SANDBOX = Path(tempfile.mkdtemp(prefix="pacbot-real-"))
os.environ["XDG_CONFIG_HOME"] = str(SANDBOX / "config")
os.environ["XDG_DATA_HOME"] = str(SANDBOX / "data")

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib  # noqa: E402

from pacbot import config, homelab  # noqa: E402
from pacbot.ui.window import Window  # noqa: E402

homelab.sync = lambda cfg, say=print: False          # this check is about chats, not about the homelab
RESULT = {"ok": False}


def ask(win, text):
    win.input.get_buffer().set_text(text)
    win._on_send()
    return win.live


def steps(win):
    win.quiet = True
    win.homelab_chip.set_active(False)
    win.system_chip.set_active(False)
    win.quiet = False
    win._new_chat()
    win.effort_pick.set_selected(win.effort_keys.index("off") if "off" in win.effort_keys else 0)
    for _ in range(20):
        if win.status["state"] == "running":
            break
        yield 500
    if win.status["state"] != "running":
        print("The model is not running, so there is nothing to check. Start it with: pacbot up")
        return
    print("model:", win.status.get("model_title"))

    a = ask(win, "Count from 1 to 40, one number per line, nothing else.")
    yield 2500
    print(f"chat A after 2.5 s: running={a.running}, answer so far {len(a.answer or '')} characters")
    win._new_chat()                                  # click away while A is still answering
    b = ask(win, "Reply with the single word: pong")
    print(f"clicked away: A running={a.running}, A cancelled={a.session.cancelled}, on screen is B={win.live is b}")

    started = time.monotonic()
    while (a.running or b.running) and time.monotonic() - started < 600:
        yield 1000
    took = time.monotonic() - started
    answer_a = "".join(r["text"] for r in a.chat["records"] if r["t"] == "answer")
    answer_b = "".join(r["text"] for r in b.chat["records"] if r["t"] == "answer")
    print(f"both finished after {took:.0f} s")
    print("A:", [r["t"] for r in a.chat["records"]], "| last number in A:", answer_a.split()[-1] if answer_a.split() else None,
          "| state in the list:", a.state_word() or "-")
    print("B:", [r["t"] for r in b.chat["records"]], "| answer:", answer_b.strip()[:40])
    win._open_chat(a.id)
    yield 500
    print("back in A: same chat object:", win.live is a, "| messages the model remembers:", len(a.session.messages))
    follow = ask(win, "What was the last number you wrote? Answer with the number only.")
    started = time.monotonic()
    while follow.running and time.monotonic() - started < 300:
        yield 1000
    last = [r["text"] for r in a.chat["records"] if r["t"] == "answer"][-1].strip()
    print("A remembers its own conversation:", last[:20])
    RESULT["ok"] = "40" in answer_a and "pong" in answer_b.lower() and "40" in last and not a.session.cancelled
    print("RESULT:", "PASS" if RESULT["ok"] else "FAIL")
    win._closing = True
    win._shut_chats()
    win.close()


def main():
    cfg = config.load()
    app = Adw.Application(application_id="io.github.ptm4.Pacbot.RealCheck", flags=Gio.ApplicationFlags.NON_UNIQUE)
    Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)

    def activate(a):
        win = Window(a, cfg)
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

        GLib.timeout_add(500, advance)

    app.connect("activate", activate)
    app.run([])
    return 0 if RESULT["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
