#!/usr/bin/env bash
# opti day0 bootstrap. Run ONCE as root on opti, right after the Proxmox VE install, with
# the WD Red (pool red) plugged back in and the Seagate still unplugged:
#   bash /root/bootstrap/day0.sh /root/authorized_keys
# Safe to run again (it only changes what differs). Prints no secret.
#
# What it does, in order: package repositories, the ptm user (same uid and group as before,
# so file ownership on the pool still matches), imports pool red WITHOUT upgrading it, puts
# back the files saved by capture-state.sh (secrets, Samba users, SSH host keys), brings the
# Samba share [red] back at 192.168.1.11, then the Proxmox automation role and token.
# It never formats, partitions or wipes anything, and never runs `zpool upgrade`.
set -euo pipefail

stage=start
fail() { echo "DAY0 FAILED at $stage: $*"; exit 1; }
trap 'fail "unexpected error on line $LINENO"' ERR

here=$(cd "$(dirname "$0")" && pwd)
keys=${1:-}
state=/srv/red/opti-conversion/opti-state.tar.gz

# -- preflight ----------------------------------------------------------------
stage=preflight
[ -n "$keys" ] || fail "usage: day0.sh <authorized_keys file>"
[ "$(id -u)" = 0 ] || fail "run as root"
[ "$(hostname)" = opti ] || fail "hostname is $(hostname), expected opti"
command -v pveversion >/dev/null || fail "this is not a Proxmox host"
pveversion | grep -q '^pve-manager/9\.' || fail "expected Proxmox VE 9.x, got: $(pveversion | head -1)"
ip -4 addr show | grep -q '192\.168\.1\.11/' || fail "192.168.1.11 is not configured on this host"
[ -s "$keys" ] || fail "authorized_keys file missing or empty: $keys"
if grep -vE '^[[:space:]]*(#|$)' "$keys" | grep -qvE '^(ssh-ed25519|ssh-rsa|ecdsa-sha2-[a-z0-9-]+) [A-Za-z0-9+/=]+ [A-Za-z0-9._-]+$'; then
  fail "authorized_keys has a line that is not '<type> <key> <label>'"
fi
[ -s "$here/role-privs.txt" ] || fail "role-privs.txt missing next to day0.sh"
[ -s "$here/smb.conf" ] || fail "smb.conf missing next to day0.sh"
[ -s "$here/samba-red.conf" ] || fail "samba-red.conf missing next to day0.sh (copy homelab/hosts/opti/samba/samba-red.conf)"
# The data disk must be present, by serial, before anything else happens.
[ -e /dev/disk/by-id/ata-WDC_WD40EFZZ-68CPAN0_WD-WX32D163WV1V ] || fail "the WD Red (pool red) is not connected"
# The old Debian disk must NOT be connected: it is the way back and nothing here should see it.
if [ -e /dev/disk/by-id/ata-ST500DM002-1BD142_Z6E9H7VE ]; then fail "the Seagate is connected; unplug it, it is the way back"; fi
echo "ok preflight"

# -- package repositories -----------------------------------------------------
stage=repos
cat > /etc/apt/sources.list.d/proxmox.sources <<'SRC'
Types: deb
URIs: http://download.proxmox.com/debian/pve
Suites: trixie
Components: pve-no-subscription
Signed-By: /usr/share/keyrings/proxmox-archive-keyring.gpg
SRC
cat > /etc/apt/sources.list.d/pve-enterprise.sources <<'SRC'
Types: deb
URIs: https://enterprise.proxmox.com/debian/pve
Suites: trixie
Components: pve-enterprise
Signed-By: /usr/share/keyrings/proxmox-archive-keyring.gpg
Enabled: no
SRC
ceph=/etc/apt/sources.list.d/ceph.sources
if [ -f "$ceph" ] && ! grep -q '^Enabled:' "$ceph"; then
  [ "$(grep -c '^Types:' "$ceph")" = 1 ] || fail "ceph.sources has more than one entry; cannot disable it safely"
  sed -i '/^Types:/a Enabled: no' "$ceph"
fi
apt-get update -qq || fail "apt-get update failed (check internet and DNS 192.168.1.10)"
DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::=--force-confold full-upgrade
DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::=--force-confold install \
  sudo curl jq git rsync ca-certificates samba samba-vfs-modules wsdd smartmontools zfs-auto-snapshot
echo "ok repos"

# -- admin user: uid 1000, primary group users (gid 100), as on the old install --
stage=user
getent group users | grep -q '^users:x:100:' || fail "group users is not gid 100 on this system"
if id ptm >/dev/null 2>&1; then
  [ "$(id -u ptm)" = 1000 ] || fail "ptm exists with uid $(id -u ptm), expected 1000"
  [ "$(id -g ptm)" = 100 ] || usermod -g users ptm
