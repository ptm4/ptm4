"""The pieces of the transcript: a question, an answer that fills in as it arrives, a tool step, a permission card."""
import re

from pathlib import Path

from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from ..config import APP_DIR


def label(text="", *classes, wrap=True, selectable=False, markup=False):
    w = Gtk.Label(xalign=0, wrap=wrap, selectable=selectable)
    w.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    if markup:
        w.set_markup(text)
    else:
        w.set_text(text)
    for c in classes:
        w.add_css_class(c)
    return w


def logo(size):
    """The pacbot picture at a given size, or nothing when the file is missing."""
    path = APP_DIR / "data" / ("logo-small.png" if size <= 96 else "logo.png")
    if not path.is_file():
        return None
    picture = Gtk.Image.new_from_file(str(path))
    picture.set_pixel_size(size)          # an Image is drawn at exactly this size; a Picture would grow
    picture.set_overflow(Gtk.Overflow.HIDDEN)
    picture.add_css_class("logo")
    picture.set_halign(Gtk.Align.START)
    picture.set_valign(Gtk.Align.CENTER)
    return picture


def button(text, *classes, on_click=None):
    b = Gtk.Button(label=text)
    b.add_css_class("pbtn")
    for c in classes:
        b.add_css_class(c)
    if on_click:
        b.connect("clicked", lambda _b: on_click())
    return b


# ---------------------------------------------------------------- markdown, just enough of it

TABLE_LINE = re.compile(r"^\s*\|.*\|\s*$")
TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")


def _with_tables(segments):
    """Pulls markdown tables out of the text pieces, so they can be drawn with their columns lined up."""
    out = []
    for kind, lang, body in segments:
        if kind != "text":
            out.append((kind, lang, body))
            continue
        buf, table = [], []

        def flush_text():
            if "\n".join(buf).strip():
                out.append(("text", "", "\n".join(buf)))
            buf.clear()

        def flush_table():
            if len(table) >= 2 and any(TABLE_RULE.match(row) for row in table[1:2]):
                flush_text()
                out.append(("table", "", "\n".join(table)))
            else:
                buf.extend(table)
            table.clear()

        for line in body.split("\n"):
            if TABLE_LINE.match(line):
                table.append(line)
            else:
                if table:
                    flush_table()
                buf.append(line)
        if table:
            flush_table()
        flush_text()
    return out


def table_text(body):
    """A markdown table as plain text with padded columns, for a monospace label."""
    rows = []
    for line in body.split("\n"):
        if TABLE_RULE.match(line):
            continue
        rows.append([re.sub(r"[`*]", "", c).strip() for c in line.strip().strip("|").split("|")])
    if not rows:
        return body
    cols = max(len(r) for r in rows)
    rows = [r + [""] * (cols - len(r)) for r in rows]
    widths = [min(60, max(len(r[i]) for r in rows)) for i in range(cols)]
    lines = ["  ".join(c[:60].ljust(widths[i]) for i, c in enumerate(r)).rstrip() for r in rows]
    lines.insert(1, "  ".join("\u2500" * w for w in widths))
    return "\n".join(lines)


def diff_markup(text):
    """A unified diff as Pango markup: added lines green, removed lines red, the rest dim."""
    out = []
    for line in text.split("\n"):
        esc = GLib.markup_escape_text(line)
        if line.startswith("+") and not line.startswith("+++"):
            out.append(f'<span foreground="#7fd992">{esc}</span>')
        elif line.startswith("-") and not line.startswith("---"):
            out.append(f'<span foreground="#ff8a84">{esc}</span>')
        elif line.startswith(("@@", "---", "+++")):
            out.append(f'<span foreground="#8f8c87">{esc}</span>')
        else:
            out.append(esc)
    return "\n".join(out)


def split_segments(text):
    """Cuts an answer into ('text', '', body), ('code', language, body) and ('table', '', body) pieces."""
    return _with_tables(_split_fences(text))


