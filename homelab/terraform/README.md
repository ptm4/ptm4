# homelab/terraform

Everything OpenTofu for the homelab's VMs. Today every VM runs on plex (Proxmox VE).

```
homelab/terraform/
  modules/vm/      the one shared module every VM is created from
  shared/          provider, state and encryption settings, identical for every deployment
  template/        copy this folder to start a new VM
  deployments/     one folder per VM; base/ holds the cloud images
  run.sh           validate, plan or apply ONE deployment folder
  whatif.sh        dry run from the workstation before committing
```

## Add a VM

1. Copy `template/` to `deployments/<name>/` (lower-case letters, digits, dashes).
2. In `main.tf` and `cloud-init.yaml` replace `CHANGE-ME` with `<name>`.
3. Pick a free `ip_last` from 13 to 23. No other deployment may use it.
4. `bash homelab/terraform/whatif.sh <name>` shows what the push would do.
5. Commit and push. `.github/workflows/plex-guests.yml` creates the VM on plex.

## How a push is handled

- A push that adds or changes a folder under `deployments/` plans and applies **that folder
  only**. Each folder has its own encrypted state file on plex
  (`/var/lib/homelab/tofu/state/<folder>.tfstate`), so one VM can never affect another.
- A change to `modules/`, `shared/` or `run.sh` re-plans every folder. `base` always goes first.
- A change to `template/` deploys nothing.
- A plan that deletes or replaces something is refused. To apply it, run the workflow by hand,
  name that ONE deployment and type `DESTROY`. `DESTROY` is ignored for "all".
- Deleting a folder does **not** delete the VM; the run prints a warning. To remove the VM,
  run the workflow by hand with the folder's name and `DESTROY`. With the folder gone, that
  destroys everything in that deployment's state and then removes its state file.

## Conventions (run.sh refuses anything else)

- VM name = folder name = `hostname` in `cloud-init.yaml`.
- Address `192.168.1.<ip_last>`, `ip_last` 13 to 23, unique across deployments.
- VMID = 100 + `ip_last`. MAC = `BC:24:11:00:01:<ip_last in hex>`.
- Folders whose name starts with `_` are skipped.

Credentials never live here: the API token and the state passphrase are in
`/etc/homelab/plex-tofu.env` on plex.
