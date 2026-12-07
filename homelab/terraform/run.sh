#!/usr/bin/env bash
# run.sh: validate, plan or apply ONE deployment folder of one hypervisor.
#
#   run.sh validate <name> [host]   syntax and convention checks only (no state, no API); used by CI
#   run.sh plan     <name> [host]   read-only plan against the host's API; used by whatif.sh
#   run.sh apply    <name> [host]   plan, refuse deletes unless ALLOW_DESTROY=DESTROY, then apply;
#                                   used by .github/workflows/plex-guests.yml on the host's own runner
#
# [host] defaults to plex. <name> is a folder under homelab/hosts/<host>/deployments/.
# This folder (homelab/terraform) holds only what every host shares: the module, the
# provider settings, the template and these scripts. Every deployment has its own encrypted
# state file on its host: /var/lib/homelab/tofu/state/<name>.tfstate.
#
# If the folder no longer exists but its state file does ("orphan"), plan/apply run with an
# empty configuration, which means: destroy everything that deployment created. That is how
# a VM is removed after its folder was deleted. It still needs ALLOW_DESTROY=DESTROY.
#
# Apps: if the folder has app/compose.yaml, apply also copies app/ to /opt/app inside the VM
# and runs `docker compose up -d --remove-orphans` there. That happens on every apply, also
# when the plan itself has no changes, so a push that only edits app/ is deployed too.
# plex logs in to its guests with its own key, /var/lib/homelab/tofu/guest-key (created on
# first use, never leaves plex). Its public half reaches a VM through the line
# "- __PLEX_DEPLOY_KEY__" in cloud-init.yaml, which is filled in when the snippet is installed.
#
# plan and apply expect PROXMOX_VE_API_TOKEN and TF_VAR_state_passphrase in the environment
# (source /etc/homelab/<host>-tofu.env first). Exit codes: 0 ok, 1 error, 3 refused (deletes).
set -euo pipefail

