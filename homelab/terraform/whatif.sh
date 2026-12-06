#!/usr/bin/env bash
# whatif.sh: show what a push of the current working copy would do on a hypervisor, before
# it is committed. It copies the shared files (homelab/terraform) and that host's
# deployment folders (homelab/hosts/<host>/deployments) to a temp folder on the host and
# runs a read-only plan there with the host's own credentials. It never applies anything.
#
#   bash homelab/terraform/whatif.sh <deployment> [host]    one folder under deployments/
#   bash homelab/terraform/whatif.sh all [host]             every deployable folder
#
# [host] defaults to plex. Run from tux (needs an ssh alias with the host's name).
set -euo pipefail

target=${1:?usage: whatif.sh <deployment|all> [host]}
host=${2:-plex}
here=$(cd "$(dirname "$0")" && pwd)
homelab=$(cd "$here/.." && pwd)
deps="$homelab/hosts/$host/deployments"
[ -d "$deps" ] || { echo "no folder homelab/hosts/$host/deployments"; exit 1; }
remote=$host

# Addresses are checked here, against every host's folders: only this host's folders are
# copied to the host below.
bash "$here/addresses.sh" check

if [ "$target" = all ]; then
  names=$(for d in "$deps"/*/; do n=$(basename "$d"); case "$n" in _*) ;; base) ;; *) echo "$n" ;; esac; done)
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

tar -C "$homelab" --exclude=.terraform --exclude=zz_shared.tf -cf - \
  terraform/modules terraform/shared terraform/run.sh terraform/addresses.sh terraform/reserved-addresses.txt \
  "hosts/$host/deployments" | ssh "$remote" "tar -C '$tmp' -xf -"

rc=0
for n in $names; do
  echo "=== $n ==="
  ssh "$remote" "bash -s" <<EOF2 || rc=$?
set -euo pipefail
set -a; . /etc/homelab/$host-tofu.env; set +a
export TF_IN_AUTOMATION=1 TF_INPUT=0 TF_PLUGIN_CACHE_DIR=/var/lib/homelab/tofu/plugin-cache
bash '$tmp/terraform/run.sh' plan '$n' '$host'
EOF2
done
echo "what-if finished. Nothing was applied."
exit $rc
