#!/usr/bin/env bash
# run.sh: validate, plan or apply ONE deployment folder of plex.
#
#   run.sh validate <name>   syntax and convention checks only (no state, no API); used by CI
#   run.sh plan     <name>   read-only plan against plex's API; used by whatif.sh
#   run.sh apply    <name>   plan, refuse deletes unless ALLOW_DESTROY=DESTROY, then apply;
#                            used by .github/workflows/plex-guests.yml on plex's own runner
#
# <name> is a folder under homelab/terraform/deployments/. Every deployment has its own
# encrypted state file: /var/lib/homelab/tofu/state/<name>.tfstate.
#
# If the folder no longer exists but its state file does ("orphan"), plan/apply run with an
# empty configuration, which means: destroy everything that deployment created. That is how
# a VM is removed after its folder was deleted. It still needs ALLOW_DESTROY=DESTROY.
#
# plan and apply expect PROXMOX_VE_API_TOKEN and TF_VAR_state_passphrase in the environment
# (source /etc/homelab/plex-tofu.env first). Exit codes: 0 ok, 1 error, 3 refused (deletes).
set -euo pipefail

mode=${1:?usage: run.sh <validate|plan|apply> <deployment>}
name=${2:?usage: run.sh <validate|plan|apply> <deployment>}
here=$(cd "$(dirname "$0")" && pwd)
root="$here"
dep="$root/deployments/$name"
state_dir=${PLEX_TOFU_STATE_DIR:-/var/lib/homelab/tofu}
state="$state_dir/state/$name.tfstate"

err() { echo "::error::deployment $name: $*"; exit 1; }
note() { echo "[$name] $*"; }

case "$mode" in validate|plan|apply) ;; *) err "unknown mode '$mode'" ;; esac
[[ "$name" =~ ^[a-z][a-z0-9-]{1,30}$ ]] || err "name must be lower-case letters, digits and dashes (2 to 31 characters, starting with a letter)"

orphan=0
if [ ! -d "$dep" ]; then
  if [ "$mode" != validate ] && [ -f "$state" ]; then
    orphan=1
    dep=$(mktemp -d /tmp/tofu-orphan.XXXXXX)
    note "folder is gone but state exists: planning the removal of everything this deployment created"
  else
    err "no folder deployments/$name and no state file for it"
  fi
fi

# -- convention checks (the folder is the contract) ---------------------------------------
if [ "$orphan" = 0 ]; then
  [ -f "$dep/main.tf" ] || err "main.tf is missing"
  if grep -rqE 'FILL_IN|CHANGE-ME' "$dep" --include='*.tf' --include='*.yaml'; then err "a file still contains FILL_IN or CHANGE-ME"; fi
  if grep -rlq $'\r' "$dep" --include='*.tf' --include='*.yaml'; then err "a file has CR line endings"; fi
  if [ "$name" != base ]; then
    grep -Eq "^[[:space:]]*name[[:space:]]*=[[:space:]]*\"$name\"[[:space:]]*\$" "$dep/main.tf" || err "main.tf must contain: name = \"$name\" (the VM name equals the folder name)"
    ci="$dep/cloud-init.yaml"
    [ -f "$ci" ] || err "cloud-init.yaml is missing"
    head -1 "$ci" | grep -qx '#cloud-config' || err "cloud-init.yaml must start with #cloud-config"
    grep -qx "hostname: $name" "$ci" || err "cloud-init.yaml must contain: hostname: $name"
    mine=$(sed -nE 's/^[[:space:]]*ip_last[[:space:]]*=[[:space:]]*([0-9]+).*/\1/p' "$dep/main.tf" | head -1)
    [ -n "$mine" ] || err "main.tf must set ip_last"
    for other in "$root"/deployments/*/main.tf; do
      d=$(basename "$(dirname "$other")")
      case "$d" in _*|"$name") continue ;; esac
      theirs=$(sed -nE 's/^[[:space:]]*ip_last[[:space:]]*=[[:space:]]*([0-9]+).*/\1/p' "$other" | head -1)
      if [ -n "$theirs" ] && [ "$theirs" = "$mine" ]; then err "ip_last $mine is already used by deployments/$d"; fi
    done
  fi
