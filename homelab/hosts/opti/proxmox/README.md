# opti as a Proxmox host

Files for turning `opti` (Dell OptiPlex 7010, `192.168.1.11`) from Debian 12 + OpenMediaVault
into bare-metal Proxmox VE 9. Status: **drafted 2026-12-06, nothing run yet.** Until the
conversion evening the rest of `homelab/hosts/opti/` keeps deploying to the Debian install
exactly as before; nothing in this folder is read by any workflow.

Decided by Peter on 2026-12-06:

- Nothing is bought. Proxmox goes on the **Hitachi** already in opti (serial
  `110926J2380053CXKRHC`). The installer erases that disk and nothing on it is kept.
- The **WD Red** with pool `red` is never formatted or copied. It is exported by the old
  system and imported by the new one. No `zpool upgrade`.
- The **Seagate** with today's Debian is unplugged and kept as the way back for about two
  weeks, then joins the Hitachi as a boot mirror. That is why the install uses only 450 GB.
- opti stays `192.168.1.11` and is the Proxmox host itself. It holds the pool and serves the
  share `\\opti\red`. Every service becomes its own small VM with an address from
  `192.168.1.200` to `.253`.

## What is here

| File | Runs where | What it does |
|---|---|---|
| `bootstrap/capture-state.sh` | old opti, before the evening | saves what exists only on the Seagate (secret env files, Samba user database, SSH host keys, ptm's SSH keys, unit files, crontabs) into one root-only archive on the pool: `/srv/red/opti-conversion/opti-state.tar.gz` |
| `install/answer.toml` | inside the installer image | unattended install: Hitachi only (matched by serial), ZFS, 450 GB, `opti.lan`, `192.168.1.11` |
| `install/build-iso.sh` | tux | builds the installer image from a Proxmox VE ISO and a public key; writes nothing into the repo |
| `bootstrap/day0.sh` | new opti, once, as root | repositories, user `ptm` (uid 1000, group `users`, as before), `zpool import red`, puts the saved files back, brings the share `[red]` up, Proxmox role and token for OpenTofu |
| `bootstrap/smb.conf` | installed by `day0.sh` | Samba global settings; the share is `../samba/samba-red.conf` |
| `bootstrap/role-privs.txt` | read by `day0.sh` | privileges of the automation role, same list as plex |

## Order on the day

Every step that changes a machine waits for Peter's yes. `~/.ssh/homelab.pub` below is the
public key already used for plex.

Before the evening, no downtime:

1. On old opti: `sudo bash homelab/hosts/opti/proxmox/bootstrap/capture-state.sh`
2. On tux: `bash homelab/hosts/opti/proxmox/install/build-iso.sh ~/Downloads/proxmox-plex/proxmox-ve_9.3-1.iso ~/.ssh/homelab.pub`
   then copy `~/Downloads/proxmox-opti/proxmox-ve_9.3-1-opti-auto.iso` onto the Ventoy stick.

The evening:

3. On old opti: stop the containers and services, then `sudo zpool export red`, then shut down.
4. Unplug the Seagate and label it. Unplug the WD Red. Only the Hitachi stays connected.
5. Boot the Ventoy stick, pick the `-opti-auto` image. It installs by itself and stops at a
   reboot prompt. Remove the stick.
6. Power off, plug the WD Red back in (not the Seagate), power on.
7. From tux, copy the bootstrap files and run day0:
   ```bash
   scp -r homelab/hosts/opti/proxmox/bootstrap root@192.168.1.11:/root/bootstrap
   scp homelab/hosts/opti/samba/samba-red.conf root@192.168.1.11:/root/bootstrap/samba-red.conf
   scp ~/.ssh/homelab.pub root@192.168.1.11:/root/authorized_keys
   ssh root@192.168.1.11 bash /root/bootstrap/day0.sh /root/authorized_keys
   ```
   The last line must print `DAY0 OK`. The old host key is restored by day0, so the first
   `scp` may warn about a changed key once; that is expected on a fresh install.
8. Check the share from tux, remount noblenumbat's four `/mnt/opti-*` mounts, start a scrub.

Way back, any time before the Seagate becomes the mirror: power off, unplug the Hitachi,
plug the Seagate and the WD Red back in, boot. If the pool was last imported by Proxmox it
needs `sudo zpool import -f red` once.

## Not written yet

- The host deploy workflow for the new opti (what `opti-deploy.yml` becomes once the app tier
  has left the host: Samba config, disk health alerts, ZFS properties, secret file modes).
- One folder per service VM under `../deployments/`. The fifteen names are approved; the
  folders wait on the shared VM module accepting a host other than plex.
- The GitHub runner on the new host (label `opti`, needs a fresh registration token).
- The step that wipes the Seagate and attaches it as the boot mirror.
