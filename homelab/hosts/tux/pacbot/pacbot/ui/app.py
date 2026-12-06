"""Entry point of the window. One window per login session; starting it again brings the open one forward."""
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio  # noqa: E402

from .. import APP_ID, config  # noqa: E402


def main(argv=None) -> int:
    try:
        cfg = config.load()
    except config.ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    app = Adw.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
    Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)

    def activate(a):
        from .window import Window
        win = a.get_active_window() or Window(a, cfg)
        win.present()

    app.connect("activate", activate)
    return app.run(argv if argv is not None else sys.argv[:1])


if __name__ == "__main__":
    sys.exit(main())
