# plex runbook: file templates (T1 to T34)

Companion to `2026-12-05-plex-proxmox-onboarding.md`. Each template is referenced from a work
package by its number. Copy a template EXACTLY, including indentation, unless the work package
tells you to fill something in. Things you must fill in are written `FILL_IN_...`. A file must
never be committed while it still contains the text `FILL_IN`.

All files are plain ASCII with LF line endings. YAML uses spaces, never tabs.

---

## T1. PowerShell hardware line (WP1; Peter runs it on plex, read-only)

```powershell
Get-CimInstance Win32_ComputerSystem | fl Manufacturer,Model,SystemFamily,TotalPhysicalMemory; Get-CimInstance Win32_SystemEnclosure | fl ChassisTypes,SerialNumber; Get-CimInstance Win32_Processor | fl Name,NumberOfCores,NumberOfLogicalProcessors; Get-CimInstance Win32_PhysicalMemory | ft DeviceLocator,Capacity,Speed,PartNumber; (Get-CimInstance Win32_PhysicalMemoryArray).MemoryDevices; Get-PhysicalDisk | ft FriendlyName,MediaType,BusType,Size,HealthStatus; (Get-CimInstance Win32_BIOS).SMBIOSBIOSVersion
```

How to read it: `Model` contains the form factor on Dell business machines only sometimes;
`ChassisTypes` 3 = desktop/SFF, 35 = Mini PC (Micro), 6 or 7 = tower. If unclear, ask Peter
"Is it the small 1-litre box (Micro), the slim desktop (SFF) or the tower?". `MemoryDevices` is
the number of RAM slots. `Capacity` and `Size` are bytes (divide by 1073741824 for GiB).
`SerialNumber` is the Dell service tag.

---

## T2. Pi-hole local DNS records block (WP3 step 4)

Insert into `homelab/hosts/rpi/docker-compose.yml` directly after the line
`      FTLCONF_dns_upstreams: "192.168.1.1;1.1.1.1"`:

```yaml
      # Local DNS records, as code since 2026-12 (they used to live only in the pihole_data
      # volume). One "IP name" per line. Because this is set from the environment, the
      # Pi-hole UI shows these records read-only: edit them HERE and push. rpi-deploy.yml
      # resolves every line after the deploy and fails if one does not answer.
      # WARNING: if this variable is ever removed, Pi-hole resets the list to EMPTY, not to
      # the old values. Never delete the block; change lines inside it.
      FTLCONF_dns_hosts: |-
        192.168.1.11 bitwarden.lan
        192.168.1.11 bitwarden
        192.168.1.11 bitwarden.rpi.lan
        192.168.1.11 bitwarden.rpi
        192.168.1.11 webapp.lan
        192.168.1.11 webapp
        192.168.1.11 webapp.rpi.lan
        192.168.1.11 webapp.rpi
        192.168.1.10 vpn.rpi.lan
        192.168.1.3 ptm.lan
        192.168.1.4 twah.lan
        192.168.1.5 ptmshc.lan
        192.168.1.6 noblenumbat.lan
        192.168.1.6 noblenumbat
        192.168.1.10 rpi.lan
        192.168.1.10 rpi
        192.168.1.11 opti.lan
        192.168.1.11 opti
        192.168.1.3 tux.lan
        192.168.1.6 jellyfin.lan
        192.168.1.6 jellyfin
        192.168.1.6 comics.lan
        192.168.1.6 comics
        192.168.1.54 android
        192.168.1.54 android.lan
        192.168.1.12 plex.lan
        192.168.1.12 plex
```

The first 25 lines are the live records read on 2026-12-05. The last two are new.

### T2b. Emergency restore of the 25 old records (WP3 rollback only, needs Peter's yes)

Only works when `FTLCONF_dns_hosts` is NOT set in the running container (that is, after the
revert has been deployed):

```bash
ssh rpi "docker exec pihole pihole-FTL --config dns.hosts '[ \"192.168.1.11 bitwarden.lan\", \"192.168.1.11 bitwarden\", \"192.168.1.11 bitwarden.rpi.lan\", \"192.168.1.11 bitwarden.rpi\", \"192.168.1.11 webapp.lan\", \"192.168.1.11 webapp\", \"192.168.1.11 webapp.rpi.lan\", \"192.168.1.11 webapp.rpi\", \"192.168.1.10 vpn.rpi.lan\", \"192.168.1.3 ptm.lan\", \"192.168.1.4 twah.lan\", \"192.168.1.5 ptmshc.lan\", \"192.168.1.6 noblenumbat.lan\", \"192.168.1.6 noblenumbat\", \"192.168.1.10 rpi.lan\", \"192.168.1.10 rpi\", \"192.168.1.11 opti.lan\", \"192.168.1.11 opti\", \"192.168.1.3 tux.lan\", \"192.168.1.6 jellyfin.lan\", \"192.168.1.6 jellyfin\", \"192.168.1.6 comics.lan\", \"192.168.1.6 comics\", \"192.168.1.54 android\", \"192.168.1.54 android.lan\" ]'"
```

Then check with `ssh rpi 'docker exec pihole pihole-FTL --config dns.hosts'`. The saved file
`~/pihole-backups/pihole.toml.pre-dns-as-code` on rpi is the reference if anything is unclear.

---

## T3. Deploy check for the records (WP3 step 6)

Append at the end of `.github/workflows/rpi-deploy.yml`:

```yaml

      - name: Verify every local DNS record resolves
        # The records live in FTLCONF_dns_hosts in the compose file (as code since 2026-12).
        # A malformed block would leave Pi-hole "healthy" while webapp.lan, bitwarden.rpi.lan
        # and the rest stop resolving, so ask Pi-hole for each one.
        run: |
          set -euo pipefail
          compose="$GITHUB_WORKSPACE/homelab/hosts/rpi/docker-compose.yml"
          records=$(awk '/FTLCONF_dns_hosts:/{f=1;next} f&&/^ +[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+ +[^ ]+$/{print $1,$2;next} f{exit}' "$compose")
          count=$(printf '%s\n' "$records" | grep -c . || true)
          if [ "$count" -lt 20 ]; then echo "::error::only $count local DNS records found in the compose file (expected 25 or more)"; exit 1; fi
          fail=0
          while read -r ip name; do
            got=$(dig +short +time=3 +tries=2 "$name" @127.0.0.1 | head -1)
            if [ "$got" != "$ip" ]; then echo "::error::$name resolves to '${got:-nothing}', expected $ip"; fail=1; fi
          done <<< "$records"
          if [ "$fail" = 0 ]; then echo "all $count local DNS records resolve"; fi
          exit "$fail"
```

