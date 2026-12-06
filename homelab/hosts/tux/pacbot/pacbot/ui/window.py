"""The window: a status light and one Start/Stop button on top, saved chats on the left, the chat in the middle,
and under the input the options that shape a chat (folder, plan first, homelab, system, mode, effort).

Every chat that is opened or started in this run is a Live object with its own session. A chat goes on working
when another one is on screen: its events keep updating its own state and its saved file, and when it is shown
again the transcript is drawn from that state, including whatever is still in flight."""
import json
import threading
import time
from pathlib import Path

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from .. import APP_NAME, agent, chats, config, homelab, prompts, service, workspace
from . import widgets as W
from .style import CSS

STATE_WORDS = {"running": "RUNNING", "starting": "STARTING", "stopped": "STOPPED", "unavailable": "NOT SET UP"}
HINT = "Enter sends. Shift+Enter starts a new line. Type /help for commands."

# How much the model may do before you see it. The names follow the ones in the Claude apps.
MODES = {"ask": "Ask before changes", "after": "Approve after edit", "auto": "Auto"}
MODE_TIP = ("Ask before changes: every file change and every command waits for your OK.\n"
            "Approve after edit: file changes are made at once and listed for you to review or undo. "
            "Commands still wait for your OK.\n"
            "Auto: nothing waits, except commands on your real system or over SSH that look destructive "
            "(the list is in pacbot.conf).")



def on_main(fn, *args):
    """Runs fn on the window's thread. Worker threads must never touch widgets themselves."""
    GLib.idle_add(lambda: fn(*args) and False)


class Live:
    """One chat that is open in this run: its saved form, its session with the model, and whatever is in flight.
    Nothing in here is a widget, so a chat can go on working while another one is on screen."""

    def __init__(self, chat, session):
        self.chat = chat                 # the saved form (see chats.py)
        self.session = session
        self.running = False
        self.started = 0.0
        self.think = None                # {"text", "since", "seconds"}: the thought in progress or just finished
        self.answer = None               # the text of the answer in progress, or None
        self.tools = {}                  # id -> title of the steps that are running right now
        self.approval = None             # {"kind", "title", "detail", "answer"} while a decision is waiting
        self.plan_ready = False          # a plan was shown and "Go ahead" has not been pressed yet
        self.stats = ""
        self.compact_offer = False
        self.turn_changes = {}
        self.attention = ""              # "done" when it finished while you were looking at another chat

    @property
    def id(self):
        return self.chat["id"]

    def state_word(self):
        if self.approval:
            return "needs your OK"
        if self.running:
            return "working"
        if self.attention == "done":
            return "new answer"
        return ""


