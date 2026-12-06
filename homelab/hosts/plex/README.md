# plex

Dell OptiPlex 7050, bare-metal Proxmox VE 9. `192.168.1.12`, `plex.lan`. Not `opti`.

Rules for this host:

- After the one-time bootstrap, nothing is typed on plex. No hand-run `qm`, `pct`, `pvesh`,
  `pvesm`, `pveum`, and no config changes in the Proxmox web UI.
- Host files: `host/`, installed by `.github/workflows/plex-deploy.yml`.
- Guests: one folder per VM under `homelab/terraform/deployments/` (see
  `homelab/terraform/README.md`), built from the shared module `homelab/terraform/modules/vm`
  by `.github/workflows/plex-guests.yml` (OpenTofu, bpg/proxmox). A plan that deletes something is refused unless the workflow is run by hand
  for that one deployment with `DESTROY`.
- Secrets are not here. They are `/etc/homelab/plex-tofu.env` and `/etc/hl-arch-agent.env` on
  the host (modes in `host/secret-perms.conf`), master copies in Vaultwarden.
- Updates: supervised `apt full-upgrade` only. Never `apt upgrade`. No automatic reboot.

Rebuild from zero: runbook `homelab/agentic/runbooks/14-plex-proxmox.md`.

| Folder | What |
|---|---|
| `bootstrap/` | `day0.sh`, run once as root after the install; `role-privs.txt`, the privileges of the automation role |
| `host/` | files for the host OS |
| `../../terraform/` | all OpenTofu: shared VM module, template, one folder per VM |