---

## T4. `homelab/hosts/opti/hl-fleet.env` (WP4 step 3)

```
# Fleet lists for the collectors and ingest on opti. NOT secrets, so they live in the repo.
# Installed to /etc/homelab/hl-fleet.env by .github/workflows/opti-deploy.yml.
# Loaded by hl-collector@.service, hl-collector-now@.service and homelab-db-ingest.service
# AFTER /etc/hl-agents.env. systemd lets the later EnvironmentFile win, so an HL_HOSTS line
# still present in /etc/hl-agents.env is ignored.
#
# To add a host: append it to both lines, commit, push. Format of HL_HOSTS is
# name=target[,name=target...]; target is host, user@host or user@host:port
# (see homelab/tools/collectors/_hosts.py). No quotes, no spaces.
HL_HOSTS=opti=127.0.0.1,rpi=192.168.1.10,noblenumbat=192.168.1.6,android=u0_a204@android.lan:8022
# Hosts whose journals journald-hunter reads (android has no journal).
HL_JOURNAL_HOSTS=opti,rpi,noblenumbat
```

## T5. The two lines for the three unit files (WP4 steps 4 and 5)

Add directly after the line `EnvironmentFile=-/etc/hl-agents.env`:

```
# Fleet lists (HL_HOSTS, HL_JOURNAL_HOSTS) from the repo. Must stay AFTER hl-agents.env: the later file wins.
EnvironmentFile=-/etc/homelab/hl-fleet.env
```

## T6. Step for `.github/workflows/opti-deploy.yml` (WP4 step 6)

Insert directly BEFORE the step `- name: Install systemd units`, with the same indentation as
the other steps:

```yaml
      # HL_HOSTS and HL_JOURNAL_HOSTS are not secrets, so they come from the repo instead of
      # the hand-managed /etc/hl-agents.env. The collector and ingest units load this file
      # after hl-agents.env, and systemd lets the later EnvironmentFile win. Installed before
      # the units so the file exists when they are next started.
      - name: Install fleet host lists (hl-fleet.env)
        run: |
          set -euo pipefail
          src="$GITHUB_WORKSPACE/homelab/hosts/opti/hl-fleet.env"
          if grep -q $'\r' "$src"; then echo "::error::hl-fleet.env has CR line endings"; exit 1; fi
          grep -q '^HL_HOSTS=opti=127\.0\.0\.1,' "$src" || { echo "::error::HL_HOSTS must start with opti=127.0.0.1"; exit 1; }
          grep -q '^HL_JOURNAL_HOSTS=opti' "$src" || { echo "::error::HL_JOURNAL_HOSTS must start with opti"; exit 1; }
          if grep -vE '^(#|$)' "$src" | grep -q '[" ]'; then echo "::error::no quotes or spaces allowed in hl-fleet.env values"; exit 1; fi
          sudo install -D -m 0644 -o root -g root "$src" /etc/homelab/hl-fleet.env
          grep -vE '^(#|$)' /etc/homelab/hl-fleet.env
```

---

## T7. `homelab/hosts/plex/README.md` (WP6)

```markdown
# plex

Dell OptiPlex 5070, bare-metal Proxmox VE 9. `192.168.1.12`, `plex.lan`. Not `opti`.

Rules for this host:

- After the one-time bootstrap, nothing is typed on plex. No hand-run `qm`, `pct`, `pvesh`,
  `pvesm`, `pveum`, and no config changes in the Proxmox web UI.
- Host files: `host/`, installed by `.github/workflows/plex-deploy.yml`.
- Guests: `tofu/`, applied by `.github/workflows/plex-guests.yml` (OpenTofu, bpg/proxmox).
  A plan that deletes something is refused unless the workflow is run by hand with `DESTROY`.
- Secrets are not here. They are `/etc/homelab/plex-tofu.env` and `/etc/hl-arch-agent.env` on
  the host (modes in `host/secret-perms.conf`), master copies in Vaultwarden.
- Updates: supervised `apt full-upgrade` only. Never `apt upgrade`. No automatic reboot.

Rebuild from zero: runbook `homelab/agentic/runbooks/14-plex-proxmox.md`.

| Folder | What |
|---|---|
| `bootstrap/` | `day0.sh`, run once as root after the install; `role-privs.txt`, the privileges of the automation role |
| `host/` | files for the host OS |
| `tofu/` | guests as code |
```

## T8. `homelab/hosts/plex/bootstrap/day0.sh` (WP6)

```bash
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
```

## T9. `homelab/hosts/plex/bootstrap/role-privs.txt` (WP6)

One privilege per line. These are Proxmox VE 9 names. Add a line ONLY when an API error names a
missing privilege (runbook section 9). Never add `Permissions.Modify`, `Realm.*`, `User.Modify`,
`Group.Allocate` or `Sys.PowerMgmt`.

```
# Privileges of the role HomelabTofu (user tofu@pve, token tofu@pve!ci).
# Read by bootstrap/day0.sh. Changing this file changes nothing on plex until Peter re-runs
# the role step (runbook section 9, "403 from the API").
Datastore.Allocate
Datastore.AllocateSpace
Datastore.AllocateTemplate
Datastore.Audit
Pool.Allocate
Pool.Audit
SDN.Audit
SDN.Use
Sys.AccessNetwork
Sys.Audit
Sys.Modify
VM.Allocate
VM.Audit
VM.Backup
VM.Clone
VM.Config.CDROM
VM.Config.CPU
VM.Config.Cloudinit
VM.Config.Disk
VM.Config.HWType
VM.Config.Memory
VM.Config.Network
VM.Config.Options
VM.Console
VM.GuestAgent.Audit
VM.GuestAgent.Unrestricted
VM.PowerMgmt
VM.Snapshot
VM.Snapshot.Rollback
```

## T10. `homelab/hosts/plex/host/authorized_keys` (WP6)

PUBLIC keys only. Exactly three fields per line: type, key, a neutral label (letters, digits,
dot, dash, underscore). No e-mail addresses. At least two lines.

```
ssh-ed25519 FILL_IN_KEY_FROM_TUX_HOMELAB_PUB tux-workstation
ssh-ed25519 FILL_IN_KEY_FROM_OPTI_HL_AGENTS_PUB opti-hl-agents
```

Optional third line when Peter provides it: `ssh-ed25519 <key> ptm-workstation`.

## T11. SSH alias (WP6 step 8)

Append to `~/.ssh/config` on tux:

