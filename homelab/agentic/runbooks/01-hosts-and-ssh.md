# Homelab hosts & SSH

> Core facts (host table, both key regimes, repo location) live in
> [`../rules/01-homelab-context.md`](../rules/01-homelab-context.md), which is auto-loaded every
> session. This runbook is the deeper reference — read it when the summary isn't enough.
>
> Live per-host detail (containers, ports, mounts, timers) is regenerated nightly on opti into
> `../generated/` (not in git; `probe.py --wire claude` pulls a local copy, and
> `hl_search_docs` reads opti's). Prefer that over re-probing — after checking its `Generated:` line.

## Hosts

LAN `192.168.1.0/24`, gateway `192.168.1.1` (TP-Link Archer — **the LAN's DHCP server since Sept 2026**; Pi-hole's DHCP must stay off).

### tux / ptm — 192.168.1.3
The workstation, where Claude Code runs. **Dual-boot:** `tux` is the CachyOS side, `ptm` the
Windows 11 side — the ptm4 working copy is `E:\REPO\ptm4` on Windows (local NTFS). Runs no
homelab services and nothing depends on it. tux mounts opti's Samba share at `~/opti` (CIFS
3.1.1). Both `ptm.lan` and `tux.lan` resolve in Pi-hole.

### opti — 192.168.1.11
Storage, control plane and (since 2026-09-10) the app tier. Debian 12, Intel i5-3570, 31 GiB RAM.
- **OpenMediaVault** web UI on `:80` — **UI/monitoring only since the ZFS migration**; it no
  longer owns the live share. Don't edit `/etc/samba/*` (OMV leftovers) *or*
  `/etc/homelab/samba-red.conf` in place — the repo copy `homelab/hosts/opti/samba/samba-red.conf`
  is the source, deployed by copy.
- **ZFS pool `red`** (single 4 TB WD Red Plus vdev, migrated from mergerfs 2026-07-25):
  share root `red/fs` → `/srv/red/fs`, exported as `\\opti\red` via
  `/etc/homelab/samba-red.conf` (hand-managed — **not** OMV's smb.conf; OMV is UI/monitoring
  only now). Everything else in the homelab mounts this. The old sda+sdb pair's weekly
  "attic" cold copy and `homelab-coldcopy.timer` were **retired 2026-09-24** (moved to
  `homelab/hosts/opti/retired/`) — pool `red` currently has **no second copy**. `sdb`
  (ST500DM002) is now the boot disk (ext4 root, ~5% used, 272 reallocated sectors); `sda`
  (Hitachi HTS5475, NTFS) is unused and mounted read-only. Device letters on opti are
  **not stable** — don't assume last session's mapping still holds.
- **Agent dispatcher** on `:9099` (`hl-agent-dispatcher.service`) — enable/disable + run-now for
  the runners, driven by the webapp.
- **homelab-db** on `:9100` (`homelab-db.service`) — read-only JSON API + MCP over
  `homelab.db`, the queryable index of every report, host fact and runbook. Fed by
  `homelab-db-ingest.timer` (`*:12,42`). The database lives on its own ZFS dataset
  `red/opsdb` (**not** under `red/fs`, so it is unreachable over CIFS — SQLite WAL over a
  network filesystem is unsafe). See [`09-homelab-db.md`](09-homelab-db.md).
- Self-hosted **x86 CI runner** (`actions.runner.ptm4-ptm4.opti`), xrdp on `:3389`.
- **App tier** in `/srv/docker/compose` (moved from rpi 2026-09-10): dashboard webapp behind
  nginx TLS on `:8443` (`webapp.lan`; source `homelab/hosts/opti/apps/webapp.v3.Fable/`, deployed
  by `opti-apps-deploy.yml`), **Vaultwarden** on `:443` (`bitwarden.rpi.lan`), **notes** on `:3002`,
  Dozzle `:9999`, hltv-api, and the **Discord bot fleet** (`discord-weather`, `-healthdigest`,
  `-jellyfin`, `-sports`, `-hltv`) — control APIs on the internal Docker network only, so
  **manage bots via the webapp, never by editing their files**.
- SSH: `ssh opti` (user `ptm`; key `~/.ssh/homelab` on tux, `~/.ssh/optiplex_omv` on ptm). Also
  reachable with `~/.claude/opti_key` from tux.

