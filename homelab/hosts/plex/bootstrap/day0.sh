#!/usr/bin/env bash
# plex day0 bootstrap. Run ONCE as root on plex, right after the Proxmox VE install:
#   bash /root/bootstrap/day0.sh /root/authorized_keys
# Safe to run again (it only changes what differs). Prints no secret.
# After this, everything on plex arrives through plex-deploy.yml and plex-guests.yml.
set -euo pipefail

stage=start
fail() { echo "DAY0 FAILED at $stage: $*"; exit 1; }
trap 'fail "unexpected error on line $LINENO"' ERR

here=$(cd "$(dirname "$0")" && pwd)
keys=${1:-}

# -- preflight ----------------------------------------------------------------
stage=preflight
[ -n "$keys" ] || fail "usage: day0.sh <authorized_keys file>"
[ "$(id -u)" = 0 ] || fail "run as root"
[ "$(hostname)" = plex ] || fail "hostname is $(hostname), expected plex"
command -v pveversion >/dev/null || fail "this is not a Proxmox host"
pveversion | grep -q '^pve-manager/9\.' || fail "expected Proxmox VE 9.x, got: $(pveversion | head -1)"
ip -4 addr show | grep -q '192\.168\.1\.12/' || fail "192.168.1.12 is not configured on this host"
[ -s "$keys" ] || fail "authorized_keys file missing or empty: $keys"
if grep -vE '^[[:space:]]*(#|$)' "$keys" | grep -qvE '^(ssh-ed25519|ssh-rsa|ecdsa-sha2-[a-z0-9-]+) [A-Za-z0-9+/=]+ [A-Za-z0-9._-]+$'; then
  fail "authorized_keys has a line that is not '<type> <key> <label>'"
fi
[ -s "$here/role-privs.txt" ] || fail "role-privs.txt missing next to day0.sh"
echo "ok preflight"

# -- package repositories -----------------------------------------------------
stage=repos
cat > /etc/apt/sources.list.d/proxmox.sources <<'EOF'
Types: deb
URIs: http://download.proxmox.com/debian/pve
Suites: trixie
Components: pve-no-subscription
Signed-By: /usr/share/keyrings/proxmox-archive-keyring.gpg
EOF
cat > /etc/apt/sources.list.d/pve-enterprise.sources <<'EOF'
Types: deb
URIs: https://enterprise.proxmox.com/debian/pve
Suites: trixie
Components: pve-enterprise
Signed-By: /usr/share/keyrings/proxmox-archive-keyring.gpg
Enabled: no
EOF
ceph=/etc/apt/sources.list.d/ceph.sources
if [ -f "$ceph" ] && ! grep -q '^Enabled:' "$ceph"; then
  [ "$(grep -c '^Types:' "$ceph")" = 1 ] || fail "ceph.sources has more than one entry; cannot disable it safely"
  sed -i '/^Types:/a Enabled: no' "$ceph"
fi
apt-get update -qq || fail "apt-get update failed (check internet and DNS 192.168.1.10)"
DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::=--force-confold full-upgrade
DEBIAN_FRONTEND=noninteractive apt-get -y install sudo curl jq git rsync ca-certificates
echo "ok repos"

# -- admin user ---------------------------------------------------------------
stage=user
id ptm >/dev/null 2>&1 || adduser --disabled-password --gecos "" ptm
usermod -aG sudo,adm,systemd-journal ptm
install -d -m 0700 -o ptm -g ptm /home/ptm/.ssh
install -m 0600 -o ptm -g ptm "$keys" /home/ptm/.ssh/authorized_keys
printf 'ptm ALL=(ALL) NOPASSWD:ALL\n' > /etc/sudoers.d/10-ptm
chmod 0440 /etc/sudoers.d/10-ptm
visudo -cf /etc/sudoers.d/10-ptm >/dev/null || fail "sudoers file invalid"
install -d -m 0755 -o ptm -g ptm /home/ptm/actions-runner
echo "ok user"

# -- automation role and user ---------------------------------------------------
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
# ptm@pam = the Linux user ptm, with the Administrator role on everything. The password
# is the Linux password of ptm, which only Peter sets (sudo passwd ptm); none is set here.
stage=admin
if ! pveum user list --output-format json | jq -e '.[] | select(.userid == "ptm@pam")' >/dev/null; then
  pveum user add ptm@pam --comment "Peter, full administrator (managed from the homelab repo)"
fi
pveum acl modify / --users ptm@pam --roles Administrator
echo "ok admin"

# -- API token and state passphrase (written to a file, never printed) ---------
stage=token
envf=/etc/homelab/plex-tofu.env
install -d -m 0755 /etc/homelab
have_token=$(pveum user token list tofu@pve --output-format json | jq '[.[] | select(.tokenid == "ci")] | length')
if [ -s "$envf" ] && [ "$have_token" = 1 ]; then
  echo "ok token (already present, left unchanged)"
elif [ ! -e "$envf" ] && [ "$have_token" = 0 ]; then
  umask 077
  secret=$(pveum user token add tofu@pve ci --privsep 0 --output-format json | jq -r '.value')
  if [ -z "$secret" ] || [ "$secret" = null ]; then fail "token creation returned no value"; fi
  pass=$(head -c 64 /dev/urandom | base64 | tr -d '/+=\n' | cut -c1-48)
  {
    echo "# plex OpenTofu credentials. Created by day0.sh on $(date -u +%F). Master copy: Vaultwarden."
    echo "PROXMOX_VE_API_TOKEN='tofu@pve!ci=${secret}'"
    echo "TF_VAR_state_passphrase='${pass}'"
  } > "$envf"
  unset secret pass
  umask 022
  chown ptm:ptm "$envf"
  chmod 0600 "$envf"
  echo "ok token (created)"
else
  fail "env file and token disagree (file exists: $([ -e "$envf" ] && echo yes || echo no), tokens named ci: $have_token). See the runbook, section 9."
fi

# -- state directory for OpenTofu ----------------------------------------------
stage=statedir
install -d -m 0700 -o ptm -g ptm /var/lib/homelab /var/lib/homelab/tofu
echo "ok statedir"

stage=done
echo "Running kernel: $(uname -r). If the upgrade above installed a newer pve kernel, reboot plex once now."
echo "DAY0 OK"
