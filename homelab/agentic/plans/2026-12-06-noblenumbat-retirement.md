# Retire noblenumbat: rebuild it as a VM on plex

Drafted 2026-12-06. **Status: PLAN. Nothing executed.** Peter decided on 2026-12-06 to retire
the laptop ("its served well - we will convert it to a VM in plex"). Delete this file when the
laptop is off for good and runbook 05 has been rewritten.

This plan depends on the plex runbook (`2026-12-05-plex-proxmox-onboarding.md`). The same
golden rules apply (R1 to R15 there): repo edits only in the real checkout, Peter commits and
pushes, nothing is changed by hand on plex, secrets are never printed.

## 1. Facts (read 2026-12-06, read-only)

noblenumbat today:
- Dell Latitude 7400, i7-8665U, ONE 16 GB DDR4-2666 SODIMM (second slot empty), 512 GB NVMe.
- Under sustained load it throttles to 400 MHz (182,034 throttle events in 29 days, fan sensor
  reads 0 rpm). Its stack uses about 2.3 GB RAM at idle.
- Root disk 99 % full: **375 GB is `/srv/media/downloads`** (local download folder that is never
  cleared). The rest that matters is small: `/opt/yams/config` 3.2 GB (all app settings and
  databases), `/srv/media/comics` 5.5 GB, `comics-raw` 4.1 GB, `audiobooks` 2.9 GB.
- Movies and shows are NOT on it. They live on opti and are mounted over CIFS:
  `/mnt/opti-library` (Movies), `/mnt/opti-shows`, `/mnt/opti-media` (Media-Import),
  `/mnt/opti-downloads`.
- 20 containers from `/opt/yams` (repo: `homelab/hosts/noblenumbat/`). On 2026-12-06 Jellyfin,
  Sonarr, Radarr and Bazarr had been `Exited (128)` for two weeks and torrents were paused for
  low disk.
- Also on it: Uptime Kuma and ntfy (the alert path), three timers (media-import,
  vpn-stack-heal, bb-kavita-sync), hl-arch-agent, a GitHub runner (label `noblenumbat`),
  Cockpit (Pertal Console), a Dozzle agent, the release-monitor container.
- Secrets in `/opt/yams/.env` (VPN, WireGuard key, proxy, API keys) and the CIFS credentials
  file. They are copied host to host in a pipe, never printed.

plex today: OptiPlex 7050 Micro, i7-7700T, 8 GB RAM (one of two slots), 227 GB free, Intel HD
630 graphics, VT-d on. See the plex runbook log.

## 2. Decisions

| # | Decision | Why |
|---|---|---|
| 1 | **Rebuild, do not clone.** A fresh Debian 13 VM created by OpenTofu, Docker installed by cloud-init, the same compose files from the repo, and only the config folder copied over. | Cloning would carry 437 GB, a desktop Ubuntu and the full disk into a 256 GB host. The stack is already code. |
| 2 | **The VM keeps the name `noblenumbat` and the address `192.168.1.6`.** | Then nothing else changes: DNS names (`jellyfin.lan`, `comics.lan`), Kuma monitors, Pertal, opti's Dozzle agent list, the collectors, the deploy workflow's runner label. The module's address check (13 to 23) gets `.6` as an allowed exception. |
| 3 | **Lift and shift first, split later.** One VM with the whole stack on cutover day. Splitting into separate VMs (Jellyfin, automation, downloaders) is a second step once it is stable. | Peter prefers one VM per service. Doing the move and the split at once doubles what can go wrong. |
| 4 | **Uptime Kuma and ntfy move BEFORE the media stack, into their own small VM** (`watch`, `192.168.1.13`). | They are the alert path. They must be up and proven on plex before the laptop goes dark. |
| 5 | **Downloads go to opti, not to plex's disk** (confirmed by Peter 2026-12-06: `ptm/Downloads` on the share, which is `/srv/red/fs/ptm/Downloads` on opti and `/mnt/opti-downloads` on the laptop; empty today, 816 GB available). How: one nested bind `/mnt/opti-downloads:/data/downloads` for qBittorrent, SABnzbd and every app that reads `/data/downloads`, the same pattern the compose already uses for movies and shows. No setting inside any app changes, and Gluetun and qBittorrent do not move for this: only the folder they write into changes. It can be done on the laptop BEFORE the migration, through `noblenumbat-deploy.yml`, and carries over to the VM unchanged. The nested bind HIDES the 375 GB already in the local folder, so active torrents must be cleared or moved first (Peter's call); copying all of it would take pool `red` from 73 % to about 83 %, above the 80 % warning. | This is the root cause of the full disk. plex has 227 GB in total. |
| 6 | **Hardware transcoding: pass plex's Intel HD 630 to the VM.** Done after the stack runs on CPU transcoding, as its own step. | Passthrough touches host boot settings. Keep it out of cutover day. |
| 7 | **RAM: the laptop's 16 GB stick moves into plex on cutover day** (plex then has 8 + 16 = 24 GB). One more 16 GB stick later replaces the 8 GB one for 32 GB. | The stick is free the moment the laptop is retired. |
| 8 | Backups (plex runbook WP10) must run and one restore must be tested before cutover. | The VM will hold the only copy of every app's settings. |