```
Host plex
    HostName 192.168.1.12
    User ptm
    IdentityFile ~/.ssh/homelab
```

For Peter to paste into `C:\Users\<him>\.ssh\config` on Windows (only after the third key is
in `authorized_keys` and deployed):

```
Host plex
    HostName 192.168.1.12
    User ptm
    IdentityFile ~/.ssh/plex
```

---

## T12. `.github/workflows/plex-deploy.yml` (WP7)

```yaml
name: Deploy plex host

# Host baseline for plex (Dell OptiPlex 5070, bare-metal Proxmox VE 9, 192.168.1.12).
# Written like opti-deploy.yml: every step compares the repo file with the installed one,
# acts only on a difference, and says "unchanged" otherwise, so a second run is a no-op.
#
# Deliberately NOT done here:
#   - secrets (/etc/homelab/plex-tofu.env, /etc/hl-arch-agent.env): never in the repo; only
#     their owner and mode are enforced below.
#   - guests: .github/workflows/plex-guests.yml (OpenTofu).
#   - package upgrades and reboots: supervised by hand with `apt full-upgrade` (never
#     `apt upgrade` on Proxmox). plex is not part of the homelab-autoupdate machinery.
#   - hl-arch-agent: .github/workflows/arch-agent-deploy.yml.

on:
  push:
    branches: [main]
    paths:
      - "homelab/hosts/plex/host/**"
      - "homelab/tools/automation/enforce-secret-perms.sh"
      - ".github/workflows/plex-deploy.yml"
  workflow_dispatch:

concurrency:
  group: plex-deploy
  cancel-in-progress: false

jobs:
  deploy:
    runs-on: [self-hosted, plex]
    timeout-minutes: 20
    env:
      SRC: homelab/hosts/plex/host

    steps:
      - name: Checkout
        uses: actions/checkout@v4

      - name: Runner is on plex, and plex is Proxmox VE 9
        run: |
          set -euo pipefail
          [ "$(hostname)" = plex ] || { echo "::error::runner is on $(hostname), not plex"; exit 1; }
          pveversion | grep -q '^pve-manager/9\.' || { echo "::error::not Proxmox VE 9: $(pveversion | head -1)"; exit 1; }
          echo "on plex, $(pveversion | head -1)"

      - name: Preflight (LF line endings)
        run: |
          set -euo pipefail
          if grep -rIl $'\r' "$SRC"; then echo "::error::the files listed above have CR line endings"; exit 1; fi
          echo "preflight OK"

      - name: Apt sources (no-subscription on, enterprise off)
        run: |
          set -euo pipefail
          changed=0
          for f in proxmox.sources pve-enterprise.sources; do
            if sudo cmp -s "$SRC/apt/$f" "/etc/apt/sources.list.d/$f"; then
              echo "unchanged $f"
            else
              sudo install -m 0644 -o root -g root "$SRC/apt/$f" "/etc/apt/sources.list.d/$f"
              changed=1; echo "installed $f"
            fi
          done
          if [ -f /etc/apt/sources.list.d/ceph.sources ] && ! grep -q '^Enabled: no' /etc/apt/sources.list.d/ceph.sources; then
            echo "::error::ceph.sources is enabled; it points at the enterprise repo and needs a subscription"; exit 1
          fi
          if [ "$changed" = 1 ]; then sudo apt-get -o DPkg::Lock::Timeout=120 update -qq; fi
          if apt-cache policy | grep -q 'enterprise\.proxmox\.com'; then echo "::error::an enterprise repo is still active"; exit 1; fi

      - name: Authorized keys for ptm
        run: |
          set -euo pipefail
          src="$SRC/authorized_keys"
          n=$(grep -cvE '^[[:space:]]*(#|$)' "$src" || true)
          if [ "$n" -lt 2 ]; then echo "::error::authorized_keys has fewer than 2 keys; refusing, that could lock everyone out"; exit 1; fi
          if grep -vE '^[[:space:]]*(#|$)' "$src" | grep -qvE '^(ssh-ed25519|ssh-rsa|ecdsa-sha2-[a-z0-9-]+) [A-Za-z0-9+/=]+ [A-Za-z0-9._-]+$'; then
            echo "::error::authorized_keys has a line that is not '<type> <key> <label>'"; exit 1
          fi
          if sudo cmp -s "$src" /home/ptm/.ssh/authorized_keys; then
            echo "unchanged authorized_keys"
          else
            sudo install -m 0600 -o ptm -g ptm "$src" /home/ptm/.ssh/authorized_keys
            echo "installed authorized_keys ($n keys)"
          fi

      - name: sudoers for ptm
        run: |
          set -euo pipefail
          src="$SRC/sudoers.d/10-ptm"; dst=/etc/sudoers.d/10-ptm
          if sudo cmp -s "$src" "$dst"; then echo "unchanged sudoers"; exit 0; fi
          # validate a root-owned 0440 copy first: a broken sudoers file would take sudo away
          # from this very runner
          sudo install -m 0440 -o root -g root "$src" /run/10-ptm.check
          sudo visudo -cf /run/10-ptm.check >/dev/null
          sudo rm -f /run/10-ptm.check
          sudo install -m 0440 -o root -g root "$src" "$dst"
          sudo -n true
          echo "installed sudoers"

      - name: sshd drop-in (key-only login)
        run: |
          set -euo pipefail
          src="$SRC/sshd_config.d/10-homelab.conf"; dst=/etc/ssh/sshd_config.d/10-homelab.conf
          prev=/var/lib/homelab/10-homelab.conf.prev
          if sudo cmp -s "$src" "$dst"; then echo "unchanged sshd drop-in"; exit 0; fi
          sudo test -s /home/ptm/.ssh/authorized_keys || { echo "::error::ptm has no authorized_keys; not disabling password login"; exit 1; }
          sudo rm -f "$prev"
          if sudo test -e "$dst"; then sudo cp -p "$dst" "$prev"; fi
          sudo install -m 0644 -o root -g root "$src" "$dst"
          if ! sudo sshd -t; then
            echo "::error::sshd rejects the new config; putting the previous state back"
            if sudo test -e "$prev"; then sudo cp -p "$prev" "$dst"; else sudo rm -f "$dst"; fi
            exit 1
          fi
          sudo systemctl reload ssh
          systemctl is-active ssh
          echo "installed sshd drop-in"

      - name: Trust Proxmox's own CA (so tofu and curl verify https://plex.lan:8006)
        run: |
          set -euo pipefail
          dst=/usr/local/share/ca-certificates/pve-root-ca.crt
          if sudo cmp -s /etc/pve/pve-root-ca.pem "$dst"; then
            echo "unchanged CA"
          else
            sudo install -m 0644 -o root -g root /etc/pve/pve-root-ca.pem "$dst"
            sudo update-ca-certificates
            echo "installed CA"
          fi

      - name: Storage 'local' offers snippets and import
        run: |
          set -euo pipefail
          have=$(sudo pvesh get /storage/local --output-format json | jq -r '.content')
          have_sorted=$(printf '%s\n' ${have//,/ } | sort -u | paste -sd, -)
          want=$(printf '%s\n' ${have//,/ } snippets import | sort -u | paste -sd, -)
          if [ "$want" = "$have_sorted" ]; then
            echo "unchanged storage content: $have_sorted"
          else
            sudo pvesm set local --content "$want"
            echo "installed storage content: $want"
          fi
          sudo install -d -m 0755 -o root -g root /var/lib/vz/snippets

      - name: OpenTofu (pinned version, pinned checksum)
        run: |
          set -euo pipefail
          . "$SRC/tofu-version.env"
          if command -v tofu >/dev/null && tofu version | head -1 | grep -qx "OpenTofu v${TOFU_VERSION}"; then
            echo "unchanged OpenTofu ${TOFU_VERSION}"; exit 0
          fi
          tmp=$(mktemp -d)
          deb="tofu_${TOFU_VERSION}_amd64.deb"
          curl -fsSL -o "$tmp/$deb" "https://github.com/opentofu/opentofu/releases/download/v${TOFU_VERSION}/$deb"
          echo "${TOFU_DEB_SHA256}  $tmp/$deb" | sha256sum -c -
          sudo dpkg -i "$tmp/$deb"
          rm -rf "$tmp"
          tofu version | head -1 | grep -qx "OpenTofu v${TOFU_VERSION}"
          echo "installed OpenTofu ${TOFU_VERSION}"

      - name: State directory for OpenTofu
        run: sudo install -d -m 0700 -o ptm -g ptm /var/lib/homelab /var/lib/homelab/tofu

      - name: Enforce secret file permissions
        run: sudo bash "$GITHUB_WORKSPACE/homelab/tools/automation/enforce-secret-perms.sh" "$GITHUB_WORKSPACE/$SRC/secret-perms.conf"

      - name: Verify
        run: |
          set -euo pipefail
          pveversion | head -1
          health=$(sudo zpool status -x)
          echo "$health"
          echo "$health" | grep -q 'all pools are healthy' || { echo "::error::a ZFS pool on plex is not healthy"; exit 1; }
          systemctl is-active pveproxy pvedaemon pve-cluster ssh
          curl -fsS -m 10 -o /dev/null --resolve plex.lan:8006:192.168.1.12 https://plex.lan:8006/
          echo "Proxmox UI answers with a trusted certificate"
```

