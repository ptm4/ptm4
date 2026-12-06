# Template for one VM on plex. To add a VM:
#   1. copy this folder to homelab/terraform/deployments/<name>
#      (lower-case letters, digits and dashes)
#   2. replace CHANGE-ME with <name> here and in cloud-init.yaml (hostname and fqdn)
#   3. pick a free ip_last between 13 and 23 (no other deployment may use it)
#   4. dry run:  bash homelab/terraform/whatif.sh <name>
#   5. commit and push. The workflow creates the VM.
# This template folder itself is never deployed: only folders under deployments/ are.

module "vm" {
  source = "../../modules/vm"

  name      = "CHANGE-ME"
  ip_last   = 13
  cores     = 2
  memory_mb = 2048
  disk_gb   = 16
  tags      = ["test"]
  # protect = true   # set this for any VM that holds data: Proxmox then refuses to delete it
}

output "ip" {
  value = module.vm.ip
}