class Window(Gtk.ApplicationWindow):
    def __init__(self, app, cfg):
        super().__init__(application=app, title=APP_NAME)
        self.cfg = cfg
        self.set_default_size(1240, 860)
        self.add_css_class("pacbot")
        provider = Gtk.CssProvider()
        provider.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        self.state_file = config.config_home() / "window.json"
        self.saved = self._load_saved()
        self.status = {"state": "stopped", "problems": [], "models": {}, "gpu": {}, "model": None}
        self.service_busy = False        # a start or stop is in flight
        self.polling = False
        self.lives = {}                  # chat id -> Live, for every chat opened or started in this run
        self.live = None                 # the one on screen
        self.last_activity = time.monotonic()
        self.pending_send = None         # (live, text, shown, plan) waiting for the model to finish starting
        # Widgets of the chat on screen that are still being filled. They belong to the view, not to the chat.
        self.v_thinking = None
        self.v_answer = None
        self.v_holder = {"text": None}
        self.v_tools = {}
        self.v_card = None
        self.v_plan = None
        self.redraw_queued = False
        self.intro = None
        self.quiet = False               # True while options are set by code, so their handlers stay silent
        self.folder = self.saved.get("folder") if self.saved.get("folder") and Path(self.saved["folder"]).is_dir() else None

        self._build()
        self._shortcuts()
        self._new_chat()
        self._reload_history()
        self._warm_homelab()
        self._refresh_status()
        GLib.timeout_add_seconds(2, self._tick)
        GLib.timeout_add_seconds(1, self._second)
        self.connect("close-request", self._on_close)

    # ------------------------------------------------------------ layout

    def _build(self):
        header = Gtk.HeaderBar()
        header.set_show_title_buttons(True)
        self.side_toggle = Gtk.ToggleButton(label="Chats", active=self.saved.get("sidebar", True))
        self.side_toggle.add_css_class("chip")
        self.side_toggle.set_tooltip_text("Show or hide your saved chats (Ctrl+B)")
        self.side_toggle.connect("toggled", self._on_sidebar_toggled)
        self.state_label = W.label("STOPPED", "state", "stopped", wrap=False)
        self.state_detail = W.label("", "dim", "small", wrap=False)
        left = Gtk.Box(spacing=10)
        left.append(self.side_toggle)
        mark = W.logo(32)
        if mark is not None:
            left.append(mark)
        left.append(self.state_label)
        left.append(self.state_detail)
        header.pack_start(left)
        header.set_title_widget(Gtk.Box())
        self.power = W.button("Start", "go", on_click=self._on_power)
        self.power.set_size_request(92, -1)
        header.pack_end(self.power)
        self.model_keys = list(self.cfg.models)
        self.model_pick = Gtk.DropDown.new_from_strings([self.cfg.models[k].title for k in self.model_keys])
        want = self.saved.get("model") if self.saved.get("model") in self.model_keys else self.cfg.default_model
        self.model_pick.set_selected(self.model_keys.index(want))
        self.model_pick.set_tooltip_text("Which model Start loads")
        header.pack_end(self.model_pick)
        self.set_titlebar(header)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.strip = Gtk.Box()
        self.strip.add_css_class("strip")
        self.strip.add_css_class("stopped")
        outer.append(self.strip)
        body = Gtk.Box()
        body.set_vexpand(True)
        outer.append(body)

        # ---- left: saved chats
        self.sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.sidebar.add_css_class("sidebar")
        self.sidebar.set_size_request(250, -1)
        self.sidebar.append(W.button("New chat", on_click=self._new_chat))
        self.sidebar.append(W.label("CHATS", "sidebar-title", wrap=False))
        self.history = Gtk.ListBox()
        self.history.add_css_class("history")
        self.history.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.history.connect("row-activated", lambda _l, row: self._open_chat(row.chat_id))
        side_scroll = Gtk.ScrolledWindow(vexpand=True)
        side_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        side_scroll.set_child(self.history)
        self.sidebar.append(side_scroll)
        self.sidebar.set_visible(self.side_toggle.get_active())
        body.append(self.sidebar)

        # ---- right: the chat
        main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        main.set_hexpand(True)
        body.append(main)

        self.banner = W.label("", "banner", selectable=True)
        self.banner.set_visible(False)
        main.append(self.banner)

        self.changes_bar = Gtk.Box(spacing=10)
        self.changes_bar.add_css_class("changes")
        self.changes_label = W.label("", "small", wrap=False)
        self.changes_label.set_hexpand(True)
        self.changes_bar.append(self.changes_label)
        self.changes_bar.append(W.button("Review", "tiny", on_click=self._review_changes))
        self.changes_bar.set_visible(False)
        main.append(self.changes_bar)

        self.transcript = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.transcript.add_css_class("transcript")
        self.scroller = Gtk.ScrolledWindow(vexpand=True)
        self.scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        clamp = Adw.Clamp(maximum_size=900, tightening_threshold=700)
        clamp.set_child(self.transcript)
        self.scroller.set_child(clamp)
        main.append(self.scroller)

        # ---- the input, and under it everything that shapes the chat
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        row = Gtk.Box(spacing=10)
        self.input = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, accepts_tab=False)
        self.input.add_css_class("input")
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key)
        self.input.add_controller(keys)
        input_scroll = Gtk.ScrolledWindow(hexpand=True)
        input_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        input_scroll.set_min_content_height(40)
        input_scroll.set_max_content_height(190)
        input_scroll.set_propagate_natural_height(True)
        input_scroll.set_child(self.input)
        frame = Gtk.Box()
        frame.add_css_class("inputframe")
        frame.set_hexpand(True)
        frame.append(input_scroll)
        row.append(frame)
        self.send_btn = W.button("Send", "go", on_click=self._on_send)
        self.send_btn.set_valign(Gtk.Align.END)
        self.send_btn.set_size_request(84, -1)
        row.append(self.send_btn)
        box.append(row)

        chips = Gtk.Box(spacing=6)
        self.folder_chip = Gtk.Button(label="Pick a folder")
        self.folder_chip.add_css_class("chip")
        self.folder_chip.add_css_class("folder")
        self.folder_chip.connect("clicked", lambda _b: self._pick_folder())
        chips.append(self.folder_chip)
        self.leave_chip = Gtk.Button(label="✕")
        self.leave_chip.add_css_class("chip")
        self.leave_chip.set_tooltip_text("Leave the folder: back to a plain chat")
        self.leave_chip.connect("clicked", lambda _b: self._set_folder(None))
        chips.append(self.leave_chip)
        self.plan_chip = W.chip(
            "Plan first", self.saved.get("plan", False),
            "On: the model first looks around without changing anything and shows you a plan. It acts only "
            "after you press Go ahead.", self._save)
        chips.append(self.plan_chip)
        self.homelab_chip = W.chip(
            "Homelab", self.saved.get("homelab", True),
            "On: the model knows the homelab, can query its database and can ask to run SSH commands on its hosts.",
            self._on_capability_toggled)
        chips.append(self.homelab_chip)
        self.system_chip = W.chip(
            "System", self.saved.get("system", False),
            "On: the model can read files anywhere on this computer, and can ask to run commands on your real "
            "system. Every such command and every change outside the folder asks you first.",
            self._on_capability_toggled)
        self.system_chip.add_css_class("warn")
        chips.append(self.system_chip)
        chips.append(Gtk.Box(hexpand=True))
        self.mode_keys = list(MODES)
        self.mode_pick = Gtk.DropDown.new_from_strings([MODES[k] for k in self.mode_keys])
        self.mode_pick.add_css_class("chipdrop")
        # An older window.json only knew "ask" on or off; off meant edits went through without asking.
        self.mode = self.saved.get("mode") if self.saved.get("mode") in MODES else \
            ("ask" if self.saved.get("ask", True) else "after")
        self.mode_pick.set_selected(self.mode_keys.index(self.mode))
        self.mode_pick.set_tooltip_text(MODE_TIP)
        self.mode_pick.connect("notify::selected", self._on_mode_changed)
        chips.append(self.mode_pick)
        self.effort_keys = list(self.cfg.effort)
        self.effort_pick = Gtk.DropDown.new_from_strings([f"Effort: {k}" for k in self.effort_keys])
        self.effort_pick.add_css_class("chipdrop")
        want = self.saved.get("effort") if self.saved.get("effort") in self.effort_keys else self.cfg.effort_default
        self.effort_pick.set_selected(self.effort_keys.index(want))
        self.effort_pick.set_tooltip_text(
            "How long the model may think before it answers. Off is instant and best for simple questions. "
            "High is slowest and best for hard problems. It applies from your next message.")
        self.effort_pick.connect("notify::selected", lambda *_: self._save())
        chips.append(self.effort_pick)
        box.append(chips)

        foot = Gtk.Box(spacing=10)
        self.footer = W.label(HINT, "note", wrap=False)
        self.footer.set_hexpand(True)
        self.footer.set_ellipsize(Pango.EllipsizeMode.END)
        foot.append(self.footer)
        self.compact_btn = W.button("Compact", "tiny", on_click=self._compact)
        self.compact_btn.set_tooltip_text("Summarise this chat so far to free the model's memory")
        self.compact_btn.set_visible(False)
        foot.append(self.compact_btn)
        box.append(foot)

        clamp2 = Adw.Clamp(maximum_size=900, tightening_threshold=700)
        clamp2.set_child(box)
        clamp2.set_hexpand(True)
        holder = Gtk.Box()
        holder.add_css_class("inputbox")
        holder.append(clamp2)
        main.append(holder)
        self.set_child(outer)
        self._show_folder()

    def _shortcuts(self):
        ctl = Gtk.ShortcutController()
        ctl.set_scope(Gtk.ShortcutScope.GLOBAL)

        def add(keys, fn):
            ctl.add_shortcut(Gtk.Shortcut.new(Gtk.ShortcutTrigger.parse_string(keys),
                                              Gtk.CallbackAction.new(lambda *_: (fn(), True)[1])))

        add("<Control>n", self._new_chat)
        add("<Control>b", lambda: self.side_toggle.set_active(not self.side_toggle.get_active()))
        add("<Control>l", self.input.grab_focus)
        add("Escape", self._stop_turn)
        self.add_controller(ctl)

    # ------------------------------------------------------------ saved choices

    def _load_saved(self):
        try:
            return json.loads(self.state_file.read_text())
        except (OSError, ValueError):
            return {}

    def _save(self):
        if self.quiet:
            return
        data = {"folder": self.folder, "mode": self.mode, "plan": self.plan_chip.get_active(),
                "homelab": self.homelab_chip.get_active(), "system": self.system_chip.get_active(),
                "effort": self.effort_keys[self.effort_pick.get_selected()],
                "sidebar": self.side_toggle.get_active(),
                "model": self.model_keys[self.model_pick.get_selected()]}
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            self.state_file.write_text(json.dumps(data, indent=2) + "\n")
        except OSError:
            pass

    def _on_sidebar_toggled(self, *_):
        self.sidebar.set_visible(self.side_toggle.get_active())
        self._save()

    # ------------------------------------------------------------ the service: status, start, stop

    def _busy(self):
        """True while any chat is working or waiting for a decision, on screen or not."""
        return any(l.running or l.approval for l in self.lives.values())

    def _tick(self):
        self._refresh_status()
        self._idle_check()
        return True

    def _second(self):
        live = self.live
        if live and live.running:
            wait = " It is waiting for your OK." if live.approval else ""
            self.footer.set_text(f"Working for {int(time.monotonic() - live.started)} s.{wait} Esc or Stop ends it.")
        return True

    def _idle_check(self):
        """Stops a model nobody is using, so the graphics card is not left occupied."""
        minutes = self.cfg.idle_stop_minutes
        if minutes <= 0 or self.status["state"] != "running" or self.service_busy:
            return
        if self._busy() or self.pending_send:
            self.last_activity = time.monotonic()
            return
        if time.monotonic() - self.last_activity < minutes * 60:
            return
        self.last_activity = time.monotonic()
        self._note(self.live, f"The model was stopped after {minutes} minutes without a question. "
                              "Send a message and it starts again.", record=False)
        self._notify("pacbot stopped the model", f"Nothing was asked for {minutes} minutes. The GPU is free.")
        self._on_power()

    def _refresh_status(self):
        if self.polling:
            return
        self.polling = True

        def work():
            try:
                st = service.status(self.cfg)
            except Exception as e:   # the status light must never take the window down
                st = {"state": "unavailable", "problems": [str(e)], "models": {}, "gpu": {}, "model": None}
            on_main(self._apply_status, st)

        threading.Thread(target=work, daemon=True).start()

    def _apply_status(self, st):
        self.polling = False
        was = self.status["state"]
        self.status = st
        state = st["state"]
        for w in (self.state_label, self.strip):
            for c in STATE_WORDS:
                w.remove_css_class(c)
            w.add_css_class(state)
        self.state_label.set_text(STATE_WORDS[state])
        g = st.get("gpu") or {}
        vram = f"GPU memory {g['used_mib'] / 1024:.1f} of {g['total_mib'] / 1024:.1f} GB" if g else ""
        if state in ("running", "starting"):
            self.state_detail.set_text("  ".join(x for x in (st.get("model_title") or "", vram) if x))
        else:
            self.state_detail.set_text(vram)
        self.set_title(f"{APP_NAME}: {STATE_WORDS[state].lower()}")
        if state == "running" and was != "running":
            self.last_activity = time.monotonic()

        if not self.service_busy:
            self.power.remove_css_class("go")
            self.power.remove_css_class("stop")
            if state in ("running", "starting"):
                self.power.set_label("Stop")
                self.power.add_css_class("stop")
            else:
                self.power.set_label("Start")
                self.power.add_css_class("go")
            self.power.set_sensitive(state != "unavailable")
            self.model_pick.set_sensitive(state == "stopped")
            if state == "unavailable":
                self._banner("\n".join(st["problems"]), bad=True)
            elif self.banner.has_css_class("bad") and state == "running":
                self._banner("")
        self._send_mode()
        if self.pending_send and state == "running":
            (live, text, shown, plan), self.pending_send = self.pending_send, None
            if live.id in self.lives and not live.running:
                self._send_to(live, text, shown, plan)

    def _banner(self, text, bad=False):
        self.banner.set_text(text)
        self.banner.set_visible(bool(text))
        if bad:
            self.banner.add_css_class("bad")
        else:
            self.banner.remove_css_class("bad")

    def _on_power(self):
        if self.service_busy:
            return
        starting = self.status["state"] not in ("running", "starting")
        key = self.model_keys[self.model_pick.get_selected()]
        self._save()
        self.service_busy = True
        self.power.set_sensitive(False)
        self.model_pick.set_sensitive(False)
        self.power.set_label("Starting" if starting else "Stopping")
        self._banner(f"Starting {self.cfg.models[key].title} ..." if starting else "Stopping ...")
        if not starting:
            self.pending_send = None
            for live in list(self.lives.values()):       # stopping the model stops every chat that is working
                if live.running:
                    self._cancel(live)

        def work():
            error = ""
            try:
                if starting:
                    service.up(self.cfg, key, say=lambda t: on_main(self._banner, t))
                else:
                    service.down(self.cfg, say=lambda t: None)
            except (service.ServiceError, config.ConfigError) as e:
                error = str(e)
            except Exception as e:
                error = f"Unexpected problem: {e}"
            on_main(self._power_done, error)

        threading.Thread(target=work, daemon=True).start()

    def _power_done(self, error):
        self.service_busy = False
        if error:
            self._banner(error, bad=True)
            if self.pending_send:
                live, _text, shown, _plan = self.pending_send
                self.pending_send = None
                if live is self.live:
                    self.input.get_buffer().set_text(shown)     # nothing is lost: the message goes back into the box
                self._note(live, "The model did not start, so your message was not sent. It is back in the box.",
                           record=False)
        else:
            self._banner("")
        self._refresh_status()

    # ------------------------------------------------------------ options under the input

    def _show_folder(self):
        if self.folder:
            self.folder_chip.set_label("Folder: " + Path(self.folder).name)
            self.folder_chip.set_tooltip_text(
                f"{self.folder}\nThe model can read and change files here. Picking another folder starts a new "
                "chat; this one stays in the list and goes on working.")
        else:
            self.folder_chip.set_label("Pick a folder")
            self.folder_chip.set_tooltip_text("Let the model work inside one folder: read, search, edit, run commands.")
        self.leave_chip.set_visible(bool(self.folder))

    def _on_mode_changed(self, *_):
        self.mode = self.mode_keys[self.mode_pick.get_selected()]
        self._save()
        if self.mode == "ask":
            # Going back to asking also takes back any "allow all in this chat" given earlier.
            for live in self.lives.values():
                live.session.always = {"edit": False, "command": False}

    def _on_capability_toggled(self):
        """Homelab and System can be switched in the middle of a chat. The chat is kept; the model gets the
        new tools, and the instructions that go with them, from the next message on."""
        if self.quiet:
            return
        self._save()
        live = self.live
        homelab_on, system_on = self.homelab_chip.get_active(), self.system_chip.get_active()
        changed = [f"Homelab is now {'on' if homelab_on else 'off'}"] if homelab_on != live.chat["homelab"] else []
        changed += [f"System is now {'on' if system_on else 'off'}"] if system_on != live.chat["system"] else []
        live.chat["homelab"], live.chat["system"] = homelab_on, system_on
        live.session.set_capabilities(homelab_on, system_on)
        if live.chat["records"]:
            if changed:
                self._note(live, " and ".join(changed) + " for this chat, from your next message.")
                self._save_chat(live)
        else:
            self._show(live)                 # an empty chat just shows its opening text again
        self._warm_homelab()

    def _warm_homelab(self):
        """Refreshes the homelab copy and the database's tool list in the background, so the first homelab
        question does not have to wait for opti or for a sleeping share."""
        if not self.homelab_chip.get_active():
            return

        def work():
            try:
                homelab.sync(self.cfg, say=lambda t: None)
                homelab.Db(self.cfg).tools(refresh=True)
            except Exception:
                pass                     # the chat itself reports what is missing when it matters

        threading.Thread(target=work, daemon=True).start()

    def _pick_folder(self):
        dialog = Gtk.FileDialog(title="Folder the model may work in")
        if self.folder:
            dialog.set_initial_folder(Gio.File.new_for_path(self.folder))

        def done(d, result):
            try:
                chosen = d.select_folder_finish(result)
            except GLib.Error:
                return
            if chosen and chosen.get_path():
                self._set_folder(chosen.get_path())

        dialog.select_folder(self, None, done)

    def _set_folder(self, folder):
        self.folder = folder
        self._save()
        self._show_folder()
        self._new_chat()

    # ------------------------------------------------------------ chats: new, saved, reopened, left running

    def _make_live(self, chat):
        session = agent.Session(self.cfg, chat["folder"], homelab=chat["homelab"], system=chat["system"],
                                ident=chat["id"])
        live = Live(chat, session)
        session.events = lambda e: on_main(self._on_event, live, e)
        session.approve = lambda kind, title, detail: self._approve(live, kind, title, detail)
        if chat["messages"]:
            session.restore(chat["messages"], chat["changes"])
        self.lives[live.id] = live
        return live

    def _leave(self, live):
        """Called when another chat comes on screen. A chat that is working is left alone and carries on.
        An idle one is saved and its sandbox is let go; an empty one is forgotten."""
        if live is None:
            return
        if self.pending_send and self.pending_send[0] is live and not live.chat["records"]:
            return                               # its first message is waiting for the model to start
        if not live.chat["records"] and not live.running:
            self.lives.pop(live.id, None)
            return
        self._save_chat(live)
        if not live.running and not live.approval:
            threading.Thread(target=live.session.close, daemon=True).start()

    def _cancel(self, live):
        """Stops what a chat is doing. A decision it was waiting for counts as a no."""
        live.session.cancel()
        if live.approval:
            live.approval["answer"]("no")

    def _new_chat(self):
        self._leave(self.live)
        chat = chats.new(self.folder, self.homelab_chip.get_active(), self.system_chip.get_active())
        self._show(self._make_live(chat))

    def _open_chat(self, chat_id):
        if self.live and self.live.id == chat_id:
            return
        live = self.lives.get(chat_id)
        if live is None:
            chat = chats.load(chat_id)
            if chat is None:
                self._reload_history()
                return
            if chat.get("folder") and not Path(chat["folder"]).is_dir():
                chat["folder"] = None            # the folder is gone; the chat can still be read and continued
            live = self._make_live(chat)
        self._leave(self.live)
        self._show(live)

    def _show(self, live):
        """Puts a chat on screen: its options, everything said so far, and whatever is still in flight."""
        self.live = live
        live.attention = ""
        self.quiet = True
        self.folder = live.chat.get("folder")
        self.homelab_chip.set_active(bool(live.chat.get("homelab")))
        self.system_chip.set_active(bool(live.chat.get("system")))
        self.quiet = False
        self._show_folder()

        child = self.transcript.get_first_child()
        while child:
            self.transcript.remove(child)
            child = self.transcript.get_first_child()
        self.v_thinking = self.v_answer = self.v_card = self.v_plan = self.intro = None
        self.v_holder = {"text": None}
        self.v_tools = {}

        if not live.chat["records"] and not live.running:
            self._intro()
        for record in live.chat["records"]:
            self._render(record)
        # What is still in flight: a thought, an answer being written, steps that are running, a waiting decision.
        if live.think is not None:
            done = live.think["seconds"] is not None
            self.v_thinking = W.Thinking(seconds=live.think["seconds"]) if done else \
                W.Thinking(elapsed=time.monotonic() - live.think["since"])
            self.v_thinking.set_text(live.think["text"])
            self.transcript.append(self.v_thinking)
        if live.answer is not None:
            self._begin_answer(live)
            self.v_answer.set_text(live.answer)
        for step_id, title in live.tools.items():
            self.v_tools[step_id] = W.ToolStep(title)
            self.transcript.append(self.v_tools[step_id])
        if live.approval:
            self._show_card(live)
        if live.plan_ready and not live.running:
            self._show_plan(live)

        self.footer.set_text(live.stats or HINT)
        self.compact_btn.set_visible(live.compact_offer and not live.running)
        self._show_changes()
        self._send_mode()
        self._reload_history()
        self._scroll_down()
        self.input.grab_focus()

    def _intro(self):
        intro = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        intro.set_margin_top(30)
        picture = W.logo(96)
        if picture is not None:
            picture.set_margin_bottom(8)
            intro.append(picture)
        if self.folder:
            intro.append(W.label(f"Working in {Path(self.folder).name}", "empty-title"))
            intro.append(W.label(
                "Ask for a change, a review or an explanation. The model reads and edits files in this folder. "
                "Commands it runs happen in a throwaway container, not on your system.", "dim"))
        else:
            intro.append(W.label("Ask anything", "empty-title"))
            intro.append(W.label("This is a plain chat. Pick a folder below to let the model work on files.", "dim"))
        if self.homelab_chip.get_active():
            intro.append(W.label(
                "Homelab is on. The model knows the hosts and the standing rules, can query the homelab database, "
                "and can run SSH commands on the hosts.", "dim"))
        if self.system_chip.get_active():
            intro.append(W.label(
                "System is on. The model can read files anywhere on this computer, change files outside the "
                "folder and run commands on your real system.", "dim"))
        intro.append(W.label("A chat keeps working when you open another one. Its line on the left shows when it "
                             "is done or needs you.", "dim"))
        self.transcript.append(intro)
        self.intro = intro

    def _save_chat(self, live):
        live.chat["messages"] = live.session.messages
        live.chat["changes"] = live.session.changes
        try:
            chats.save(live.chat)
        except OSError:
            pass

    def _reload_history(self):
        child = self.history.get_first_child()
        while child:
            self.history.remove(child)
            child = self.history.get_first_child()
        for item in chats.listing():
            row = Gtk.ListBoxRow()
            row.chat_id = item["id"]
            line = Gtk.Box(spacing=4)
            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            text.set_hexpand(True)
            title = W.label(item["title"], "history-title", wrap=False)
            title.set_ellipsize(Pango.EllipsizeMode.END)
            text.append(title)
            where = Path(item["folder"]).name if item.get("folder") else "chat"
            sub = Gtk.Box(spacing=6)
            sub.append(W.label(f"{chats.when(item['updated'])}  ·  {where}", "dim", "small", wrap=False))
            live = self.lives.get(item["id"])
            word = live.state_word() if live else ""
            if word:
                sub.append(W.label(word, "small", "hist-" + word.split()[0], wrap=False))
            text.append(sub)
            line.append(text)
            remove = W.button("✕", "tiny", "ghost", on_click=lambda i=item["id"]: self._delete_chat(i))
            remove.set_tooltip_text("Delete this chat")
            remove.set_valign(Gtk.Align.CENTER)
            line.append(remove)
            row.set_child(line)
            row.set_tooltip_text(item["title"])
            self.history.append(row)
            if self.live and item["id"] == self.live.id:
                self.history.select_row(row)

    def _delete_chat(self, chat_id):
        live = self.lives.pop(chat_id, None)
        if live is not None:
            self._cancel(live)
            live.chat["records"] = []            # so nothing writes it back
            threading.Thread(target=live.session.close, daemon=True).start()
        chats.delete(chat_id)
        if self.live is live and live is not None:
            self.live = None
            self._new_chat()
        self._reload_history()

    # ------------------------------------------------------------ drawing the chat on screen

    def _add(self, widget):
        bottom = self._at_bottom()
        self.transcript.append(widget)
        if bottom:
            self._scroll_down()

    def _at_bottom(self):
        adj = self.scroller.get_vadjustment()
        return adj.get_value() + adj.get_page_size() >= adj.get_upper() - 60

    def _scroll_down(self):
        def go():
            adj = self.scroller.get_vadjustment()
            adj.set_value(adj.get_upper() - adj.get_page_size())
            return False
        GLib.idle_add(go)
        GLib.timeout_add(60, go)

    def _put(self, live, record, save=True):
        """Adds one finished piece to a chat. It is kept in the chat, and drawn only if that chat is on screen."""
        if save:
            live.chat["records"].append(record)
        if live is self.live:
            self._render(record)

    def _render(self, r):
        """Draws one saved piece of a chat. A chat on screen and a reopened one are drawn by the same code."""
        kind = r["t"]
        if kind == "user":
            row = W.who_row("YOU")
            if r.get("plan"):
                row.append(W.label("PLAN FIRST", "plan-tag", wrap=False))
            self._add(row)
            self._add(W.label(r["text"], "msg-user", "msg-text", selectable=True))
        elif kind == "thinking":
            box = W.Thinking(seconds=r.get("seconds", 0))
            box.set_text(r["text"])
            self._add(box)
        elif kind == "answer":
            text = r["text"]
            self._add(W.who_row("MODEL", lambda: text))
            answer = W.Answer()
            answer.set_text(text)
            self._add(answer)
        elif kind == "tool":
            step = W.ToolStep(r["title"])
            step.finish(r["ok"], r["output"])
            self._add(step)
        elif kind == "note":
            self._add(W.label(r["text"], "note", selectable=True))
        elif kind == "error":
            self._add(W.label(r["text"], "error", selectable=True))
        elif kind == "summary":
            self._add(W.label("Everything above was summarised to free the model's memory. The model now works "
                              "from the summary below.", "divider"))
            box = Gtk.Expander(label="Summary of the earlier conversation")
            box.add_css_class("dim")
            box.set_child(W.label(r["text"], "thinking", selectable=True))
            self._add(box)
        elif kind == "changed":
            paths = r["paths"]
            names = ", ".join(sorted(Path(p).name for p in paths)[:6]) + (" ..." if len(paths) > 6 else "")
            card = Gtk.Box(spacing=10)
            card.add_css_class("tool")
            text = W.label(f"Changed in this step: {names}", "tool-title", wrap=False)
            text.set_hexpand(True)
            text.set_ellipsize(Pango.EllipsizeMode.END)
            card.append(text)
            card.append(W.button("Review", "tiny", on_click=self._review_changes))
            card.append(W.button("Undo these", "tiny", on_click=lambda: self._undo(paths)))
            self._add(card)

    def _note(self, live, text, record=True):
        if live is not None:
            self._put(live, {"t": "note", "text": text}, save=record)

    def _begin_answer(self, live):
        # Each answer keeps its own text for its Copy button, also after the next answer has started.
        holder = {"text": None}
        self.v_holder = holder
        self._add(W.who_row("MODEL", lambda h=holder, l=live: h["text"] if h["text"] is not None else (l.answer or "")))
        self.v_answer = W.Answer()
        self._add(self.v_answer)

    def _show_card(self, live):
        a = live.approval
        self.v_card = W.ApprovalCard(a["kind"], a["title"], a["detail"], a["answer"])
        self._add(self.v_card)
        self._scroll_down()

    def _show_plan(self, live):
        self.v_plan = W.PlanCard(lambda: self._send_to(live, "Go ahead with the plan.", "Go ahead with the plan.", False))
        self._add(self.v_plan)

    def _show_changes(self):
        count = len(self.live.session.changes) if self.live else 0
        self.changes_bar.set_visible(count > 0)
        self.changes_label.set_text(
            f"{count} file{'s' if count != 1 else ''} changed in this chat. Review shows the diff and can undo it.")

    def _review_changes(self):
        if self.live:
            W.ChangesDialog(self.live.session, self._undo).present(self)

    def _undo(self, paths):
        live = self.live
        done, problems = [], []
        for path in list(paths):
            try:
                live.session.undo(path)
                done.append(Path(path).name)
            except (agent.ToolError, OSError, KeyError) as e:
                problems.append(str(e) if not isinstance(e, KeyError) else f"{Path(path).name} was already put back.")
        if done:
            self._note(live, "Put back: " + ", ".join(done) + ".")
        for problem in problems:
            self._put(live, {"t": "error", "text": problem})
        self._show_changes()
        self._save_chat(live)

    # ------------------------------------------------------------ sending

    def _on_key(self, _ctl, keyval, _code, mods):
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and not (mods & Gdk.ModifierType.SHIFT_MASK):
            self._on_send()
            return True
        return False

    def _send_mode(self):
        """The Send button is Stop while the chat on screen is working."""
        running = bool(self.live and self.live.running)
        self.send_btn.remove_css_class("go")
        self.send_btn.remove_css_class("stop")
        self.send_btn.set_label("Stop" if running else "Send")
        self.send_btn.add_css_class("stop" if running else "go")
        self.send_btn.set_sensitive(running or self.status["state"] != "unavailable")

    def _stop_turn(self):
        if self.live and self.live.running:
            self._cancel(self.live)

    def _take_input(self):
        buf = self.input.get_buffer()
        text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False).strip()
        buf.set_text("")
        return text

    def _on_send(self):
        live = self.live
        if live.running:
            self._stop_turn()
            return
        buf = self.input.get_buffer()
        if not buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False).strip():
            return
        if self.pending_send and self.pending_send[0] is live:
            return                               # this chat's message is already waiting for the model to start
        text = self._take_input()
        shown, plan = text, self.plan_chip.get_active()
        command = prompts.parse(text)
        if command:
            name, args = command
            if name == "new":
                return self._new_chat()
            if name == "help":
                return self._note(live, prompts.help_text(self.folder), record=False)
            if name == "compact":
                return self._compact()
            if name == "undo":
                return self._undo(sorted(live.session.changes)) if live.session.changes else \
                    self._note(live, "This chat has not changed any file.", record=False)
            if name == "plan":
                if not args:
                    return self._note(live, "Say what to plan: /plan <what you want done>", record=False)
                text = shown = args
                plan = True
            else:
                templates = prompts.available(self.folder)
                if name not in templates:
                    return self._note(live, f"There is no command called /{name}. Type /help to see them.", record=False)
                text = prompts.expand(templates[name], args)
        state = self.status["state"]
        if state == "unavailable":
            return self._note(live, "pacbot is not set up yet. The red line at the top says what is missing.",
                              record=False)
        if state != "running":
            # One action instead of two: sending while the model is off starts it, then sends.
            self.pending_send = (live, text, shown, plan)
            if state == "stopped" and not self.service_busy:
                self._on_power()
            self.footer.set_text("Starting the model. Your message is sent as soon as it is ready.")
            return
        self._send_to(live, text, shown, plan)

    def _send_to(self, live, text, shown, plan):
        if live.running:
            return
        if live is self.live:
            if self.intro is not None:
                self.transcript.remove(self.intro)
                self.intro = None
            if self.v_plan:
                self.v_plan.retire()
                self.v_plan = None
        live.plan_ready = False
        self._put(live, {"t": "user", "text": shown, "plan": plan})
        if not live.chat["title"]:
            live.chat["title"] = chats.title_from(shown)
        live.running = True
        live.started = self.last_activity = time.monotonic()
        live.think = live.answer = None
        live.stats = ""
        session = live.session
        live.turn_changes = {path: entry["after"] for path, entry in session.changes.items()}
        session.effort = self.effort_keys[self.effort_pick.get_selected()]
        session.context = self.status.get("context") or session.context
        self._save_chat(live)                    # so the chat is in the list from its first message on
        threading.Thread(target=session.send, args=(text, plan), daemon=True).start()
        if live is self.live:
            self.compact_btn.set_visible(False)
            self._send_mode()
            self._scroll_down()
        self._reload_history()

    def _compact(self):
        live = self.live
        if live is None or live.running:
            return
        if self.status["state"] != "running":
            return self._note(live, "Start the model first: it writes the summary.", record=False)
        live.running = True
        live.started = self.last_activity = time.monotonic()
        session = live.session
        session.context = self.status.get("context") or session.context
        threading.Thread(target=session.compact, daemon=True).start()
        self.compact_btn.set_visible(False)
        self._send_mode()
        self._reload_history()

    # ------------------------------------------------------------ what comes back from a chat, shown or not

    def _redraw(self):
        self.redraw_queued = False
        live = self.live
        if live is None:
            return False
        bottom = self._at_bottom()
        if self.v_thinking is not None and live.think is not None:
            self.v_thinking.set_text(live.think["text"])
        if self.v_answer is not None and live.answer is not None:
            self.v_answer.set_text(live.answer)
        if bottom:
            self._scroll_down()
        return False

    def _queue_redraw(self):
        if not self.redraw_queued:
            self.redraw_queued = True
            GLib.timeout_add(50, self._redraw)

    def _on_event(self, live, e):
        if live.id not in self.lives:
            return                       # a chat that was deleted while it was still working
        shown = live is self.live
        kind = e["type"]
        if kind == "reasoning":
            if live.think is None or live.think["seconds"] is not None:
                live.think = {"text": "", "since": time.monotonic(), "seconds": None}
                if shown:
                    self.v_thinking = W.Thinking()
                    self._add(self.v_thinking)
            live.think["text"] += e["text"]
            if shown:
                self._queue_redraw()
        elif kind == "text":
            if live.answer is None:
                live.answer = ""
                if live.think is not None and live.think["seconds"] is None:
                    live.think["seconds"] = int(time.monotonic() - live.think["since"])
                if shown:
                    if self.v_thinking is not None:
                        self.v_thinking.done()
                    self._begin_answer(live)
            live.answer += e["text"]
            if shown:
                self._queue_redraw()
        elif kind == "reply_end":
            if shown:
                self._redraw()
                if self.v_thinking is not None:
                    self.v_thinking.done()
                self.v_holder["text"] = live.answer
                self.v_thinking = self.v_answer = None
            if live.think is not None and live.think["text"].strip():
                seconds = live.think["seconds"]
                if seconds is None:
                    seconds = int(time.monotonic() - live.think["since"])
                live.chat["records"].append({"t": "thinking", "text": live.think["text"].strip(), "seconds": seconds})
            if live.answer and live.answer.strip():
                live.chat["records"].append({"t": "answer", "text": live.answer})
            live.think = live.answer = None
            self._stats(live, e.get("timings") or {}, e.get("usage") or {})
        elif kind == "tool_start":
            live.tools[e["id"]] = e["title"]
            if shown:
                self.v_tools[e["id"]] = W.ToolStep(e["title"])
                self._add(self.v_tools[e["id"]])
        elif kind == "tool_end":
            title = live.tools.pop(e["id"], e.get("name", "step"))
            live.chat["records"].append({"t": "tool", "title": title, "ok": e["ok"], "output": e["output"][:6000]})
            if shown:
                step = self.v_tools.pop(e["id"], None)
                if step:
                    step.finish(e["ok"], e["output"])
            self._save_chat(live)
        elif kind == "changes":
            if shown:
                self._show_changes()
        elif kind == "note":
            self._note(live, e["text"])
        elif kind == "error":
            self._put(live, {"t": "error", "text": e["text"]})
        elif kind == "compacted":
            self._put(live, {"t": "summary", "text": e["text"]})
            live.stats = "The chat was summarised. The model's memory is nearly empty again."
            live.compact_offer = False
        elif kind == "turn_end":
            self._turn_end(live, e)

    def _turn_end(self, live, e):
        shown = live is self.live
        if e.get("note"):
            self._note(live, e["note"])
        live.running = False
        live.tools = {}
        self.last_activity = time.monotonic()
        # In the two modes where edits are not asked about first, say what this turn changed and offer the review.
        if self.mode != "ask":
            touched = [p for p, entry in live.session.changes.items() if live.turn_changes.get(p) != entry["after"]]
            if touched:
                self._put(live, {"t": "changed", "paths": touched})
        live.plan_ready = bool(e.get("plan"))
        if shown:
            self.footer.set_text(live.stats or HINT)
            self.compact_btn.set_visible(live.compact_offer)
            if live.plan_ready:
                self._show_plan(live)
            self._send_mode()
            self.input.grab_focus()
        else:
            live.attention = "done"
        self._save_chat(live)
        self._reload_history()
        self._notify("pacbot is done", live.chat["title"] or "The answer is ready.")

    def _stats(self, live, timings, usage):
        bits = []
        if timings.get("predicted_per_second"):
            bits.append(f"{timings['predicted_per_second']:.0f} tokens per second")
        ctx = self.status.get("context")
        if usage.get("total_tokens") and ctx:
            used = 100 * usage["total_tokens"] // ctx
            bits.append(f"{used}% of the model's memory used by this chat")
            live.compact_offer = used >= 50
        live.stats = "   ".join(bits)

    def _approve(self, live, kind, title, detail):
        """Called on a chat's worker thread. Depending on the mode it answers by itself, or the decision is put to
        the user: as a card when the chat is on screen, as a mark in the list and a notification when it is not."""
        if live.id not in self.lives:
            return "no"
        mode = self.mode
        if mode == "auto":
            if kind not in ("ssh", "host") or not self.cfg.risky(detail):
                return "yes"
            title = "Auto stopped here, this one looks destructive. " + title
        elif mode == "after" and kind in ("edit", "host_edit"):
            return "yes"
        done = threading.Event()
        result = {"choice": "no"}

        def answer(choice):
            if done.is_set():
                return
            result["choice"] = choice
            live.approval = None
            if live is self.live:
                self.v_card = None
            self.last_activity = time.monotonic()
            done.set()
            GLib.idle_add(lambda: self._reload_history() and False)

        def show():
            if live.id not in self.lives or live.session.cancelled:
                done.set()
                return
            live.approval = {"kind": kind, "title": title, "detail": detail, "answer": answer}
            if live is self.live:
                self._show_card(live)
            self._reload_history()
            self._notify("pacbot needs your OK", f"{live.chat['title'] or 'A chat'}: {title}")

        on_main(show)
        done.wait()
        return result["choice"]

    def _notify(self, title, body):
        """A desktop notification, but only when you are looking at something else."""
        if self.is_active():
            return
        try:
            note = Gio.Notification.new(title)
            note.set_body(body)
            self.get_application().send_notification("pacbot", note)
        except Exception:
            pass

    # ------------------------------------------------------------ closing

    def _shut_chats(self):
        """Stops every chat, saves it, and removes the sandboxes. The transcripts stay on disk."""
        sessions = []
        for live in list(self.lives.values()):
            self._cancel(live)
            if live.chat["records"]:
                self._save_chat(live)
            sessions.append(live.session)

        def cleanup():
            for session in sessions:
                try:
                    session.close()
                except Exception:
                    pass
            try:
                workspace.stop_all(self.cfg)     # a last sweep, in case a sandbox outlived its chat
            except Exception:
                pass

        threading.Thread(target=cleanup, daemon=False).start()

    def _on_close(self, *_):
        if getattr(self, "_closing", False):
            return False
        working = sum(1 for l in self.lives.values() if l.running)
        if self.status["state"] in ("running", "starting"):
            body = "It keeps its GPU memory until it is stopped. Stop it now, or leave it running for the terminal?"
            if working:
                body = (f"{working} chat{'s are' if working != 1 else ' is'} still working and will be stopped "
                        "either way; what was done so far is saved. ") + body
            dialog = Adw.AlertDialog.new("The model is still running", body)
            dialog.add_response("cancel", "Keep pacbot open")
            dialog.add_response("leave", "Quit, leave the model running")
            dialog.add_response("stop", "Stop it and quit")
            dialog.set_response_appearance("stop", Adw.ResponseAppearance.DESTRUCTIVE)
            dialog.set_default_response("stop")
            dialog.set_close_response("cancel")

            def chosen(_d, response):
                if response == "cancel":
                    return
                self._closing = True
                self._save()
                self._shut_chats()
                if response == "stop":
                    service.down(self.cfg, say=lambda t: None)
                self.close()

            dialog.connect("response", chosen)
            dialog.present(self)
            return True
        self._save()
        self._shut_chats()
        return False