## T13. Apt source files (WP7)

`homelab/hosts/plex/host/apt/proxmox.sources`:

```
Types: deb
URIs: http://download.proxmox.com/debian/pve
Suites: trixie
Components: pve-no-subscription
Signed-By: /usr/share/keyrings/proxmox-archive-keyring.gpg
```

`homelab/hosts/plex/host/apt/pve-enterprise.sources`:

```
Types: deb
URIs: https://enterprise.proxmox.com/debian/pve
Suites: trixie
Components: pve-enterprise
Signed-By: /usr/share/keyrings/proxmox-archive-keyring.gpg
Enabled: no
```

These are byte-for-byte what `day0.sh` wrote, so the first deploy reports them `unchanged`.

## T14. `homelab/hosts/plex/host/sshd_config.d/10-homelab.conf` (WP7)

```
# Managed by .github/workflows/plex-deploy.yml. Source: homelab/hosts/plex/host/sshd_config.d/
# Key-only SSH. root may still log in with a key (Proxmox itself uses that); the web UI and
# the console keep working with the root password.
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
```

## T15. `homelab/hosts/plex/host/sudoers.d/10-ptm` (WP7)

Exactly one line, ending with a newline:

```
ptm ALL=(ALL) NOPASSWD:ALL
```

## T16. `homelab/hosts/plex/host/secret-perms.conf` (WP7; WP8 and WP9 each add one line)

```
# Secret files on plex: <owner:group> <mode> <path or glob>.
# Applied by plex-deploy.yml via homelab/tools/automation/enforce-secret-perms.sh
# (non-recursive; never reads contents). Same format as hosts/opti/secret-perms.conf.

# API token of tofu@pve!ci and the OpenTofu state passphrase. Created by bootstrap/day0.sh.
# ptm, not root: plex-guests.yml and tofu/whatif.sh source it as the runner user.
ptm:ptm 600 /etc/homelab/plex-tofu.env
```

## T17. `homelab/hosts/plex/host/tofu-version.env` (WP7)

Get the checksum once, on tux:
`curl -fsSL https://github.com/opentofu/opentofu/releases/download/v1.13.11/tofu_1.13.11_SHA256SUMS | grep ' tofu_1.13.11_amd64.deb$'`
and put the 64 hex characters in the second line.

```
TOFU_VERSION=1.13.11
TOFU_DEB_SHA256=FILL_IN_64_HEX_CHARACTERS
```

---

## T18. Entries for `homelab/tools/architecture/build-arch-data.py` (WP8 part A)

Host entry (fill the three FILL_IN values from runbook section 6.1; keep the key order):

```python
    {
        "id": "plex",
        "label": "plex",
        "fqdn": "plex.lan",
        "ip": "192.168.1.12",
        "mac": "14:b3:1f:12:9b:63",
        "zone": "servers",
        "role": "Hypervisor (Proxmox VE)",
        "model": "Dell OptiPlex 5070",
        "os": "Proxmox VE 9.3 (Debian 13)",
        "arch": "x86_64",
        "facts": [
            {"label": "CPU", "value": "FILL_IN_CPU"},
            {"label": "RAM", "value": "FILL_IN_RAM"},
            {"label": "Root disk", "value": "FILL_IN_DISK (ZFS rpool)"},
            {"label": "Guests", "value": "192.168.1.13 to .23, defined in homelab/hosts/plex/tofu"},
        ],
        "notes": "Bare-metal Proxmox VE, the first host built entirely from the repo. Host "
                 "files come from plex-deploy.yml and guests from plex-guests.yml (OpenTofu); "
                 "nothing is changed by hand or in the Proxmox UI. No automatic updates or "
                 "reboots: it is a hypervisor.",
    },
```