mode=${1:?usage: run.sh <validate|plan|apply> <deployment> [host]}
name=${2:?usage: run.sh <validate|plan|apply> <deployment> [host]}
host=${3:-plex}
here=$(cd "$(dirname "$0")" && pwd)
[[ "$host" =~ ^[a-z][a-z0-9-]{1,30}$ ]] || { echo "::error::'$host' is not a valid host name"; exit 1; }
root="$here/../hosts/$host"
dep="$root/deployments/$name"
# The provider reads its API address from here, and the .tf files read the host's name as
# var.host (the Proxmox node), so nothing host-specific is written in them.
export PROXMOX_VE_ENDPOINT=${PROXMOX_VE_ENDPOINT:-https://$host.lan:8006/}
export TF_VAR_host="$host"
state_dir=${PLEX_TOFU_STATE_DIR:-/var/lib/homelab/tofu}
state="$state_dir/state/$name.tfstate"
guest_key="$state_dir/guest-key"
guest_known="$state_dir/guest-known-hosts"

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
    err "no folder homelab/hosts/$host/deployments/$name and no state file for it"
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
    # No two VMs on ANY host may share an address, and all must be inside the VM block.
    if ! out=$(bash "$here/addresses.sh" check 2>&1); then
      echo "$out"
      err "address check failed (see CLASH / OUT OF BLOCK above). The next free address is printed there too."
    fi
    if [ -d "$dep/app" ]; then
      [ -f "$dep/app/compose.yaml" ] || err "app/ exists but app/compose.yaml is missing"
      grep -qE '^[[:space:]]*-[[:space:]]*__PLEX_DEPLOY_KEY__[[:space:]]*$' "$ci" || err "app/ needs this line under ssh_authorized_keys in cloud-init.yaml:  - __PLEX_DEPLOY_KEY__"
      grep -q 'docker-compose-plugin' "$ci" || err "app/ needs docker: cloud-init.yaml must install docker-ce and docker-compose-plugin (copy the install-docker part from the template)"
    fi
  fi
fi

# -- apps: copy app/ into the VM and bring the containers up -------------------------------
ensure_guest_key() {
  if [ ! -f "$guest_key" ]; then
    ssh-keygen -q -t ed25519 -N '' -C plex-guest-deploy -f "$guest_key"
    note "created the key plex uses to log in to its guests ($guest_key)"
  fi
}

sync_app() {
  [ -f "$dep/app/compose.yaml" ] || return 0
  [ -f "$guest_key" ] || err "app: plex has no guest key yet, so this VM was created without it. Add the key by hand or rebuild the VM."
  local ip="192.168.1.$mine" ok=0 i
  local -a so=(-i "$guest_key" -o BatchMode=yes -o IdentitiesOnly=yes -o ConnectTimeout=5
               -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile="$guest_known" -o LogLevel=ERROR)
  if [ "${vm_created:-0}" != 0 ]; then
    # a new VM has new host keys: forget the ones of its predecessor at this address
    ssh-keygen -q -R "$ip" -f "$guest_known" >/dev/null 2>&1 || true
  fi
  note "app: waiting for an ssh login on $ip"
  for i in $(seq 1 72); do
    if ssh "${so[@]}" "ptm@$ip" true </dev/null 2>/dev/null; then ok=1; break; fi
    sleep 5
  done
  [ "$ok" = 1 ] || err "app: no ssh login on $ip after 6 minutes"
  # On first boot cloud-init is still installing packages: wait for it, then insist on docker.
  ssh "${so[@]}" "ptm@$ip" 'timeout 900 cloud-init status --wait >/dev/null 2>&1; echo "cloud-init: $(cloud-init status 2>/dev/null | head -1)"; sudo docker compose version >/dev/null 2>&1' </dev/null \
    || err "app: docker compose does not work in the VM (see /var/log/cloud-init-output.log there)"
  tar -C "$dep/app" -cf - . | ssh "${so[@]}" "ptm@$ip" '
    set -e
    sudo rm -rf /opt/app.new /opt/app.old
    sudo mkdir -p /opt/app.new
    sudo tar -C /opt/app.new --no-same-owner -xf -
    if [ -d /opt/app ]; then sudo mv /opt/app /opt/app.old; fi
    sudo mv /opt/app.new /opt/app
    sudo rm -rf /opt/app.old
    cd /opt/app
    sudo docker compose up -d --remove-orphans
    sudo docker compose ps
  ' || err "app: copying app/ or starting the containers failed"
  note "app: /opt/app in the VM matches app/ and the containers are up"
}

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
  if [ "$orphan" = 0 ] && [ "$name" != base ] && [ -f "$dep/app/compose.yaml" ]; then
    if [ "$mode" = apply ]; then sync_app; else note "an apply would also copy app/ into the VM and run docker compose up -d"; fi
  fi
  exit 0
fi

deletes=$(tofu show -json "$plan" | jq '[.resource_changes[]? | select(.change.actions | index("delete"))] | length')
vm_created=$(tofu show -json "$plan" | jq '[.resource_changes[]? | select(.type == "proxmox_virtual_environment_vm") | select(.change.actions | index("create"))] | length')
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

# A VM marked protected cannot be deleted, and a plan that REPLACES a VM cannot switch its
# protection off first (the flag would only change on the new VM). So when this run is
# allowed to delete (DESTROY was given) and the repo no longer asks for protection on a VM
# the plan replaces, the flag is lifted here, just before the apply. A VM the repo still
# protects is left alone, and Proxmox then refuses to delete it.
unprotect=""
if [ "$deletes" != 0 ]; then
  unprotect=$(tofu show -json "$plan" | jq -r '.resource_changes[]? | select(.type == "proxmox_virtual_environment_vm") | select(.change.actions | index("delete")) | select(.change.before.protection == true) | select(.change.after != null and .change.after.protection == false) | .change.before.vm_id')
fi

if [ "$mode" = plan ]; then
  for id in $unprotect; do note "an apply would first lift the protection of VM $id (protect is off in the repo) so it can be replaced"; done
  if [ "$orphan" = 0 ] && [ -f "$dep/app/compose.yaml" ]; then note "an apply would also copy app/ into the VM and run docker compose up -d"; fi
  note "dry run only, nothing applied"
  exit 0
fi

for id in $unprotect; do
  [[ "$id" =~ ^[0-9]+$ ]] || err "unexpected VM id '$id' in the plan"
  note "VM $id is protected on the host but protect is off in the repo: lifting protection so it can be replaced"
  sudo qm set "$id" --protection 0 >/dev/null
done

if [ "$orphan" = 0 ] && [ "$name" != base ]; then
  # Install the cloud-init snippet, with plex's guest key filled in where the file asks for it.
  ensure_guest_key
  rendered=$(mktemp /tmp/tofu-ci.XXXXXX)
  sed "s|__PLEX_DEPLOY_KEY__|$(cat "$guest_key.pub")|" "$dep/cloud-init.yaml" > "$rendered"
  sudo install -m 0644 -o root -g root "$rendered" "/var/lib/vz/snippets/$name.yaml"
  rm -f "$rendered"
fi
tofu apply -input=false "${lock_args[@]}" "$plan"
if [ "$orphan" = 1 ]; then
  rm -f "$state" "$state.backup"
  sudo rm -f "/var/lib/vz/snippets/$name.yaml"
  note "deployment removed: state file and cloud-init snippet deleted"
fi
note "applied"
if [ "$orphan" = 0 ] && [ "$name" != base ]; then sync_app; fi