def _split_fences(text):
    segments, buf, in_code, lang = [], [], False, ""
    for line in text.split("\n"):
        m = re.match(r"^\s*```+\s*([\w+#.-]*)\s*$", line)
        if m and (in_code or not line.strip().startswith("````")):
            if in_code:
                segments.append(("code", lang, "\n".join(buf)))
                in_code = False
            else:
                if "\n".join(buf).strip():
                    segments.append(("text", "", "\n".join(buf)))
                in_code, lang = True, m.group(1)
            buf = []
        else:
            buf.append(line)
    if in_code:
        segments.append(("code", lang, "\n".join(buf)))
    elif "\n".join(buf).strip():
        segments.append(("text", "", "\n".join(buf)))
    return segments


def _inline(piece):
    """Bold, italic and links in one run of already-escaped text that holds no code span."""
    piece = re.sub(r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)", r'<a href="\2">\1</a>', piece)
    piece = re.sub(r"\*\*([^*\n]+)\*\*", r"<b>\1</b>", piece)
    piece = re.sub(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])", r"<i>\1</i>", piece)
    return piece


def to_markup(text):
    """Markdown text to Pango markup. Anything half-typed stays as plain characters, so the result is always valid."""
    out = []
    for line in text.strip("\n").split("\n"):
        esc = GLib.markup_escape_text(line)
        heading = re.match(r"^(#{1,4})\s+(.*)$", esc)
        if heading:
            esc = heading.group(2)
        else:
            esc = re.sub(r"^(\s*)[-*]\s+", "\\1\u2022 ", esc)
        parts = re.split(r"(`[^`\n]+`)", esc)
        esc = "".join(f"<tt>{p[1:-1]}</tt>" if p.startswith("`") and p.endswith("`") and len(p) > 2 else _inline(p)
                      for p in parts)
        if heading:
            size = {1: "x-large", 2: "large"}.get(len(heading.group(1)), "medium")
            esc = f'<span size="{size}" weight="bold">{esc}</span>'
        out.append(esc)
    markup = "\n".join(out)
    try:
        Pango.parse_markup(markup, -1, "\0")
        return markup
    except GLib.Error:
        return GLib.markup_escape_text(text.strip("\n"))


class CodeBlock(Gtk.Box):
    def __init__(self, lang, body):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("code")
        self.body_text = ""
        head = Gtk.Box(spacing=8)
        head.add_css_class("code-head")
        self.lang = label(lang or "code", "dim", "small", wrap=False)
        self.lang.set_hexpand(True)
        head.append(self.lang)
        self.copy = button("Copy", "tiny", on_click=self._copy)
        head.append(self.copy)
        self.append(head)
        self.body = label("", "code-body", wrap=False, selectable=True)
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        scroller.set_child(self.body)
        self.append(scroller)
        self.update(lang, body)

    def update(self, lang, body):
        if body != self.body_text:
            self.body_text = body
            self.body.set_text(body)
        self.lang.set_text(lang or "code")

    def _copy(self):
        Gdk.Display.get_default().get_clipboard().set(self.body_text)
        self.copy.set_label("Copied")
        GLib.timeout_add(1200, lambda: self.copy.set_label("Copy") and False)


class Answer(Gtk.Box):
    """The model's answer. set_text() can be called many times while it streams; only what changed is redrawn."""

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.parts = []          # (kind, widget, last body)

    def set_text(self, text):
        segments = split_segments(text)
        for i, (kind, lang, body) in enumerate(segments):
            if i < len(self.parts) and self.parts[i][0] == kind:
                _k, widget, last = self.parts[i]
                if last != (lang, body):
                    if kind == "code":
                        widget.update(lang, body)
                    elif kind == "table":
                        widget.set_text(table_text(body))
                    else:
                        widget.set_markup(to_markup(body))
                    self.parts[i] = (kind, widget, (lang, body))
                continue
            for _k, widget, _l in self.parts[i:]:
                self.remove(widget)
            del self.parts[i:]
            if kind == "code":
                widget = CodeBlock(lang, body)
            elif kind == "table":
                widget = label(table_text(body), "table", wrap=False, selectable=True)
            else:
                widget = label(to_markup(body), "msg-text", selectable=True, markup=True)
            self.append(widget)
            self.parts.append((kind, widget, (lang, body)))
        for _k, widget, _l in self.parts[len(segments):]:
            self.remove(widget)
        del self.parts[len(segments):]