else
  adduser --disabled-password --gecos "" --uid 1000 --ingroup users ptm
fi
usermod -aG sudo,adm,systemd-journal ptm
install -d -m 0700 -o ptm -g users /home/ptm/.ssh
install -m 0600 -o ptm -g users "$keys" /home/ptm/.ssh/authorized_keys
printf 'ptm ALL=(ALL) NOPASSWD:ALL\n' > /etc/sudoers.d/10-ptm
chmod 0440 /etc/sudoers.d/10-ptm
visudo -cf /etc/sudoers.d/10-ptm >/dev/null || fail "sudoers file invalid"
install -d -m 0755 -o ptm -g users /home/ptm/actions-runner
echo "ok user"

# -- pool red: import only, never upgrade --------------------------------------
stage=pool
if zpool list -H -o name red >/dev/null 2>&1; then
  echo "ok pool (red already imported)"
else
  # No -f here on purpose. If the old system did not export the pool cleanly, zpool says so
  # and this stops; the fix is then one deliberate command: zpool import -f red
  zpool import -d /dev/disk/by-id red || fail "zpool import red refused. Read its message above. If it says the pool was last used by another system, run: zpool import -f red   and then run day0.sh again."
  echo "ok pool (imported)"
fi
[ "$(zpool list -H -o health red)" = ONLINE ] || fail "pool red is $(zpool list -H -o health red), expected ONLINE"
mountpoint -q /srv/red/fs || fail "/srv/red/fs is not mounted after the import"
[ -d /srv/red/fs/ptm ] || fail "/srv/red/fs/ptm is missing"
echo "pool red: $(zpool list -H -o size,alloc,free,cap red | tr '\t' ' ')"
# zfs-auto-snapshot snapshots every pool unless told otherwise. It is wanted on red (the
# share's "Previous Versions"), not on the boot pool with its VM disks.
if zpool list -H -o name rpool >/dev/null 2>&1; then zfs set com.sun:auto-snapshot=false rpool; fi

