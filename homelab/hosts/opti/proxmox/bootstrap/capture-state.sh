#!/usr/bin/env bash
# Saves what exists ONLY on opti's old boot disk (the Seagate, Debian 12) onto the pool, so
# the new Proxmox install can put it back. Run on the OLD opti, before the conversion:
#   sudo bash homelab/hosts/opti/proxmox/bootstrap/capture-state.sh
#
# Writes one archive: /srv/red/opti-conversion/opti-state.tar.gz (root only, mode 600).
# /srv/red is the pool's top dataset and is not inside the Samba share (/srv/red/fs).
# It reads files, changes nothing else, and prints file names only, never contents.
# Safe to run again: a new run replaces the archive (the previous one is kept as .prev).
set -euo pipefail

err() { echo "CAPTURE FAILED: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || err "run with sudo"
[ "$(hostname)" = opti ] || err "hostname is $(hostname), expected opti"
if command -v pveversion >/dev/null; then err "this is already Proxmox; run this on the old Debian install"; fi
mountpoint -q /srv/red || err "/srv/red is not mounted (pool red not imported?)"

dest=/srv/red/opti-conversion
out=$dest/opti-state.tar.gz
install -d -m 0700 -o root -g root "$dest"

# Paths to save. A missing one is reported and skipped, not fatal.
paths=(
  /etc/hl-agents.env
  /etc/hl-arch-agent.env
  /etc/homelab
  /etc/samba/smb.conf
  /var/lib/samba/private/passdb.tdb
  /var/lib/samba/private/secrets.tdb
  /etc/ssh/ssh_host_ed25519_key
  /etc/ssh/ssh_host_ed25519_key.pub
  /etc/ssh/ssh_host_rsa_key
  /etc/ssh/ssh_host_rsa_key.pub
  /etc/ssh/ssh_host_ecdsa_key
  /etc/ssh/ssh_host_ecdsa_key.pub
  /home/ptm/.ssh
  /home/ptm/.gitconfig
  /home/ptm/.docker/config.json
  /home/ptm/.claude
  /var/spool/cron/crontabs
  /etc/cron.d
  /etc/fstab
  /etc/hosts
  /etc/network/interfaces
  /etc/NetworkManager/system-connections
  /etc/systemd/system
  /etc/sudoers.d
)
have=()
for p in "${paths[@]}"; do
  if [ -e "$p" ]; then have+=("$p"); else echo "skipped (not present): $p"; fi
done

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
work=$tmp/facts
mkdir "$work"
# Facts that are not files: what was installed, which units ran, how the disks and pool looked.
dpkg --get-selections > "$work/dpkg-selections.txt"
systemctl list-unit-files --state=enabled --no-pager > "$work/enabled-units.txt"
systemctl list-timers --all --no-pager > "$work/timers.txt"
ip -br addr > "$work/ip-addr.txt"
lsblk -o NAME,SIZE,TYPE,FSTYPE,MOUNTPOINT,MODEL,SERIAL > "$work/lsblk.txt"
zpool status red > "$work/zpool-status.txt"
zpool get all red > "$work/zpool-props.txt"
zfs get -r -s local,received all red > "$work/zfs-local-props.txt"
docker ps -a --format '{{.Names}}\t{{.Image}}\t{{.Status}}' > "$work/docker-ps.txt" 2>/dev/null || true
pdbedit -L 2>/dev/null | cut -d: -f1 > "$work/samba-users.txt" || true
id ptm > "$work/id-ptm.txt"

[ -e "$out" ] && mv -f "$out" "$out.prev"
umask 077
tar -czf "$out" --ignore-failed-read -C / "${have[@]#/}" -C "$tmp" facts
chmod 600 "$out"
echo
echo "saved $(tar -tzf "$out" | wc -l) entries, $(du -h "$out" | cut -f1): $out"
echo "CAPTURE OK"