### plex — 192.168.1.12
Hypervisor. Dell OptiPlex 7050 Micro (i7-7700T, 8 GB in one of two SODIMM slots, max 32 GB, one
256 GB NVMe), bare-metal **Proxmox VE 9** (Debian 13), ZFS root (`rpool`, single disk). The first
host built entirely from the repo (installed 2026-12-05).
- Web UI and API on `:8006` (`https://plex.lan:8006`; `root` or `ptm`, realm Linux PAM). Looking
  is fine, changing anything there is a bug.
- Host files from `homelab/hosts/plex/host/` (`plex-deploy.yml`); guests from
  `homelab/hosts/plex/tofu/` (`plex-guests.yml`, OpenTofu with the token `tofu@pve!ci`).
- Guests use `192.168.1.13` to `.23`, VMID = 100 + last octet.
- Self-hosted CI runner, label `plex` (`/home/ptm/actions-runner`). hl-arch-agent on `:8787`.
- **CPU lock:** the BIOS (even 1.27.0) pins the CPU at 800 MHz at every power-on, most likely
  because it cannot identify the power adapter. `plex-cpu-unlock.service` re-enables Turbo at
  boot (3.3 to 3.6 GHz, burst power capped at 45 W). If plex ever feels slow, check
  `systemctl status plex-cpu-unlock` first.
- No homelab-autoupdate, no auto-reboot. Updates: supervised `apt full-upgrade`, never
  `apt upgrade`.
- SSH: `ssh plex` (user `ptm`, key `~/.ssh/homelab` on tux; key-only, passwordless sudo).

### rpi — 192.168.1.10
**DNS only — a network appliance** since the 2026-09-09 rebuild. Ubuntu 24.04 on a Raspberry Pi 4,
3.7 GiB RAM, booting from a **USB SSD** (the SD card died 2026-09-08).
- **Pi-hole v6** in Docker: the LAN's only DNS server, ~15 local A records. **DHCP is off** —
  the router serves it. Whitelist a domain with `pihole allow <domain>`. systemd-resolved stays
  disabled (its :53 TCP stub breaks Pi-hole's bind — runbook 10 addendum).
- **Dozzle agent** `:7007`. Exactly two containers; runbook 10 has the test before adding any.
- Self-hosted **ARM64 CI runner**.
- SSH: `ssh rpi` (user `ptm`; key `~/.ssh/homelab` on tux, `~/.ssh/rpi` on ptm).

### noblenumbat — 192.168.1.6
Media stack. Ubuntu 24.04, Intel i7-8665U, 16 GB. A Dell Latitude 7400 laptop with sleep masked;
its real failure mode is **thermal**, not software (the whole-host outage on 2026-07-16 was a
cooling problem, not Jellyfin).
- **Jellyfin** `:8096` (HW transcode via `/dev/dri/renderD128`), **Kavita** `:5000`.
- *arr stack: Sonarr `:8989`, Radarr `:7878`, Lidarr `:8686`, Bazarr `:6767`.
- Behind **Gluetun** VPN (`network_mode: service:gluetun`, so they share its netns and lose all
  connectivity with it — an intentional kill-switch): qBittorrent, SABnzbd, Prowlarr `:9696`,
  Mylar3 `:8090`, FlareSolverr `:8191`. Portainer on `:9000`.
- Media lives on **opti**, not locally: `/mnt/opti-library`, `/mnt/opti-shows`, `/mnt/opti-media`.
- Compose at `/opt/yams/docker-compose.yaml` (repo source: `homelab/hosts/noblenumbat/`).
  Watchtower was removed 2026-07-25 — image updates are report-only via software-inventory,
  applied deliberately with `docker compose pull`.
- **Uptime Kuma** `:3001` (host network; moved off opti 2026-09-10 so it watches opti from outside).
- **ntfy** `:2586` — the homelab's phone push server (added 2026-09-24/25, off opti for the
  same reason as Uptime Kuma). 17 containers total.
- SSH: `ssh noblenumbat` (user `ptm`; key `~/.ssh/homelab` on tux, `~/.ssh/noblenumbat` on ptm).

