# CS2 on tux (CachyOS): what we changed and why

Compiled 2026-11-24 from three sessions (2026-11-11 performance, 2026-11-20 paste,
2026-11-23 mouse/inspect links), checked against the live config on that date.

## The machine

- RTX 4070 Ti, NVIDIA 620.73, Ryzen 7 5800X (`amd-pstate-epp`), kernel `linux-cachyos` 7.3.5
- KDE Plasma on **Wayland**
- Two 2560×1440 @ 144 Hz monitors: DP-2 (main, left) and DP-1. Display scale 1 on both.
- CS2 runs the **native Linux build**, not Proton.

## Current launch options (Steam → CS2 → Properties → Launch Options)

```
gamescope -w 1920 -h 1080 -W 2560 -H 1440 -r 144 -f -S stretch -F linear --force-grab-cursor --prefer-output DP-2 -- game-performance %command%
```

| Part | What it does |
|---|---|
| `gamescope` | Runs CS2 in its own small compositor, so we control how the low resolution is scaled up (see below) |
| `-w 1920 -h 1080` | Resolution the game renders at |
| `-W 2560 -H 1440` | Resolution of the monitor it's shown on |
| `-r 144` | Refresh rate cap/target |
| `-f` | Gamescope fullscreen |
| `-S stretch` | Fill the whole screen. `-S fit` gives black bars instead |
| `-F linear` | Smooth upscale filter, closest to NVIDIA GPU scaling on Windows |
| `--force-grab-cursor` | Gamescope locks the mouse itself. Fixes "mouse won't move in game" |
| `--prefer-output DP-2` | Open on the main monitor, not DP-1 |
| `game-performance` | CachyOS tool: switches the CPU power profile to Performance only while the game runs |

Edit launch options in Steam's UI, not in `localconfig.vdf`: Steam rewrites that file while it's
running and drops hand edits.

In game: **1920×1080, 16:9**. The saved video config is currently fullscreen-windowed
(borderless). That's fine under gamescope, since gamescope itself is fullscreen.

## 1. Resolution scaling: why 1080p looked different from Windows

- **Windows:** exclusive fullscreen at a low resolution makes the NVIDIA driver scale the image
  (GPU scaling). These monitors only offer 1080p up to 75 Hz, so for 144 Hz the driver was
  scaling 1080p → 1440p.
- **Linux/Wayland:** CS2's "fullscreen" is a borderless window and the screen stays at 1440p.
  XWayland/KWin stretch the 1080p image with their own softer filter, so it looked blurrier and
  different. A real mode switch isn't an option either, since 1080p and 4:3 modes cap at 75 Hz.
- **Fix:** gamescope, which lets us choose the filter. 1080p → 1440p is a 1.33× scale, so:
  - `-F linear`: smooth, most like Windows. **This is what's set.**
  - `-F fsr`: sharper, try it if linear looks soft.
  - `-F nearest`: don't. Uneven pixel widths at a 1.33× scale.
- For stretched 4:3 later: `-w 1280 -h 960` with `-S stretch`, and set the game to 1280×960.
- For no scaling at all: drop gamescope and run 2560×1440 natively.

## 2. Getting gamescope installed (the update)

- `sudo pacman -S gamescope` failed because the package lists were stale (mirror 404s, bad
  signature). On Arch, always update and install together: `sudo pacman -Syu gamescope mangohud`.
- That pulled a full system update (418 packages, a new kernel and NVIDIA 615 → 620).

## 3. "CS2 won't launch" after the update

Two separate causes:

1. **No reboot yet.** Old kernel + old NVIDIA module with the new driver libraries →
   `nvidia-smi` "Driver/library version mismatch" and CS2 couldn't start Vulkan. **Always reboot
   after a kernel or NVIDIA update before gaming.**
2. **Steam had switched CS2 to Proton 11.0** and was launching the Windows `cs2.exe`. Fixed in
   Properties → Compatibility by **unchecking** "Force the use of a specific Steam Play
   compatibility tool". Currently CS2 has no compat tool set (native), as it should.

## 4. Mouse not moving in game

After the KWin 6.8.3 update (likely trigger, not confirmed), gamescope stopped locking the
pointer inside its window on Wayland, so mouse movement didn't reach the game.
**Fix: `--force-grab-cursor`** in the launch options. If it ever acts up again: Alt+Tab out and
back, or click once inside the game window.