# -- files saved from the old install ------------------------------------------
stage=restore
if [ -s "$state" ]; then
  r=$(mktemp -d)
  trap 'rm -rf "$r"; fail "unexpected error on line $LINENO"' ERR
  tar -xzf "$state" -C "$r"
  put() { # put <path inside archive> <destination> <owner:group> <mode>; a missing source is skipped
    if [ -e "$r/$1" ]; then install -D -m "$4" -o "${3%%:*}" -g "${3##*:}" "$r/$1" "$2"; echo "restored $2"; else echo "not in archive: /$1"; fi
  }
  put etc/hl-agents.env      /etc/hl-agents.env      root:root 0600
  put etc/hl-arch-agent.env  /etc/hl-arch-agent.env  root:root 0600
  put etc/homelab/hl-fleet.env /etc/homelab/hl-fleet.env root:root 0644
  put home/ptm/.gitconfig    /home/ptm/.gitconfig    ptm:users 0644
  # SSH host keys: keeps opti's identity, so no client sees a "host key changed" warning.
  for k in ed25519 rsa ecdsa; do
    put "etc/ssh/ssh_host_${k}_key"     "/etc/ssh/ssh_host_${k}_key"     root:root 0600
    put "etc/ssh/ssh_host_${k}_key.pub" "/etc/ssh/ssh_host_${k}_key.pub" root:root 0644
  done
  # ptm's own keys (the collectors' fan-out key lives here). authorized_keys comes from the argument above.
  if [ -d "$r/home/ptm/.ssh" ]; then
    for f in "$r"/home/ptm/.ssh/*; do
      [ -f "$f" ] || continue
      b=$(basename "$f")
      [ "$b" = authorized_keys ] && continue
      case "$b" in *.pub|config|known_hosts) m=0644 ;; *) m=0600 ;; esac
      install -m "$m" -o ptm -g users "$f" "/home/ptm/.ssh/$b"
    done
    echo "restored /home/ptm/.ssh (private keys 0600)"
  fi
  # Samba's user database, so the ptm share login keeps its password.
  systemctl stop smbd nmbd 2>/dev/null || true
  put var/lib/samba/private/passdb.tdb  /var/lib/samba/private/passdb.tdb  root:root 0600
  put var/lib/samba/private/secrets.tdb /var/lib/samba/private/secrets.tdb root:root 0600
  rm -rf "$r"
  trap 'fail "unexpected error on line $LINENO"' ERR
  systemctl reload ssh 2>/dev/null || systemctl reload sshd 2>/dev/null || true
  echo "ok restore"
else
  echo "NOTE: $state not found. Secrets, SSH host keys and the Samba password were not put back."
  echo "      Set the share password by hand afterwards: smbpasswd -a ptm"
fi

# -- Samba share [red] ----------------------------------------------------------
stage=samba
install -d -m 0755 /etc/homelab
install -m 0644 -o root -g root "$here/samba-red.conf" /etc/homelab/samba-red.conf
install -m 0644 -o root -g root "$here/smb.conf" /etc/samba/smb.conf
testparm -s >/dev/null 2>&1 || fail "testparm rejects the Samba config"
testparm -s 2>/dev/null | grep -q '^\[red\]' || fail "share [red] is not in the effective Samba config"
systemctl disable --now nmbd 2>/dev/null || true   # NetBIOS is off in smb.conf
systemctl enable --now smbd wsdd-server 2>/dev/null || systemctl enable --now smbd
systemctl restart smbd
if pdbedit -L 2>/dev/null | grep -q '^ptm:'; then
  echo "ok samba (share [red] up, login ptm present)"
else
  echo "ok samba (share [red] up) BUT login ptm has no Samba password yet. Run: smbpasswd -a ptm"
fi

# -- disk health ----------------------------------------------------------------
stage=smart
for d in /dev/disk/by-id/ata-WDC_WD40EFZZ-68CPAN0_WD-WX32D163WV1V /dev/disk/by-id/ata-Hitachi_HTS547564A9E384_110926J2380053CXKRHC; do
  [ -e "$d" ] && smartctl -H "$d" | grep -E 'overall-health|result' || true
done
echo "ok smart (alerts and schedule arrive with the host deploy workflow)"

# -- automation role and user for OpenTofu --------------------------------------
stage=role
privs=$(grep -vE '^[[:space:]]*(#|$)' "$here/role-privs.txt" | tr '\n' ' ' | sed 's/ *$//')
[ -n "$privs" ] || fail "role-privs.txt lists no privilege"
if pveum role list --output-format json | jq -e '.[] | select(.roleid == "HomelabTofu")' >/dev/null; then
  pveum role modify HomelabTofu --privs "$privs"
else
  pveum role add HomelabTofu --privs "$privs"
fi
if ! pveum user list --output-format json | jq -e '.[] | select(.userid == "tofu@pve")' >/dev/null; then
  pveum user add tofu@pve --comment "OpenTofu automation, managed from the homelab repo"
fi
pveum acl modify / --users tofu@pve --roles HomelabTofu
echo "ok role"

# -- Peter's own admin login for the Proxmox UI and API -------------------------
# ptm@pam = the Linux user ptm. Its password is the Linux password of ptm, which only
# Peter sets (sudo passwd ptm); none is set here.
stage=admin
if ! pveum user list --output-format json | jq -e '.[] | select(.userid == "ptm@pam")' >/dev/null; then
  pveum user add ptm@pam --comment "Peter, full administrator (managed from the homelab repo)"
fi
pveum acl modify / --users ptm@pam --roles Administrator
echo "ok admin"

# -- API token and state passphrase (written to a file, never printed) ---------
stage=token
envf=/etc/homelab/opti-tofu.env
have_token=$(pveum user token list tofu@pve --output-format json | jq '[.[] | select(.tokenid == "ci")] | length')
if [ -s "$envf" ] && [ "$have_token" = 1 ]; then
  echo "ok token (already present, left unchanged)"
elif [ ! -e "$envf" ] && [ "$have_token" = 0 ]; then
  umask 077
  secret=$(pveum user token add tofu@pve ci --privsep 0 --output-format json | jq -r '.value')
  if [ -z "$secret" ] || [ "$secret" = null ]; then fail "token creation returned no value"; fi
  pass=$(head -c 64 /dev/urandom | base64 | tr -d '/+=\n' | cut -c1-48)
  {
    echo "# opti OpenTofu credentials. Created by day0.sh on $(date -u +%F). Master copy: Vaultwarden."
    echo "PROXMOX_VE_API_TOKEN='tofu@pve!ci=${secret}'"
    echo "TF_VAR_state_passphrase='${pass}'"
  } > "$envf"
  unset secret pass
  umask 022
  chown ptm:users "$envf"
  chmod 0600 "$envf"
  echo "ok token (created)"
else
  fail "env file and token disagree (file exists: $([ -e "$envf" ] && echo yes || echo no), tokens named ci: $have_token)"
fi

# -- state directory for OpenTofu ----------------------------------------------
stage=statedir
install -d -m 0700 -o ptm -g users /var/lib/homelab /var/lib/homelab/tofu
echo "ok statedir"

stage=done
echo "Pool features were left as they are. Do NOT run 'zpool upgrade' while the Seagate is the way back."
echo "Running kernel: $(uname -r). If the upgrade above installed a newer pve kernel, reboot opti once now."
echo "DAY0 OK"
