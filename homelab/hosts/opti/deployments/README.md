# VMs on opti

One folder per VM, built from the shared module in `homelab/terraform/` exactly like plex's
(`homelab/terraform/README.md` explains the folder layout). Status **2026-12-07: drafts.**
opti is not a Proxmox host yet and no workflow deploys this folder, so nothing here creates
anything. The repo checks do validate every folder.

Rules Peter set: one small VM per service, named plainly after the service; addresses from
`192.168.1.200` to `.253`; the VM's ID in Proxmox equals the last number of its address.

## The fifteen VMs

Names were approved by Peter on 2026-12-06. Addresses and sizes below are proposals: `.210`
to `.224` keeps opti's VMs together and leaves `.202` to `.209` for plex. Sizes come from
what each container used on the old opti, with headroom for the VM's own system.

| VM | Address | Cores | Memory | Disk | Runs | Folder |
|---|---|---|---|---|---|---|
| `vaultwarden` | .210 | 1 | 1024 MB | 8 GB | Vaultwarden, its MariaDB, HTTPS front | to write |
| `webapp-pertal` | .211 | 1 | 1024 MB | 8 GB | Pertal (dashboard v4), HTTPS front | to write |
| `webapp-dashboard` | .212 | 1 | 768 MB | 8 GB | old v3 dashboard, HTTPS front | to write |
| `notes` | .213 | 1 | 512 MB | 6 GB | notes app | to write |
| `seerr` | .214 | 1 | 1024 MB | 8 GB | Seerr | **drafted** |
| `dozzle` | .215 | 1 | 512 MB | 6 GB | Dozzle log viewer | to write |
| `hltv-api` | .216 | 2 | 2048 MB | 12 GB | HLTV data API (drives a Chromium) | to write |
| `discord-weather` | .217 | 1 | 768 MB | 6 GB | weather bot | to write |
| `discord-sports` | .218 | 1 | 768 MB | 6 GB | sports bot | to write |
| `discord-jellyfin` | .219 | 1 | 768 MB | 6 GB | new-media bot | to write |
| `discord-hltv` | .220 | 1 | 768 MB | 6 GB | CS2 news bot | to write |
| `discord-healthdigest` | .221 | 1 | 768 MB | 6 GB | health summary bot | to write |
| `cockpit` | .222 | 1 | 768 MB | 8 GB | the three Cockpit console gateways | to write |
| `homelab-db` | .223 | 1 | 1024 MB | 16 GB | homelab-db, ingest, MCP on :9100 | to write |
| `homelab-agents` | .224 | 1 | 1024 MB | 12 GB | agent dispatcher and collectors | to write |

Total: 16 cores shared over 4 real ones, about 13.6 GB of opti's 32 GB.

`seerr` was written first because it is the only service that is a single published image
with one data folder and no ties to the others. It is the proof that a VM on opti works.

## What has to be settled before the other fourteen

On the old opti all of these were containers in one compose file on one machine. They shared
a private Docker network and read folders of the pool directly. As separate VMs they cannot.
Each point below needs one decision; none is hard, but they shape every remaining folder.

1. **Services built from source.** The bots, hltv-api, notes, Pertal and the Cockpit gateway
   are built from `homelab/hosts/opti/apps/<name>/`. `run.sh` only copies a VM's own `app/`
   folder into the VM. Either the source moves into each VM's `app/`, or `run.sh` learns to
   copy extra folders. `discord-sports` also needs the shared `_botkit` folder.
2. **Folders of the pool.** Read today straight from `/srv/red/fs/ptm/`: the TLS
   certificates (Vaultwarden and both web fronts), `agent-logs` (dashboard, health bot),
   `security-reports` and the repo snapshot (dashboard, Pertal), `wbdb/backup` (weather bot).
   A VM has to mount the share from `192.168.1.11` (a read-only login for most), or get its
   own copy at deploy time.
3. **Names instead of the private network.** `discord-hltv` reaches `hltv-api` by container
   name; the web fronts reach the dashboard, notes, Dozzle and the Cockpit gateways the same
   way. Across VMs these become addresses from the table above.
4. **The Cockpit gateways** sit on a Docker network that nothing else can reach, on purpose:
   they hand out root consoles. In its own VM the gateway needs a firewall rule that lets
   only the Pertal VM in.
5. **Addresses people and machines already use.** `192.168.1.11:443` (Vaultwarden),
   `:8443` and `:8444` (dashboards), `:5055` (Seerr), `:9100` (homelab-db and the MCP),
   `:9099` (dispatcher). Each either moves to the VM's address, with the Pi-hole record and
   the clients updated, or opti forwards the port. The certificates are issued for
   `bitwarden.rpi.lan` and `webapp.rpi.lan`, so moving those two is a DNS change only.
6. **Dozzle** reads the Docker socket of the machine it runs on. With one container per VM
   it sees only itself, unless every VM runs a Dozzle agent. It may not be worth keeping.
7. **Data to carry over.** Named Docker volumes on the pool
   (`/var/lib/docker/volumes/compose_*`) and the folders under `/srv/docker/compose/`
   (Vaultwarden data, MariaDB data). Each VM's data goes to `/srv/data/<service>` inside it.
8. **Secrets.** Today one `/srv/docker/compose/.env`. Each VM gets only its own lines, in
   `/etc/app.env` (mode 600), never in the repo.