fi

# -- assemble: every deployment gets the same provider, backend and encryption settings ----
cp "$here/shared/versions.tf" "$dep/zz_shared.tf"
cp "$here/shared/.terraform.lock.hcl" "$dep/.terraform.lock.hcl"
cd "$dep"

if [ "$mode" = validate ]; then
  tofu init -backend=false -input=false -lockfile=readonly >/dev/null
  tofu validate
  exit 0
fi

# -- state: one file per deployment --------------------------------------------------------
use_state="$state"
legacy="$state_dir/terraform.tfstate"
if [ "$name" = base ] && [ ! -f "$state" ] && [ -f "$legacy" ]; then
  # One-time move from the single-state layout of 2026-12-06 (it held only the cloud image).
  if [ "$mode" = apply ]; then
    mkdir -p "$state_dir/state"
    mv "$legacy" "$state"
    rm -f "$legacy.backup" "$state_dir/.terraform.tfstate.lock.info"
    note "moved the old single state file to $state"
  else
    use_state="$legacy"
  fi
fi
[ "$mode" = apply ] && mkdir -p "$state_dir/state"

tofu init -input=false -lockfile=readonly -reconfigure -backend-config="path=$use_state" >/dev/null
tofu validate >/dev/null

if [ "$mode" = apply ]; then
  plan="$state_dir/plan-$name.bin"
  lock_args=(-lock-timeout=120s)
else
  plan=$(mktemp /tmp/tofu-plan.XXXXXX)
  lock_args=(-lock=false)
fi
cleanup() { rm -f "$plan"; if [ "$orphan" = 1 ]; then rm -rf "$dep"; fi; }
trap cleanup EXIT

rc=0
tofu plan -input=false "${lock_args[@]}" -out="$plan" -detailed-exitcode || rc=$?
if [ "$rc" = 1 ]; then err "tofu plan failed"; fi

if [ "$rc" = 0 ]; then
  note "no changes"
  if [ "$orphan" = 1 ] && [ "$mode" = apply ]; then
    rm -f "$state" "$state.backup"
    sudo rm -f "/var/lib/vz/snippets/$name.yaml"
    note "nothing left in this deployment: state file and cloud-init snippet removed"
  fi
  exit 0
fi

deletes=$(tofu show -json "$plan" | jq '[.resource_changes[]? | select(.change.actions | index("delete"))] | length')
note "the plan has changes; resources it deletes or replaces: $deletes"
if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  {
    echo "### plex deployment \`$name\`: plan"
    echo '```'
    tofu show -no-color "$plan" | tail -n 60
    echo '```'
  } >> "$GITHUB_STEP_SUMMARY"
fi

if [ "$deletes" != 0 ] && [ "${ALLOW_DESTROY:-}" != DESTROY ]; then
  echo "::error::deployment $name: this plan deletes or replaces $deletes resource(s). Nothing was applied. To apply it on purpose: Actions, Deploy plex guests, Run workflow, deployment=$name, type DESTROY."
  exit 3
fi

if [ "$mode" = plan ]; then
  note "dry run only, nothing applied"
  exit 0
fi

if [ "$orphan" = 0 ] && [ "$name" != base ]; then
  sudo install -m 0644 -o root -g root "$dep/cloud-init.yaml" "/var/lib/vz/snippets/$name.yaml"
fi
tofu apply -input=false "${lock_args[@]}" "$plan"
if [ "$orphan" = 1 ]; then
  rm -f "$state" "$state.backup"
  sudo rm -f "/var/lib/vz/snippets/$name.yaml"
  note "deployment removed: state file and cloud-init snippet deleted"
fi
note "applied"
