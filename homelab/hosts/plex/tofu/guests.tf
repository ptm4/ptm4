# One module block per guest. Adding a guest: copy a block, choose the next free ip_last,
# add cloud-init/<name>.yaml, add the DNS lines on rpi, ask Peter for the router reservation.

# Throwaway test VM that proves the pipeline (runbook WP9). Holds nothing.
# 2026-12-06: test VM removed again after it proved the pipeline (created by a push in 45 s,
# reachable by SSH key, guest agent up). Kept as a commented example of a guest block.
# module "plex_test01" {
#   source = "./modules/vm"
#
#   name       = "plex-test01"
#   ip_last    = 13
#   cores      = 2
#   memory_mb  = 2048
#   disk_gb    = 16
#   image_id   = proxmox_download_file.debian13.id
#   node       = local.node
#   gateway    = local.gateway
#   dns_server = local.dns_server
#   tags       = ["test"]
#   # protect  = true   # set this for any guest that holds data
# }
