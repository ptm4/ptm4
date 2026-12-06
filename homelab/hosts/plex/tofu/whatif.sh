#!/usr/bin/env bash
# whatif.sh: show what a push of the current working copy would do on plex, before it is
# committed. It copies this folder to a temp directory on plex, runs `tofu validate` and a
# read-only `tofu plan` there with plex's own credentials, and removes the temp directory.
# It never applies anything. It also brings back .terraform.lock.hcl, which IS committed.
#
# Run from tux (needs the `plex` ssh alias):   bash homelab/hosts/plex/tofu/whatif.sh
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
remote=plex

tmp=$(ssh "$remote" 'mktemp -d /tmp/tofu-whatif.XXXXXX')
case "$tmp" in
  /tmp/tofu-whatif.*) ;;
  *) echo "unexpected temp dir: $tmp"; exit 1 ;;
esac
cleanup() { ssh "$remote" "rm -rf '$tmp'"; }
trap cleanup EXIT

tar -C "$here" --exclude=.terraform -cf - . | ssh "$remote" "tar -C '$tmp' -xf -"

ssh "$remote" "bash -s" <<EOF
set -euo pipefail
cd '$tmp'
set -a; . /etc/homelab/plex-tofu.env; set +a
export TF_IN_AUTOMATION=1 TF_INPUT=0
tofu init -input=false >/dev/null
tofu validate
tofu plan -input=false -lock=false
EOF

scp -q "$remote:$tmp/.terraform.lock.hcl" "$here/.terraform.lock.hcl"
echo "what-if finished. Nothing was applied. .terraform.lock.hcl is up to date (commit it)."
