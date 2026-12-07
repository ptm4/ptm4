# homelab/terraform

The OpenTofu pieces every hypervisor shares. ("tofu" is OpenTofu, the open-source Terraform:
same files, same language.) Nothing in this folder belongs to one host, so when a second
machine becomes a Proxmox hypervisor it uses these same files.

```
homelab/terraform/                  shared, host-neutral
  modules/vm/      the one module every VM is created from
  shared/          provider, state and encryption settings, identical for every deployment
  template/        copy this folder to start a new VM
  run.sh           validate, plan or apply ONE deployment folder of one host
  addresses.sh     who has which VM address on every host, and the next free one
  reserved-addresses.txt   addresses held for things that have no VM folder
  whatif.sh        dry run from the workstation before committing

homelab/hosts/<host>/deployments/   what actually runs on that host (today: plex)
  base/                    the cloud images VMs are built from
  <name>/main.tf           one VM: size and address
  <name>/cloud-init.yaml   its first-boot setup (user, keys, packages)
  <name>/app/              optional: compose.yaml and the files it mounts
```

## Add a VM

1. Copy `template/` to `homelab/hosts/plex/deployments/<name>/` (lower-case letters, digits,
   dashes).
2. In `main.tf` and `cloud-init.yaml` replace `CHANGE-ME` with `<name>`.
3. Set `ip_last` to the next free address: `bash homelab/terraform/addresses.sh` prints it.
   Pick the image: `image = "debian-13"` (default) or `image = "ubuntu-26.04"`.
4. Optional: describe the VM's containers in `app/compose.yaml`.
5. `bash homelab/terraform/whatif.sh <name>` shows what the push would do.
6. Commit and push. `.github/workflows/plex-guests.yml` creates the VM on plex and starts
   its containers.

No router click is needed: the router's DHCP pool ends at `.199`, so `.200` to `.253`
belong to VMs and are never handed to another device.

## Addresses

Every hypervisor draws its VM addresses from the same block, `192.168.1.200` to `.253`.
There is no list to keep: `addresses.sh` reads `ip_last` from every VM folder on every host.

```bash
bash homelab/terraform/addresses.sh          # table of who has what, and the next free address
bash homelab/terraform/addresses.sh check    # same, and fails on a duplicate or an address outside the block
```

The repo checks, `run.sh` and `whatif.sh` all run the check, so a push with a clash is
refused before anything is created. An address used by something without a VM folder goes
in `reserved-addresses.txt`.

## Apps (what runs inside a VM)

A VM folder may have an `app/` folder with a `compose.yaml` (plus any config files it mounts).
After every apply, `run.sh` copies `app/` to `/opt/app` inside the VM and runs
`docker compose up -d --remove-orphans` there. A push that changes only `app/` does the same
without touching the VM itself. So the repo is the only place a container is defined.

- Keep data outside `/opt/app` (the VMs here use `/srv/data/<service>`): `/opt/app` is
  replaced as a whole on every deploy.
- Secrets never go into `app/`. Put them in a file inside the VM (for example
  `/etc/app.env`, mode 600) and reference it with `env_file:`.
- The hypervisor logs in to its guests with its own key, `/var/lib/homelab/tofu/guest-key`,
  created on first use and never copied anywhere. The line `- __PLEX_DEPLOY_KEY__` in
  `cloud-init.yaml` is replaced by its public half when the VM is created.
- `cloud-init.yaml` only acts on a VM's first boot. Changing it later changes nothing in an
  existing VM; rebuild the VM (manual run with DESTROY, then push) to apply it.

## How a push is handled

- A push that adds or changes a folder under `homelab/hosts/plex/deployments/` plans and
  applies **that folder only**. Each folder has its own encrypted state file on plex
  (`/var/lib/homelab/tofu/state/<folder>.tfstate`), so one VM can never affect another.
- A change to `modules/`, `shared/` or `run.sh` here re-plans every folder. `base` always
  goes first.
- A change to `template/` deploys nothing.
- A plan that deletes or replaces something is refused. To apply it, run the workflow by hand,
  name that ONE deployment and type `DESTROY`. `DESTROY` is ignored for "all".
- A VM with `protect = true` is never deleted or rebuilt, not even with `DESTROY`: Proxmox
  refuses. To rebuild or remove it, set `protect = false` in its `main.tf` first. If the
  same push also rebuilds the VM, the `DESTROY` run lifts the flag itself, because the repo
  no longer asks for it.
- Deleting a folder does **not** delete the VM; the run prints a warning. To remove the VM,
  run the workflow by hand with the folder's name and `DESTROY`. With the folder gone, that
  destroys everything in that deployment's state and then removes its state file.

## Images

`homelab/hosts/<host>/deployments/base/` downloads the cloud images (dated builds with a
checksum) to the host. A VM names one with `image = "..."`. To offer another image: add a
`proxmox_download_file` to `base/main.tf` and one line to `local.images` (plus the name in
the validation) in `modules/vm/main.tf`. The Docker install in the template works on Debian
and Ubuntu.

## Conventions (run.sh refuses anything else)

- VM name = folder name = `hostname` in `cloud-init.yaml`.
- Address `192.168.1.<ip_last>`, `ip_last` 200 to 253, unique across all hosts.
- VMID = `ip_last`: the ID shown in Proxmox is the last number of the address
  (`192.168.1.200` is VM 200). MAC = `BC:24:11:00:01:<ip_last in hex>`.
- Folders whose name starts with `_` are skipped.
- A folder with `app/` must have `app/compose.yaml`, the `__PLEX_DEPLOY_KEY__` line and the
  Docker install (the `install-docker` part of the template) in `cloud-init.yaml`.

## A second hypervisor later

Create `homelab/hosts/<host>/deployments/` with its own `base/`, give the host a
`/etc/homelab/<host>-tofu.env` and a runner, and copy `plex-guests.yml` with the host name
changed. `run.sh` and `whatif.sh` take the host as their last argument. The VM files need
no change: `node = var.host` is filled in from the folder the VM is under.

Credentials never live here: the API token and the state passphrase are in
`/etc/homelab/plex-tofu.env` on plex.