### android — 192.168.1.54
Galaxy S10 (SM-G973U), unrooted, Termux. Runs the local llama.cpp server on `:8080` (Qwen2.5-3B)
— see the local-LLM runbook. **Frequently offline**; treat it as intermittent and let callers
degrade gracefully.
- SSH: `ssh android` — **port 8022, user `u0_a204`**, `~/.ssh/homelab`. **tux only** — ptm has no
  android alias or key.
- Unrooted, so privileged commands go through adb over localhost.
- Wi-Fi MAC randomization makes the lease bounce (seen at `.54` and `.126`). Pi-hole has a
  record for `.54`; if it drifts, either pin a DHCP reservation (after disabling MAC
  randomization for the home SSID) or rely on `android.lan`.

## Keys — two regimes, don't mix them

**1. Interactive** (from the workstation, i.e. you). Both boots have `~/.ssh/config` aliases, so
`ssh <alias>` just works: on **tux** the shared key `~/.ssh/homelab` for all four; on **ptm**
(Windows, config added 2026-09-24) per-host `~/.ssh/optiplex_omv`, `~/.ssh/rpi`,
`~/.ssh/noblenumbat`, no android. Verify what an alias resolves to:

```bash
ssh -G <alias> | grep -iE '^(hostname|port|user|identityfile) '
```

`~/.claude/opti_key` is a second, persistent key for `ptm@192.168.1.11`.

**2. Collectors / runners** (on opti, fanning out to every host). A *different* key,
`~/.ssh/hl_agents`, selected by `HL_SSH_KEY`, with targets in `HL_HOSTS`
(`opti=127.0.0.1,rpi=192.168.1.10,noblenumbat=192.168.1.6` by default) — both set in
`/etc/hl-agents.env`. The runners reach opti *over SSH to itself* so every host takes one
uniform code path. See `homelab/tools/collectors/_hosts.py`.

If a runner reports every host unreachable at once, suspect this key rather than the network.

## Access notes

- Passwordless `sudo` works non-interactively on opti, rpi and noblenumbat.
- **No inbound access to this LAN.** WireGuard and its peer-manager UI are decommissioned — no
  `wg0`, nothing on UDP 51820 — though orphaned peer configs and a `vpn.rpi.lan` DNS record
  survive. Remote access is LAN-only: SSH everywhere, RDP on opti (xrdp) and noblenumbat
  (gnome-remote-desktop).
- Both CI runners poll GitHub **outbound**, which is why deploys work with no exposed port.

## The repo

The working copy is **`E:\REPO\ptm4`** on the Windows (`ptm`) side of the workstation — local
NTFS, not a network share (see the `tux / ptm` entry above). opti's
`/srv/red/fs/ptm/repo/ptm4/homelab` is a **CI rsync deploy snapshot**
(`.github/workflows/opti-deploy.yml` `rsync -a --delete`s the runner checkout there on every
push), not a git checkout — never edit it directly; a change to opti's services goes live only
when Peter pushes. Earlier revisions of this runbook described `/home/ptm/opti/ptm/repo/ptm4`
on tux (a CIFS mount of opti's pool) as the primary working copy — that's stale, from before the
repo moved to the Windows-side NTFS disk (2026-09-08). That mount was backed by opti's pool
checkout, which Peter moved to `/srv/red/fs/ptm/old repo location/ptm4` on opti (main @
f4175b2, **98 uncommitted modified files — never `rm -rf` or reset it**; Peter reconciles it by
hand). Sessions that treated the pool copy as the working copy, or the tux CIFS mount as an
edit path, were both wrong. opti's deploy snapshot was restored and running again as of
2026-09-24 (runbook 10 §0.1 has the history).

**The `noblenumbat:~/code/ptm4` clone was deleted (2026-07-22).** Revisions of this runbook
before 2026-07-25 called it the primary copy and told you to edit there instead of the "stale
opti mount". That was wrong and following it sends you to a path that no longer exists.

`homelab/agentic/` **is** tracked in git (only `.claude/` is ignored, and that is entirely
generated by `probe.py --wire claude`). Still, before deleting any working copy run
`git status --ignored --porcelain` / `git clean -ndx` and preserve what they list — a clean
`git status` hides ignored *and* uncommitted files, which is how the 2026-07-22 loss happened.
