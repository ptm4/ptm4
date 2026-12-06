#!/usr/bin/env bash
# whatif.sh: show what a push of the current working copy would do on plex, before it is
# committed. It copies homelab/terraform to a temp folder on plex and runs
# a read-only plan there with plex's own credentials. It never applies anything.
#
#   bash homelab/terraform/whatif.sh <deployment>     one folder under deployments/
#   bash homelab/terraform/whatif.sh all              every deployable folder
#
# Run from tux (needs the `plex` ssh alias).
set -euo pipefail

target=${1:?usage: whatif.sh <deployment|all>}
here=$(cd "$(dirname "$0")" && pwd)
root="$here"
remote=plex

if [ "$target" = all ]; then
  names=$(for d in "$root"/deployments/*/; do n=$(basename "$d"); case "$n" in _*) ;; base) ;; *) echo "$n" ;; esac; done)
  names="base $names"
else
  names="$target"
fi

tmp=$(ssh "$remote" 'mktemp -d /tmp/tofu-whatif.XXXXXX')
case "$tmp" in
  /tmp/tofu-whatif.*) ;;
  *) echo "unexpected temp dir: $tmp"; exit 1 ;;
esac
cleanup() { ssh "$remote" "rm -rf '$tmp'"; }
trap cleanup EXIT

tar -C "$root" --exclude=.terraform --exclude=zz_shared.tf -cf - modules shared deployments run.sh | ssh "$remote" "tar -C '$tmp' -xf -"

rc=0
for n in $names; do
  echo "=== $n ==="
  ssh "$remote" "bash -s" <<EOF2 || rc=$?
set -euo pipefail
set -a; . /etc/homelab/plex-tofu.env; set +a
export TF_IN_AUTOMATION=1 TF_INPUT=0 TF_PLUGIN_CACHE_DIR=/var/lib/homelab/tofu/plugin-cache
bash '$tmp/run.sh' plan '$n'
EOF2
done
echo "what-if finished. Nothing was applied."
exit $rc
