# seerr: Seerr media requests (:5055), alone in its own small VM on opti.
# The container is defined in app/compose.yaml; run.sh copies that folder into the VM.
# Sized from what the container used on the old opti (about 350 MB). Raise memory_mb or
# disk_gb here if it proves too tight.

module "vm" {
  source = "../../../../terraform/modules/vm"
  node   = var.host # the hypervisor this folder is under; filled in by run.sh

  name      = "seerr"
  ip_last   = 214
  image     = "debian-13"
  cores     = 1
  memory_mb = 1024
  disk_gb   = 8
  tags      = ["media"]
  # protect = true belongs here once Seerr's settings and request history have been copied
  # in from the old opti. Until then the VM is empty and may be rebuilt, so it is off.
  protect = false
}

output "ip" {
  value = module.vm.ip
}