Nodes. First look at how an existing infra node on opti is written (for example the line
starting `N("omv", "OpenMediaVault", "opti", "infra", "platform",`) and copy its shape:

```python
    N("pve-ui", "Proxmox VE", "plex", "infra", "platform",
      sublabel="Hypervisor UI :8006", ports=["192.168.1.12:8006"],
      url="https://plex.lan:8006/", kind="service",
      notes="Web UI and API of the hypervisor. Guests are created by OpenTofu through this "
            "API with the token tofu@pve!ci, never by hand."),
    N("plex-runner", "CI runner (plex)", "plex", "infra", "control",
      sublabel="GitHub Actions, label plex", kind="service",
      notes="Self-hosted runner. Runs plex-deploy.yml and plex-guests.yml on plex itself."),
```

If `--check` rejects `kind="service"` or `url=`, look at what `kind` values the neighbouring
nodes use and use one of those; drop `url=` if no other node has it. Do not add edges unless
`--check` demands every node has one; if it does, add one edge copying the shape of the edge
with id `e-browser-kuma`, from `browser` to `pve-ui`, label `Proxmox UI :8006`, kind `http`.

## T19. Copy the ingest token to plex in a pipe (WP8 step 7; Peter runs it)

One line. Nothing is printed. It builds `/etc/hl-arch-agent.env` on plex with the host name and
the same token the dashboard on opti already uses.

```bash
ssh opti 'sudo grep -E "^HL_ARCH_INGEST_TOKEN=" /srv/docker/compose/.env | cut -d= -f2-' | ssh plex 'umask 077; t=$(cat); [ -n "$t" ] || { echo "no token received"; exit 1; }; printf "HL_ARCH_AGENT_HOST=plex\nHL_ARCH_AGENT_TOKEN=%s\n" "$t" | sudo tee /etc/hl-arch-agent.env >/dev/null; sudo chown root:root /etc/hl-arch-agent.env; sudo chmod 600 /etc/hl-arch-agent.env; echo written'
```

Expected output: `written`. If it prints `no token received`: the variable has a different name
on opti. Find the name WITHOUT printing values:
`ssh opti 'sudo grep -oE "^[A-Z_]*ARCH[A-Z_]*=" /srv/docker/compose/.env /etc/hl-arch-agent.env /etc/hl-agents.env'`
and tell Peter which name to use in the first half of the line. Do not print the value.

## T20. Entry for Pertal `backend/lib/hosts.js` (WP8 part D)

Add after the `noblenumbat` entry, before the `android` entry:

```js
  {
    // Hypervisor. No `console` on purpose: the Proxmox UI has its own shell and Cockpit is
    // not installed on plex.
    id: 'plex', label: 'plex', ip: '192.168.1.12', os: 'Proxmox VE 9',
    role: 'Hypervisor',
    agent: 'http://192.168.1.12:8787',
    links: { proxmox: 'https://plex.lan:8006' },
  },
```

## T21. Docs and rules text (WP8 part F)

Row for the host table in `homelab/agentic/rules/01-homelab-context.md` (after the `opti` row):

```
| `plex` | .12 | Proxmox VE 9 | **Hypervisor.** Dell OptiPlex 5070, bare metal, built entirely from the repo. Host files: `homelab/hosts/plex/host/` via `plex-deploy.yml`. Guests (`.13` to `.23`): `homelab/hosts/plex/tofu/` via `plex-guests.yml` (OpenTofu). UI `https://plex.lan:8006`. Own CI runner (label `plex`). No automatic updates or reboots. Not `opti`. |
```

Bullet for "Never do these" in the same file:

```
- **Change plex by hand**: no `qm`, `pct`, `pvesh`, `pvesm`, `pveum` writes over SSH and no
  config changes in the Proxmox UI. Host files go through `homelab/hosts/plex/host/`, guests
  through `homelab/hosts/plex/tofu/`. Never run `apt upgrade` on plex (Proxmox needs
  `apt full-upgrade`, supervised).
```

Section for `homelab/agentic/runbooks/01-hosts-and-ssh.md` (after the `opti` section):

```
### plex — 192.168.1.12
Hypervisor. Dell OptiPlex 5070, bare-metal **Proxmox VE 9** (Debian 13), ZFS root (`rpool`).
The first host built entirely from the repo; details in runbook 14.
- Web UI and API on `:8006` (`https://plex.lan:8006`, root with TOTP). Looking is fine,
  changing anything there is a bug.
- Host files from `homelab/hosts/plex/host/` (`plex-deploy.yml`); guests from
  `homelab/hosts/plex/tofu/` (`plex-guests.yml`, OpenTofu with the token `tofu@pve!ci`).
- Guests use `192.168.1.13` to `.23`, VMID = 100 + last octet.
- Self-hosted CI runner, label `plex`. hl-arch-agent on `:8787`.
- No homelab-autoupdate, no auto-reboot. Updates: supervised `apt full-upgrade`.
- SSH: `ssh plex` (user `ptm`; key `~/.ssh/homelab` on tux, `~/.ssh/plex` on ptm).
```

Row for the table in `homelab/agentic/skills/homelab-ssh/SKILL.md`:

```
| `plex` | Hypervisor (Proxmox VE). Read-only commands only: every change goes through the repo (`homelab/hosts/plex/`) |
```

Entry for `HOSTS` in `homelab/agentic/gen-workspace.py` (after the `opti` entry):

```python
    {"alias": "plex", "ip": "192.168.1.12",
     "role": "Hypervisor: bare-metal Proxmox VE 9 (UI :8006). Built from the repo: host files via "
             "plex-deploy.yml, guests (.13 to .23) via plex-guests.yml (OpenTofu); own CI runner"},
```

---

## T22. `homelab/hosts/plex/tofu/versions.tf` (WP9)

```hcl
# OpenTofu configuration for the guests on plex.
# Applied by .github/workflows/plex-guests.yml on plex itself. Try a change first with
# whatif.sh. Never run `tofu apply` by hand.

terraform {
  required_version = "~> 1.13.0"

  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = "0.125.1"
    }
  }

  # State lives on plex, outside the repo, and is encrypted (see the encryption block).
  backend "local" {
    path = "/var/lib/homelab/tofu/terraform.tfstate"
  }

  # State and plan files are encrypted with a passphrase from /etc/homelab/plex-tofu.env.
  # Do NOT rename the key provider or the method: the encrypted state refers to these names.
  encryption {
    key_provider "pbkdf2" "main" {
      passphrase = var.state_passphrase
    }

    method "aes_gcm" "main" {
      keys = key_provider.pbkdf2.main
    }

    state {
      method   = method.aes_gcm.main
      enforced = true
    }

    plan {
      method   = method.aes_gcm.main
      enforced = true
    }
  }
}