## 3. Order of work

Each line is its own work package with its own yes from Peter.

1. **Finish plex first:** WP4 and WP8 (monitoring), WP9 (VMs as code proven with the test VM),
   WP10 (backups). Without these there is no way to create or protect the VMs.
2. **`watch` VM:** Kuma and ntfy on plex. Copy Kuma's data volume and ntfy's config from the
   laptop, start them on `.13`, repoint `KUMA_URL` and the ntfy server address
   (`homelab/tools/notify.py`, opti compose, Pertal links, DNS if a name is used), prove one
   test page reaches Peter's phone, then stop the copies on the laptop.
   Open question for Peter: after this, nothing outside plex watches plex. See section 5.
3. **Clean up downloads on the laptop** with Peter: what in the 375 GB is still seeding or not
   yet imported. Everything else is deleted by Peter's decision, not by a script.
4. **Prepare the VM in code:** a folder `homelab/terraform/deployments/noblenumbat/` (4 vCPU, 8 GB, 60 GB disk, `.6`, protected),
   cloud-init with Docker, the CIFS mounts as code, the three timers and their scripts,
   hl-arch-agent, the runner with label `noblenumbat`. The VM is created with a temporary
   address and tested there with the stack stopped.
5. **Cutover (about one hour of downtime):**
   stop the stack on the laptop, copy `/opt/yams/config`, comics, audiobooks and the secret
   files to the VM, shut the laptop down, move the RAM stick into plex (plex is off for this),
   boot plex, give the VM `.6` (Peter changes the router reservation to the VM's MAC), start
   the stack, run the deploy workflow.
6. **Verify:** Jellyfin plays a file, an automation app sees its library, the VPN check passes
   and the download client reports the VPN address, Kuma is all green, `hl_host noblenumbat`
   shows fresh reports, Pertal shows the host.
7. **Afterwards:** graphics passthrough, then the split into separate VMs, then rewrite
   runbook 05 and the host table in the rules. The laptop is wiped or kept as a spare by
   Peter's choice.

## 4. Rollback

Until step 7 the laptop is untouched apart from being switched off. Rollback is: stop the VM,
put the RAM stick back, boot the laptop, point the router reservation for `.6` back at the
laptop's MAC (`14:f6:d8:ea:e3:22` per the repo, verify first).

## 5. Open questions for Peter

1. **Who watches plex?** With Kuma and ntfy on plex, a dead plex cannot report itself.
   Options: a tiny second Kuma on rpi (breaks the "two containers only" rule there), or a
   dead-man check from opti that pages through a channel that does not live on plex. Needs a
   decision before step 2.
2. **The 375 GB of downloads:** keep seeding anything, or clear it all?
3. **Kavita's comics (9.6 GB) and audiobooks (2.9 GB):** onto opti with the other media, or
   onto the VM's disk?
4. **The laptop afterwards:** spare with a screen and battery, or gone?
