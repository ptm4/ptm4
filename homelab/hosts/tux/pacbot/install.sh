#!/bin/sh
# Installs pacbot for the current user. Nothing here needs root, and nothing starts at boot.
#
#   sh install.sh             install (or update) it
#   sh install.sh --remove    remove the program; model weights, homelab copy and settings stay
#   sh install.sh --in-place  run it from this folder instead of copying it (for changing the code)
#
# What it does: checks what the program needs and prints the one line to run if something is missing,
# copies the program to ~/.local/share/pacbot/app, and adds the `pacbot` command plus an app-menu entry.
set -eu

here=$(cd "$(dirname "$0")" && pwd)
data="${XDG_DATA_HOME:-$HOME/.local/share}"
app="$data/pacbot/app"
bin="$HOME/.local/bin"
apps="$data/applications"
icons="$data/icons/hicolor/256x256/apps"
icons_svg="$data/icons/hicolor/scalable/apps"
id="io.github.ptm4.Pacbot"
# The icon has its own name. Plasma keeps drawn icons in a cache by name, so when the picture changes,
# change this name too (and add the old one to old_icons) and the desktop shows the new one at once.
icon="pacbot-mascot-red"
old_icons="io.github.ptm4.Pacbot pacbot-mascot"
desktop="$apps/$id.desktop"
desktop_web="$apps/$id.Web.desktop"
mode="${1:-}"

say() { printf '%s\n' "$*"; }

if [ "$(id -u)" = 0 ]; then
    say "Do not run this as root or with sudo. Run it as yourself: sh install.sh"
    exit 1
fi

case "$mode" in
    ""|--in-place) ;;
    --remove)
        if command -v podman >/dev/null 2>&1 && [ -x "$bin/pacbot" ]; then
            "$bin/pacbot" down >/dev/null 2>&1 || true
        fi
        rm -f "$bin/pacbot" "$desktop" "$desktop_web" "$icons/$icon.png" "$icons_svg/$icon.svg"
        case "$app" in */pacbot/app) rm -rf "$app" ;; esac
        say "pacbot is removed."
        say "Still on disk, in $data/pacbot: the model weights (large), the homelab copy and your settings."
        say "To remove the containers and images first, run 'pacbot destroy' before this; add --weights for the weights."
        exit 0 ;;
    *)
        say "Unknown option: $mode"
        say "Use: sh install.sh            (install or update)"
        say "     sh install.sh --remove   (remove)"
        exit 1 ;;
esac

# ---- what the program needs --------------------------------------------------------------------------
missing=""
if ! command -v python3 >/dev/null 2>&1; then
    say "Python 3 is missing. Install it first: sudo pacman -S --needed python"
    exit 1
fi
if ! python3 -c "import gi; gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1')" >/dev/null 2>&1; then
    missing="$missing python-gobject gtk4 libadwaita"
fi
command -v podman >/dev/null 2>&1 || missing="$missing podman"
command -v nvidia-ctk >/dev/null 2>&1 || missing="$missing nvidia-container-toolkit"
command -v rg >/dev/null 2>&1 || missing="$missing ripgrep"
if ! command -v nvidia-smi >/dev/null 2>&1; then
    say "Note: nvidia-smi was not found. The model needs the NVIDIA driver to use the GPU."
fi

# ---- the program -------------------------------------------------------------------------------------
if [ "$mode" = "--in-place" ]; then
    root="$here"
else
    case "$app" in */pacbot/app) ;; *) say "Refusing to install to an unexpected place: $app"; exit 1 ;; esac
    rm -rf "$app"
    mkdir -p "$app"
    cp -R "$here/pacbot" "$here/workspace" "$here/data" "$here/pacbot.conf" "$app/"
    [ -f "$here/README.md" ] && cp "$here/README.md" "$app/"
    find "$app" -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true
    # Where this copy came from, so "pacbot status" can say which source folder the running program is.
    commit=$(git -C "$here" rev-parse --short HEAD 2>/dev/null || true)
    dirty=$(git -C "$here" status --porcelain -- "$here" 2>/dev/null | wc -l | tr -d ' ')
    {
        printf 'source=%s\n' "$here"
        printf 'commit=%s\n' "${commit:-none}"
        printf 'uncommitted=%s\n' "$dirty"
        printf 'installed=%s\n' "$(date +%Y-%m-%dT%H:%M:%S)"
    } > "$app/SOURCE"
    root="$app"
fi
if ! git -C "$here" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    say "Note: $here is not inside a git working copy. pacbot's home is homelab/hosts/tux/pacbot in ptm4;"
    say "      a change made in any other copy is lost at the next install from there."
fi

mkdir -p "$bin" "$apps" "$icons" "$icons_svg" "$data/pacbot/models"
cat > "$bin/pacbot" <<EOF
#!/bin/sh
# Written by pacbot's install.sh. Runs the program in $root
exec env PYTHONPATH="$root\${PYTHONPATH:+:\$PYTHONPATH}" python3 -m pacbot "\$@"
EOF
chmod 755 "$bin/pacbot"

# The vector icon is what the desktop uses at every size; the PNG is for anything that cannot draw SVG.
cp "$here/data/pacbot.svg" "$icons_svg/$icon.svg"
cp "$here/data/logo.png" "$icons/$icon.png"
for old in $old_icons; do rm -f "$icons/$old.png" "$icons_svg/$old.svg"; done
touch "$data/icons/hicolor" "$icons" "$icons_svg"
cat > "$desktop" <<EOF
[Desktop Entry]
Type=Application
Name=pacbot
Comment=A local AI model for the homelab that you start for a job and stop after
Exec=$bin/pacbot gui
Icon=$icon
Terminal=false
Categories=Development;Utility;
StartupWMClass=$id
EOF
# The second entry opens Open WebUI instead of the GTK window. Closing its window stops the model too.
cat > "$desktop_web" <<EOF
[Desktop Entry]
Type=Application
Name=pacbot web
Comment=pacbot in Open WebUI. Closing the window stops the model and frees the GPU
Exec=$bin/pacbot web
Icon=$icon
Terminal=false
Categories=Development;Utility;
StartupWMClass=pacbot
EOF
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$apps" >/dev/null 2>&1 || true
command -v gtk4-update-icon-cache >/dev/null 2>&1 && gtk4-update-icon-cache -q -t -f "$data/icons/hicolor" >/dev/null 2>&1 || true

# The homelab's rules, skills and runbooks: copy them now if a source is reachable. Harmless when it is not.
"$bin/pacbot" homelab sync >/dev/null 2>&1 || true

say "Installed. Program: $root"
say "  Window:   'pacbot' in the app menu, or: pacbot gui"
say "  Browser:  'pacbot web' in the app menu, or: pacbot web   (Open WebUI; closing it stops everything)"
say "  Terminal: pacbot up | pacbot down | pacbot status | pacbot ask 'question'"
if [ -n "$missing" ]; then
    say ""
    say "One thing is left. These packages are missing:$missing"
    say "Run this once, then start the window:"
    say "  sudo pacman -S --needed$missing"
fi
case ":$PATH:" in *":$bin:"*) ;; *) say "Note: $bin is not on your PATH, so type the full path: $bin/pacbot" ;; esac