variable "state_passphrase" {
  description = "Passphrase for state and plan encryption. Set by TF_VAR_state_passphrase."
  type        = string
  sensitive   = true
}

# The API token comes from the environment variable PROXMOX_VE_API_TOKEN.
# There is no ssh block on purpose: nothing here needs SSH (cloud-init files are placed by
# the workflow, disks are imported through the API).
provider "proxmox" {
  endpoint = "https://plex.lan:8006/"
}

locals {
  node       = "plex"
  gateway    = "192.168.1.1"
  dns_server = "192.168.1.10"
}
```

## T23. `homelab/hosts/plex/tofu/images.tf` (WP9)

```hcl
# Cloud images, downloaded by Proxmox itself straight into the "local" storage.
# The URL points at a dated build, never at "latest", so the checksum stays valid.

resource "proxmox_virtual_environment_download_file" "debian13" {
  content_type       = "import"
  datastore_id       = "local"
  node_name          = local.node
  url                = "FILL_IN_URL_OF_debian-13-genericcloud-amd64-DATE.qcow2"
  file_name          = "debian-13-genericcloud-amd64.qcow2"
  checksum           = "FILL_IN_SHA512_FROM_SHA512SUMS"
  checksum_algorithm = "sha512"
}
```

## T24. `homelab/hosts/plex/tofu/modules/vm/main.tf` (WP9)

```hcl
# One Linux VM on plex, created from a cloud image, configured by cloud-init.
# Conventions (runbook section 5, decision 4):
#   IP    = 192.168.1.<ip_last>, ip_last from 13 to 23
#   VMID  = 100 + ip_last
#   MAC   = BC:24:11:00:01:<ip_last as two hex digits>
#   cloud-init user-data = tofu/cloud-init/<name>.yaml, installed by the workflow as
#                          local:snippets/<name>.yaml

terraform {
  required_providers {
    proxmox = {
      source = "bpg/proxmox"
    }
  }
}

variable "name" {
  description = "VM name and hostname. A file cloud-init/<name>.yaml must exist."
  type        = string
}

variable "ip_last" {
  description = "Last octet of the address, 13 to 23."
  type        = number

  validation {
    condition     = var.ip_last >= 13 && var.ip_last <= 23
    error_message = "ip_last must be between 13 and 23 (the guest range on this LAN)."
  }
}

variable "image_id" {
  description = "id of a proxmox_virtual_environment_download_file to import the disk from."
  type        = string
}

variable "node" {
  type = string
}

variable "gateway" {
  type = string
}

variable "dns_server" {
  type = string
}

variable "cores" {
  type    = number
  default = 2
}

variable "memory_mb" {
  type    = number
  default = 2048
}

variable "disk_gb" {
  type    = number
  default = 16
}

variable "tags" {
  type    = list(string)
  default = []
}

variable "protect" {
  description = "true for a guest that holds data: Proxmox then refuses to delete it or its disks."
  type        = bool
  default     = false
}

locals {
  vmid = 100 + var.ip_last
  ip   = "192.168.1.${var.ip_last}"
  mac  = format("BC:24:11:00:01:%02X", var.ip_last)
}

resource "proxmox_virtual_environment_vm" "this" {
  name        = var.name
  node_name   = var.node
  vm_id       = local.vmid
  description = "Managed by OpenTofu (homelab/hosts/plex/tofu). Do not change in the UI."
  tags        = sort(concat(["tofu"], var.tags))
  on_boot     = true
  protection  = var.protect

  agent {
    enabled = true
  }

  cpu {
    cores = var.cores
    type  = "host"
  }

  memory {
    dedicated = var.memory_mb
  }

  operating_system {
    type = "l26"
  }

  serial_device {}

  disk {
    datastore_id = "local-zfs"
    import_from  = var.image_id
    interface    = "virtio0"
    iothread     = true
    discard      = "on"
    size         = var.disk_gb
  }

  initialization {
    datastore_id = "local-zfs"

    ip_config {
      ipv4 {
        address = "${local.ip}/24"
        gateway = var.gateway
      }
    }

    dns {
      servers = [var.dns_server]
      domain  = "lan"
    }

    user_data_file_id = "local:snippets/${var.name}.yaml"
  }

  network_device {
    bridge      = "vmbr0"
    mac_address = local.mac
  }
}

output "ip" {
  value = local.ip
}

output "vmid" {
  value = local.vmid
}

output "mac" {
  value = local.mac
}
```

## T25. `homelab/hosts/plex/tofu/guests.tf` (WP9)

```hcl
# One module block per guest. Adding a guest: copy a block, choose the next free ip_last,
# add cloud-init/<name>.yaml, add the DNS lines on rpi, ask Peter for the router reservation.

# Throwaway test VM that proves the pipeline (runbook WP9). Holds nothing.
module "plex_test01" {
  source = "./modules/vm"

  name       = "plex-test01"
  ip_last    = 13
  cores      = 2
  memory_mb  = 2048
  disk_gb    = 16
  image_id   = proxmox_virtual_environment_download_file.debian13.id
  node       = local.node
  gateway    = local.gateway
  dns_server = local.dns_server
  tags       = ["test"]
  # protect  = true   # set this for any guest that holds data
}
```

## T26. `homelab/hosts/plex/tofu/cloud-init/plex-test01.yaml` (WP9)

The first line must be exactly `#cloud-config`. `hostname` must equal the VM name. Replace the
two key lines with the lines of `homelab/hosts/plex/host/authorized_keys`.

```yaml
#cloud-config
hostname: plex-test01
fqdn: plex-test01.lan
manage_etc_hosts: true
timezone: America/New_York
ssh_pwauth: false
users:
  - name: ptm
    gecos: homelab admin
    groups: [sudo, adm, systemd-journal]
    shell: /bin/bash
    sudo: "ALL=(ALL) NOPASSWD:ALL"
    lock_passwd: true
    ssh_authorized_keys:
      - ssh-ed25519 FILL_IN_KEY tux-workstation
      - ssh-ed25519 FILL_IN_KEY opti-hl-agents
package_update: true
packages:
  - qemu-guest-agent
runcmd:
  - systemctl enable --now qemu-guest-agent
```

## T27. `homelab/hosts/plex/tofu/whatif.sh` (WP9)

```bash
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
```

