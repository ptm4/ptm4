# plex

Dell OptiPlex 7050, bare-metal Proxmox VE 9. `192.168.1.12`, `plex.lan`. Not `opti`.

Rules for this host:

- After the one-time bootstrap, nothing is typed on plex. No hand-run `qm`, `pct`, `pvesh`,
  `pvesm`, `pveum`, and no config changes in the Proxmox web UI.
- Host files: `host/`, installed by `.github/workflows/plex-deploy.yml`.
- Guests: one folder per VM under `deployments/` here (see
  `homelab/terraform/README.md`), built from the shared module `homelab/terraform/modules/vm`
  by `.github/workflows/plex-guests.yml` (OpenTofu, bpg/proxmox). A plan that deletes something is refused unless the workflow is run by hand
  for that one deployment with `DESTROY`.
- Secrets are not here. They are `/etc/homelab/plex-tofu.env` and `/etc/hl-arch-agent.env` on
  the host (modes in `host/secret-perms.conf`), master copies in Vaultwarden.
- Updates: supervised `apt full-upgrade` only. Never `apt upgrade`. No automatic reboot.

## Images and ISOs

Two different things:

- **Cloud images** build a VM from the repo with no clicks. They are downloaded to plex by
  `deployments/base/` and chosen per VM with `image = "debian-13"` or `image = "ubuntu-26.04"`.
- **ISO library**: installer ISOs (Windows Server and so on) are not copied to plex. plex
  reads opti's `ptm/iso` folder over the network, read-only, as the Proxmox storage
  `opti-iso`. An ISO dropped into that folder on opti shows up by itself.

The storage `opti-iso` is defined in `.github/workflows/plex-deploy.yml` (step "ISO
library") and created by that workflow. The only thing not in the repo is the password of
the `ptm` share login on opti. Write it once on plex (it asks, nothing is shown):

```bash
sudo bash -c 'umask 077; read -rsp "ptm share password: " p; echo; printf "%s\n" "$p" > /etc/homelab/opti-smb.pw'
```

Then push, or run "Deploy plex host" by hand. To change the password later, run the same
command again and re-run the workflow.

Rebuild from zero: runbook `homelab/agentic/runbooks/14-plex-proxmox.md`.

| Folder | What |
|---|---|
| `bootstrap/` | `day0.sh`, run once as root after the install; `role-privs.txt`, the privileges of the automation role |
| `host/` | files for the host OS |
| `deployments/` | one folder per VM on this host (`base/` holds the cloud images) |
| `../../terraform/` | what every hypervisor shares: VM module, provider settings, template, `run.sh` |
