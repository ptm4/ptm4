# ntfy: the homelab's push-notification server (:2586), alone in its own small VM.
# It lives apart from the things it reports on: "opti is down" must still be deliverable.
# The container is defined in app/compose.yaml; run.sh copies that folder into the VM.
# Sized small on purpose. Raise memory_mb or disk_gb here if it proves too tight.

module "vm" {
  source = "../../../../terraform/modules/vm"
  node   = var.host # the hypervisor this folder is under; filled in by run.sh

  name      = "ntfy"
  ip_last   = 200
  image     = "debian-13"
  cores     = 1
  memory_mb = 512
  disk_gb   = 6
  tags      = ["monitoring"]
}

output "ip" {
  value = module.vm.ip
}