## T28. `.github/workflows/plex-guests.yml` (WP9)

```yaml
name: Deploy plex guests

# Guests on plex as code: OpenTofu + the bpg/proxmox provider, run on plex itself against its
# own API with the token tofu@pve!ci (/etc/homelab/plex-tofu.env, never in the repo).
#
# Safety rule (runbook decision 11): a plan that only adds or changes is applied on push.
# A plan that deletes or replaces ANYTHING is refused. To apply it, run this workflow by hand
# (Actions, "Deploy plex guests", Run workflow) and type DESTROY into the input.
#
# Cloud-init user-data files are copied to /var/lib/vz/snippets by this workflow, so the
# provider needs no SSH access.

on:
  push:
    branches: [main]
    paths:
      - "homelab/hosts/plex/tofu/**"
      - ".github/workflows/plex-guests.yml"
  workflow_dispatch:
    inputs:
      allow_destroy:
        description: "Type DESTROY to apply a plan that deletes or replaces something"
        required: false
        default: ""

concurrency:
  group: plex-guests
  cancel-in-progress: false

jobs:
  tofu:
    runs-on: [self-hosted, plex]
    timeout-minutes: 45
    env:
      DIR: homelab/hosts/plex/tofu
      PLAN: /var/lib/homelab/tofu/plan.bin
      TF_IN_AUTOMATION: "1"
      TF_INPUT: "0"
      TF_PLUGIN_CACHE_DIR: /var/lib/homelab/tofu/plugin-cache
      ALLOW_DESTROY: ${{ github.event.inputs.allow_destroy }}

    steps:
      - name: Checkout
        uses: actions/checkout@v4

      - name: Runner is on plex
        run: |
          [ "$(hostname)" = plex ] || { echo "::error::runner is on $(hostname), not plex"; exit 1; }

      - name: Install cloud-init snippets
        run: |
          set -euo pipefail
          shopt -s nullglob
          for f in "$DIR"/cloud-init/*.yaml; do
            head -1 "$f" | grep -qx '#cloud-config' || { echo "::error::$f does not start with #cloud-config"; exit 1; }
            if grep -q $'\r' "$f"; then echo "::error::$f has CR line endings"; exit 1; fi
            if grep -q 'FILL_IN' "$f"; then echo "::error::$f still contains FILL_IN"; exit 1; fi
            sudo install -m 0644 -o root -g root "$f" "/var/lib/vz/snippets/$(basename "$f")"
          done
          ls -1 /var/lib/vz/snippets/

      - name: Plan
        id: plan
        working-directory: ${{ env.DIR }}
        run: |
          set -euo pipefail
          if grep -rq 'FILL_IN' --include='*.tf' .; then echo "::error::a .tf file still contains FILL_IN"; exit 1; fi
          mkdir -p "$TF_PLUGIN_CACHE_DIR"
          set -a; . /etc/homelab/plex-tofu.env; set +a
          tofu init -input=false -lockfile=readonly
          tofu validate
          rc=0
          tofu plan -input=false -lock-timeout=120s -out="$PLAN" -detailed-exitcode || rc=$?
          if [ "$rc" = 1 ]; then echo "::error::tofu plan failed"; exit 1; fi
          if [ "$rc" = 0 ]; then
            echo "No changes."
            echo "changes=no" >> "$GITHUB_OUTPUT"
            exit 0
          fi
          destroys=$(tofu show -json "$PLAN" | jq '[.resource_changes[]? | select(.change.actions | index("delete"))] | length')
          {
            echo '### plex guests: plan'
            echo '```'
            tofu show -no-color "$PLAN" | tail -n 80
            echo '```'
          } >> "$GITHUB_STEP_SUMMARY"
          echo "changes=yes" >> "$GITHUB_OUTPUT"
          echo "destroys=$destroys" >> "$GITHUB_OUTPUT"
          echo "The plan has changes. Resources it deletes or replaces: $destroys"

      - name: Refuse a destructive plan unless it was asked for
        if: steps.plan.outputs.changes == 'yes' && steps.plan.outputs.destroys != '0'
        run: |
          if [ "$ALLOW_DESTROY" = "DESTROY" ]; then
            echo "Destroy allowed by the manual input."
            exit 0
          fi
          echo "::error::This plan deletes or replaces ${{ steps.plan.outputs.destroys }} resource(s). Nothing was applied. To apply it on purpose: Actions, Deploy plex guests, Run workflow, type DESTROY."
          exit 1

      - name: Apply
        if: steps.plan.outputs.changes == 'yes'
        working-directory: ${{ env.DIR }}
        run: |
          set -euo pipefail
          set -a; . /etc/homelab/plex-tofu.env; set +a
          tofu apply -input=false -lock-timeout=120s "$PLAN"

      - name: Remove the plan file
        if: always()
        run: rm -f "$PLAN"
```

## T29. Block for `.gitignore` (WP9)

```
# -- OpenTofu (homelab/hosts/plex/tofu) -- state and plans never belong in git; the
# provider lock file (.terraform.lock.hcl) DOES and is not listed here.
.terraform/
*.tfstate
*.tfstate.*
*.tfplan
plan.bin
```

## T30. Steps for `.github/workflows/checks.yml` (WP9)

Insert before the step `- name: Workflows reference no pre-restructure paths`:

```yaml
      - name: Install OpenTofu
        uses: opentofu/setup-opentofu@v1
        with:
          tofu_version: 1.13.11
          tofu_wrapper: false

      - name: plex OpenTofu config validates
        # Catches a typo in the .tf files before the push reaches the plex runner. Needs no
        # LAN and no credentials. The passphrase below is a dummy so the encryption block
        # can be evaluated; it is not a secret and encrypts nothing.
        working-directory: homelab/hosts/plex/tofu
        env:
          TF_VAR_state_passphrase: "ci-validate-only-not-a-secret-000000"
        run: |
          if grep -rq 'FILL_IN' . ; then echo "::error::a file under homelab/hosts/plex/tofu still contains FILL_IN"; exit 1; fi
          tofu init -backend=false -input=false -lockfile=readonly
          tofu validate
```

---

## T31. `homelab/hosts/plex/tofu/backup.tf` (WP10)

```hcl
# Nightly backup of every guest to plex's own "local" storage (/var/lib/vz/dump).
# opti pulls the files at 05:00 (homelab-plex-backup-pull.timer); plex holds no credential
# for opti. Failures are NOT mailed or pushed from Proxmox (alerting rule: one channel).

