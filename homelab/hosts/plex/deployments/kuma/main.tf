# kuma: Uptime Kuma (:3001), the outside-in monitors for every host and service, alone in
# its own small VM. It lives apart from the things it watches.
# The container is defined in app/compose.yaml; run.sh copies that folder into the VM.
# Sized small on purpose. Raise memory_mb or disk_gb here if it proves too tight.

module "vm" {
  source = "../../../../terraform/modules/vm"
  node   = var.host # the hypervisor this folder is under; filled in by run.sh

  name      = "kuma"
  ip_last   = 201
  image     = "debian-13"
  cores     = 1
  memory_mb = 768
  disk_gb   = 8
  tags      = ["monitoring"]
  # protect = true belongs here once Kuma's monitors and history have been moved in from the
  # old laptop. Until then the VM is empty and may be rebuilt, so it is off.
  protect = false
}

output "ip" {
  value = module.vm.ip
}