class Thinking(Gtk.Expander):
    """The model's reasoning, folded away unless the user wants to read it. While it runs it shows a clock."""

    def __init__(self, seconds=None, elapsed=0):
        """seconds: how long a finished thought took. elapsed: how long a still running one has been going,
        for a chat that kept thinking while another one was on screen."""
        super().__init__(label="Thinking")
        self.add_css_class("dim")
        self.text = label("", "thinking", selectable=True)
        self.set_child(self.text)
        self.seconds = int(elapsed)
        self.running = seconds is None
        if self.running:
            GLib.timeout_add_seconds(1, self._tick)
        else:
            self.seconds = seconds
            self._finished_label()

    def _tick(self):
        if not self.running:
            return False
        self.seconds += 1
        self.set_label(f"Thinking  {self.seconds} s")
        return True

    def _finished_label(self):
        self.set_label(f"Thought for {self.seconds} s" if self.seconds else "Thought it through")

    def set_text(self, text):
        self.text.set_text(text.strip())

    def done(self):
        if self.running:
            self.running = False
            self._finished_label()


class ToolStep(Gtk.Box):
    """One thing the model did in the folder: a line that opens to show the result."""

    def __init__(self, title):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("tool")
        row = Gtk.Box(spacing=8)
        self.spinner = Gtk.Spinner(spinning=True)
        row.append(self.spinner)
        self.state = label("", "tool-ok", wrap=False)
        self.state.set_visible(False)
        row.append(self.state)
        shown = title if len(title) <= 140 else title[:137] + "..."
        self.title = label(shown, "tool-title", wrap=False)
        self.title.set_ellipsize(Pango.EllipsizeMode.END)
        self.title.set_hexpand(True)
        self.title.set_tooltip_text(title)
        row.append(self.title)
        self.toggle = button("Show", "tiny", on_click=self._toggle)
        self.toggle.set_visible(False)
        row.append(self.toggle)
        self.append(row)
        self.out = label("", "tool-out", selectable=True)
        self.out.set_visible(False)
        self.append(self.out)

    def finish(self, ok, output):
        self.spinner.set_spinning(False)
        self.spinner.set_visible(False)
        self.state.set_text("done" if ok else "failed")
        if not ok:
            self.state.remove_css_class("tool-ok")
            self.state.add_css_class("tool-bad")
        self.state.set_visible(True)
        text = output if len(output) <= 5000 else output[:5000] + "\n[...]"
        self.out.set_text(text)
        self.toggle.set_visible(bool(text.strip()))
        if not ok:
            self._toggle()

    def _toggle(self):
        show = not self.out.get_visible()
        self.out.set_visible(show)
        self.toggle.set_label("Hide" if show else "Show")


class ApprovalCard(Gtk.Box):
    """Asks before a file is changed or a command is run. answer(choice) gets 'yes', 'always' or 'no'."""

    def __init__(self, kind, title, detail, answer):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.add_css_class("approve")
        self.answer = answer
        self.append(label(title, "approve-title"))
        shown = detail if len(detail) <= 6000 else detail[:6000] + "\n[...]"
        if kind in ("edit", "host_edit"):
            body = label(diff_markup(shown), "tool-out", wrap=False, selectable=True, markup=True)
        else:
            body = label(shown, "tool-out", wrap=False, selectable=True)
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroller.set_max_content_height(300)
        # Tall enough to show a short diff or command whole; longer ones scroll inside the card.
        scroller.set_min_content_height(min(300, 19 * (shown.count("\n") + 1) + 22))
        scroller.set_child(body)
        self.append(scroller)
        self.buttons = Gtk.Box(spacing=8)
        self.buttons.append(button("Allow", "go", on_click=lambda: self._pick("yes", "Allowed")))
        if kind in ("edit", "command"):   # SSH and anything on the real system is asked about every single time
            always = "Allow all edits in this chat" if kind == "edit" else "Allow all commands in this chat"
            self.buttons.append(button(always, on_click=lambda: self._pick("always", "Allowed for the rest of this chat")))
        self.buttons.append(button("Deny", on_click=lambda: self._pick("no", "Denied")))
        self.append(self.buttons)

    def _pick(self, choice, shown):
        if self.answer is None:
            return
        answer, self.answer = self.answer, None
        self.remove(self.buttons)
        self.append(label(shown, "note"))
        self.remove_css_class("approve")
        self.add_css_class("tool")
        answer(choice)

    def cancel(self):
        self._pick("no", "Not answered")