## 5. Inspect links (`steam://run/730//+csgo_econ_action_preview …`) did nothing

A Windows Steam installed under Wine (`~/.wine`) had registered itself as the `steam://`
handler, so browser links ran `wine start` instead of reaching the real Steam.
**Fix:** `xdg-mime default steam.desktop x-scheme-handler/steam`, which writes
`x-scheme-handler/steam=steam.desktop` into `~/.config/mimeapps.list`. If the browser asks
which app to open links with, choose Steam, not Wine.

Still there: `~/.local/share/applications/wine-protocol-steam.desktop`. Running the Wine Steam
again could take the links back. Delete it if you don't use that Windows Steam.

## 6. Copy & paste into the game

Gamescope gives CS2 its own clipboard, separate from the desktop, so Ctrl+V does nothing.

- **Bridge script:** `~/.local/bin/cs2paste` copies the desktop clipboard into CS2's gamescope
  display while the game runs: copy normally, run `cs2paste`, then Ctrl+V in game. It needs
  `xclip`, which is **not installed yet** (`sudo pacman -S xclip`), so it's **untested**. You can
  bind it to a key in KDE System Settings → Shortcuts → Add New → Command.
- **No-install workaround for console commands:** put the command in a `.cfg` file in
  `~/.local/share/Steam/steamapps/common/Counter-Strike Global Offensive/game/csgo/cfg/`
  and run `exec <name>` in the console.
- **Crosshair:** saved that way as `cfg/crosshair.cfg` and loaded with `exec crosshair`. We added
  `cl_crosshaircolor 5`, without which CS2 ignores the custom RGB values. CS2 saves crosshair
  settings, so it only needs running once.

## 7. CPU performance mode

- "powersave" on this CPU is not slow: `amd-pstate-epp` only has `performance` and `powersave`,
  and the Balanced profile still boosts to 4.7 GHz on demand.
- `game-performance` in the launch line raises the profile to Performance only while the game
  runs. The saved default is Balanced. While a game runs, `powerprofilesctl list-holds` should
  show "Launched with CachyOS game-performance utility". Confirmed working on 2026-11-24.
- GameMode isn't installed and isn't needed, since `game-performance` covers the same thing.

## 8. Things from the Linux CS2 guide we deliberately skipped

From the Steam guide (sharedfiles id 3466879448):

| Guide item | Why skipped |
|---|---|
| Liquorix kernel | `linux-cachyos` is already tuned for the same thing |
| `nohz_full=1 mitigations=off` | Doesn't help games / gives up security for little. `nowatchdog` was already set |
| `nvidia-drm.modeset=1` | Already on |
| `LD_PRELOAD=""` | Already empty. Only worth trying for input lag (it mostly disables the Steam overlay) |
| nvidia-settings tweaks | Mostly no-ops on Wayland; VSync there is OpenGL-only and CS2 is Vulkan. Never turn off anisotropic filtering |
| LatencyFleX | Proton only, and CS2 is native |
| `PULSE_LATENCY_MSEC=60` | Only if audio crackles |

## 9. Mouse DPI and sensitivity

**We never changed anything here.** None of the sessions touched DPI. Current state:

- In-game: `sensitivity 1.7`, `m_yaw 0.022`, `zoom_sensitivity_ratio 1`. Same numbers as on
  Windows give the same feel, as long as the mouse DPI is the same.
- **DPI is set on the mouse itself** (its button or the vendor's software, which may need
  Windows or a Linux tool such as Piper/libratbag). Linux doesn't change it.
- **KDE pointer acceleration has never been set**, so it's on KDE's default (Adaptive).
  `~/.config/kcminputrc` has no acceleration setting. Unverified: I'm not sure whether that
  acceleration reaches CS2 through gamescope. To be safe, set System Settings → Mouse &
  Touchpad → **Acceleration profile: Flat**. It only affects the desktop pointer and rules it out.

## Still open

- [ ] `sudo pacman -S xclip`, then test `cs2paste`
- [ ] Optionally delete `~/.local/share/applications/wine-protocol-steam.desktop`
- [ ] Optionally set KDE mouse acceleration to Flat (section 9)
- [ ] Optional: `mangohud` after `--` in the launch line for an FPS/frametime overlay
- VRR is "Never" on both monitors. Fine for CS2; turning it on (DP-2 → Automatic) mainly helps
  frame-generation games like Cyberpunk.
