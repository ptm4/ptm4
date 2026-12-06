# Template for one VM. To add a VM to a hypervisor (today: plex):
#   1. copy this folder to homelab/hosts/<host>/deployments/<name>
#      (lower-case letters, digits and dashes)
#   2. replace CHANGE-ME with <name> here and in cloud-init.yaml (hostname and fqdn)
#   3. set ip_last to the next free address:  bash homelab/terraform/addresses.sh
#      (200 to 253, unique across ALL hosts; the block is outside the router's DHCP pool,
#      so no reservation is needed)
#   4. optional: put the VM's containers in app/compose.yaml (see README.md, "Apps")
#   5. dry run:  bash homelab/terraform/whatif.sh <name>
#   6. commit and push. The workflow creates the VM and starts the containers.
# This template folder itself is never deployed: only folders under a host's deployments/ are.

module "vm" {
  source = "../../../../terraform/modules/vm"
  node   = var.host # the hypervisor this folder is under; filled in by run.sh

  name      = "CHANGE-ME"
  ip_last   = 201
  image     = "debian-13"     # or "ubuntu-26.04"
  cores     = 2
  memory_mb = 2048
  disk_gb   = 16
  tags      = ["test"]
  # protect = true   # set this for any VM that holds data: Proxmox then refuses to delete it
}

output "ip" {
  value = module.vm.ip
}