def chip(text, active, tooltip, on_toggle):
    """A small on/off option that sits under the input, the way the big apps show a chat's tools."""
    b = Gtk.ToggleButton(label=text, active=active)
    b.add_css_class("chip")
    b.set_tooltip_text(tooltip)
    b.connect("toggled", lambda _b: on_toggle())
    return b


def who_row(name, get_text=None):
    """The small 'YOU' / 'MODEL' line above a message. For an answer it carries a Copy button."""
    row = Gtk.Box(spacing=8)
    row.append(label(name, "who", *(["model"] if get_text else []), wrap=False))
    if get_text:
        copy = button("Copy", "tiny", "ghost")

        def do_copy():
            Gdk.Display.get_default().get_clipboard().set(get_text())
            copy.set_label("Copied")
            GLib.timeout_add(1200, lambda: copy.set_label("Copy") and False)

        copy.connect("clicked", lambda _b: do_copy())
        row.append(copy)
    return row


class PlanCard(Gtk.Box):
    """Shown under a plan: one button to go ahead. Anything else the user types adjusts the plan instead."""

    def __init__(self, on_go):
        super().__init__(spacing=10)
        self.add_css_class("approve")
        self.append(label("That is the plan. Nothing has been changed yet.", "approve-title", wrap=False))
        spacer = Gtk.Box(hexpand=True)
        self.append(spacer)
        self.go = button("Go ahead", "go", on_click=lambda: self._go(on_go))
        self.append(self.go)

    def _go(self, on_go):
        self.go.set_sensitive(False)
        on_go()

    def retire(self):
        self.go.set_sensitive(False)


class ChangesDialog(Adw.Dialog):
    """Every file this chat changed, with its diff and a way to put it back."""

    def __init__(self, session, on_undo):
        super().__init__(title="Files changed in this chat", content_width=820, content_height=620)
        self.session, self.on_undo = session, on_undo
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        outer.add_css_class("pacbot")        # the dialog is its own window, so it carries the look itself
        outer.add_css_class("dialog")
        head = Adw.HeaderBar()
        self.undo_all = button("Undo all", "stop", on_click=self._undo_all)
        head.pack_start(self.undo_all)
        outer.append(head)
        self.list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.list.add_css_class("transcript")
        scroller = Gtk.ScrolledWindow(vexpand=True)
        scroller.set_child(self.list)
        outer.append(scroller)
        self.set_child(outer)
        self._fill()

    def _fill(self):
        child = self.list.get_first_child()
        while child:
            self.list.remove(child)
            child = self.list.get_first_child()
        paths = sorted(self.session.changes)
        self.undo_all.set_sensitive(bool(paths))
        if not paths:
            self.list.append(label("Nothing is changed any more.", "dim"))
            return
        self.list.append(label(
            "These are the files the model edited or created. Files changed by a command it ran are not listed. "
            "Undo puts a file back as it was before this chat, unless it has been changed again since.", "dim"))
        for path in paths:
            entry = self.session.changes[path]
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            box.add_css_class("code")
            head = Gtk.Box(spacing=8)
            head.add_css_class("code-head")
            kind = "created" if entry["before"] is None else "edited"
            name = label(f"{self.session._rel(Path(path))}   ({kind})", "tool-title", wrap=False)
            name.set_hexpand(True)
            name.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            head.append(name)
            head.append(button("Undo", "tiny", on_click=lambda p=path: self._undo(p)))
            box.append(head)
            diff = self.session.change_diff(path)
            body = label(diff_markup(diff if len(diff) <= 20000 else diff[:20000] + "\n[...]"), "code-body",
                         wrap=False, selectable=True, markup=True)
            scroll = Gtk.ScrolledWindow()
            scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
            scroll.set_child(body)
            box.append(scroll)
            self.list.append(box)

    def _undo(self, path):
        self.on_undo([path])
        self._fill()

    def _undo_all(self):
        self.on_undo(sorted(self.session.changes))
        self._fill()
