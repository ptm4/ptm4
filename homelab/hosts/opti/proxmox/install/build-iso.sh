#!/usr/bin/env bash
# Builds the unattended Proxmox VE installer image for opti. Run on tux, not on opti:
#   bash homelab/hosts/opti/proxmox/install/build-iso.sh <proxmox-ve.iso> <ssh-public-key-file> [work-dir]
# Example:
#   bash homelab/hosts/opti/proxmox/install/build-iso.sh ~/Downloads/proxmox-plex/proxmox-ve_9.3-1.iso ~/.ssh/homelab.pub
#
# It writes nothing into the repo. The filled-in answer file and the image land in the work
# folder (default ~/Downloads/proxmox-opti). Copy the *-opti-auto.iso onto the Ventoy stick.
# Needs podman. Uses Proxmox's own tool from Proxmox's signed repository, inside a
# throwaway Debian 13 container, the same way plex's image was built.
set -euo pipefail

iso=${1:-}
keyfile=${2:-}
work=${3:-$HOME/Downloads/proxmox-opti}
here=$(cd "$(dirname "$0")" && pwd)
err() { echo "BUILD FAILED: $*" >&2; exit 1; }

[ -n "$iso" ] && [ -n "$keyfile" ] || err "usage: build-iso.sh <proxmox-ve.iso> <ssh-public-key-file> [work-dir]"
[ -s "$iso" ] || err "no such ISO: $iso"
[ -s "$keyfile" ] || err "no such key file: $keyfile"
command -v podman >/dev/null || err "podman is not installed"
key=$(grep -vE '^[[:space:]]*(#|$)' "$keyfile" | head -1)
echo "$key" | grep -qE '^(ssh-ed25519|ssh-rsa|ecdsa-sha2-[a-z0-9-]+) [A-Za-z0-9+/=]+( .*)?$' || err "$keyfile does not start with a public key line"

mkdir -p "$work"
chmod 700 "$work"
base=$(basename "$iso" .iso)
out="$base-opti-auto.iso"
cp -f "$iso" "$work/$base.iso"

# A random root password that is hashed and then forgotten.
hash=$(head -c 48 /dev/urandom | base64 | tr -d '\n' | openssl passwd -6 -stdin)
[ -n "$hash" ] || err "could not make a password hash (is openssl installed?)"
# Fill the two placeholders. '|' cannot occur in a SHA-512 crypt hash or a public key line.
sed -e "s|@ROOT_HASH@|$hash|" -e "s|@SSH_KEY@|$key|" "$here/answer.toml" > "$work/answer.toml"
chmod 600 "$work/answer.toml"
unset hash
if grep -q '@[A-Z_]*@' "$work/answer.toml"; then err "a placeholder was left unfilled in $work/answer.toml"; fi

cat > "$work/inner.sh" <<INNER
#!/bin/bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends ca-certificates wget xorriso >/dev/null
wget -q https://enterprise.proxmox.com/debian/proxmox-archive-keyring-trixie.gpg -O /usr/share/keyrings/proxmox-archive-keyring.gpg
echo "136673be77aba35dcce385b28737689ad64fd785a797e57897589aed08db6e45  /usr/share/keyrings/proxmox-archive-keyring.gpg" | sha256sum -c -
cat > /etc/apt/sources.list.d/proxmox.sources <<'SRC'
Types: deb
URIs: http://download.proxmox.com/debian/pve
Suites: trixie
Components: pve-no-subscription
Signed-By: /usr/share/keyrings/proxmox-archive-keyring.gpg
SRC
apt-get update -qq
apt-get install -y -qq --no-install-recommends proxmox-auto-install-assistant >/dev/null
cd /work
echo "--- validate"
proxmox-auto-install-assistant validate-answer answer.toml
echo "--- prepare"
rm -f "$out"
proxmox-auto-install-assistant prepare-iso "$base.iso" --fetch-from iso --answer-file answer.toml --output "$out"
echo "--- inspect (key shortened)"
proxmox-auto-install-assistant inspect-iso "$out" | sed -E 's/(ssh-[a-z0-9]+ [A-Za-z0-9+\/]{12})[A-Za-z0-9+\/=]+/\1.../; s/(root-password-hashed = ).*/\1"<hidden>"/'
INNER

podman run --rm -v "$work":/work:Z docker.io/library/debian:13 bash /work/inner.sh
[ -s "$work/$out" ] || err "the image was not produced"
echo
echo "BUILD OK: $work/$out"
echo "Disk it will erase: the Hitachi, serial 110926J2380053CXKRHC, and no other."