resource "proxmox_backup_job" "nightly" {
  id                = "nightly-all"
  comment           = "All guests, nightly. Managed by OpenTofu (homelab/hosts/plex/tofu)."
  schedule          = "*-*-* 02:30"
  storage           = "local"
  node              = local.node
  all               = true
  mode              = "snapshot"
  compress          = "zstd"
  notification_mode = "notification-system"

  prune_backups = {
    "keep-daily"  = "3"
    "keep-weekly" = "2"
  }
}
```

## T32. `homelab/hosts/opti/bin/hl-plex-backup-pull.sh` (WP10)

```bash
#!/usr/bin/env bash
# hl-plex-backup-pull: copy plex's vzdump files to opti's pool.
# Runs on opti as ptm from homelab-plex-backup-pull.timer, straight from the synced repo
# snapshot (like vaultwarden-dump.sh). Pull model on purpose: plex holds no credential for
# opti, so a broken or compromised plex cannot delete these copies.
#
# No --delete: a wiped or reinstalled plex must not empty this directory. Old copies are
# removed here by age instead.
set -euo pipefail

SRC_HOST=192.168.1.12
SRC_DIR=/var/lib/vz/dump/
DST_DIR=/srv/red/pve-backups
KEY=/home/ptm/.ssh/hl_agents
KEEP_DAYS=10

mountpoint -q "$DST_DIR" || { echo "ERROR: $DST_DIR is not a mounted dataset"; exit 1; }

rsync -a --partial --timeout=600 \
  --rsync-path="sudo rsync" \
  -e "ssh -i $KEY -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=10" \
  --include='vzdump-*' --exclude='*' \
  "ptm@${SRC_HOST}:${SRC_DIR}" "$DST_DIR/"

find "$DST_DIR" -maxdepth 1 -type f -name 'vzdump-*' -mtime +"$KEEP_DAYS" -delete

echo "pve-backups: $(find "$DST_DIR" -maxdepth 1 -type f -name 'vzdump-*' | wc -l) files, $(du -sh "$DST_DIR" | cut -f1)"
```

## T33. Units and deploy changes for the pull (WP10)

`homelab/hosts/opti/systemd/homelab-plex-backup-pull.service`:

```
[Unit]
# Pulls plex's nightly vzdump files into red/pve-backups (not part of the Samba share).
# Script: homelab/hosts/opti/bin/hl-plex-backup-pull.sh, run from the synced repo snapshot.
# A failure pages through the usual unit-failure hook.
Description=Pull plex guest backups to opti (red/pve-backups)
After=network-online.target zfs-mount.service
Wants=network-online.target
Requires=zfs-mount.service
OnFailure=hl-notify-failure@%n.service

[Service]
Type=oneshot
User=ptm
ExecStartPre=/usr/bin/mountpoint -q /srv/red/pve-backups
ExecStart=/bin/bash /srv/red/fs/ptm/repo/ptm4/homelab/hosts/opti/bin/hl-plex-backup-pull.sh
TimeoutStartSec=3h
Nice=10
IOSchedulingClass=idle
```

`homelab/hosts/opti/systemd/homelab-plex-backup-pull.timer`:

```
[Unit]
Description=Nightly pull of plex guest backups (after plex's 02:30 backup job)

[Timer]
OnCalendar=*-*-* 05:00
Persistent=true

[Install]
WantedBy=timers.target
```

In `.github/workflows/opti-deploy.yml`, step `Verify timers`: add
`homelab-plex-backup-pull.timer` to the end of the unit list on the line that starts with
`sudo systemctl enable --now homelab-docs.timer`. Change nothing else in that step. (The unit
files themselves are installed by the existing step `Install systemd units`, which copies every
`*.service` and `*.timer` in `homelab/hosts/opti/systemd/`.)

Lines for `homelab/hosts/opti/zfs/red-properties.tsv` (TAB between the three fields, like the
existing lines; replace `100G` with the size Peter approved):

```
# Copies of plex's guest backups (vzdump), pulled nightly by homelab-plex-backup-pull.timer.
# Not under red/fs, so not in the Samba share. The quota keeps backups from filling the pool.
red/pve-backups	quota	100G
# Backup files are replaced every night; snapshots would only hold deleted ones for months.
red/pve-backups	com.sun:auto-snapshot	false
```

---

## T34. Skeleton for `homelab/agentic/runbooks/14-plex-proxmox.md` (WP11)

Write real values where the skeleton says so. Take them from the log and from section 6 of the
plan. This file replaces the plan, so do not refer to the plan in it.

```markdown
# plex: Proxmox VE host

## What it is
(Hardware from section 6.1: model, CPU, RAM, disks, ZFS layout. IP, MAC, UI address.)

## The rules
- Nothing is changed by hand on plex or in the Proxmox UI. Host files: `homelab/hosts/plex/host/`
  (plex-deploy.yml). Guests: `homelab/hosts/plex/tofu/` (plex-guests.yml).
- A plan that deletes or replaces something needs a manual workflow run with `DESTROY`.
- Updates: `apt update && apt full-upgrade`, supervised, never `apt upgrade`. Reboot by hand,
  when no guest is doing something that matters.
- Secrets: `/etc/homelab/plex-tofu.env`, `/etc/hl-arch-agent.env`; master copies in Vaultwarden.

## Add a guest
(The checklist from WP9 step 12, with the real file names.)

## See what a change would do before committing
`bash homelab/hosts/plex/tofu/whatif.sh`

## Restore a guest from backup
(Where the files are on plex and on opti; the steps of the restore test from WP10 step 9; how
to copy a file back from opti: `rsync` from /srv/red/pve-backups to plex:/var/lib/vz/dump.)

## Rebuild plex from zero
1. BIOS settings (list them).
2. Install Proxmox VE (the values used: disk, ZFS level, ARC size, hostname, IP, gateway, DNS).
3. `bootstrap/day0.sh`, then store the new token and passphrase in Vaultwarden.
4. Register the runner (label `plex`).
5. Run "Deploy plex host", then copy `/etc/hl-arch-agent.env` (the one-line pipe), then run
   "Deploy hl-arch-agent".
6. The old OpenTofu state is gone with the disk. Run "Deploy plex guests": it recreates every
   guest from code. Restore their data from /srv/red/pve-backups on opti.

## Rotate the API token
(Peter, on plex: `pveum user token remove tofu@pve ci`, delete /etc/homelab/plex-tofu.env's
token line... write the exact steps that were verified, and note that the state passphrase
must NOT change.)

## Known issues
(Anything from the log: e1000e messages, Secure Boot, single disk.)
```
