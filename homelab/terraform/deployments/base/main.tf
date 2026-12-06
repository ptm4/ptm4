# Deployment "base": things every VM deployment relies on. Today: the cloud images.
# It has its own state like every other deployment and is always applied first.
#
# Cloud images, downloaded by Proxmox itself straight into the "local" storage.
# The URL points at a dated build, never at "latest", so the checksum stays valid.

resource "proxmox_download_file" "debian13" {
  content_type       = "import"
  datastore_id       = "local"
  node_name          = "plex"
  url                = "https://cloud.debian.org/images/cloud/trixie/20261130-2678/debian-13-genericcloud-amd64-20261130-2678.qcow2"
  file_name          = "debian-13-genericcloud-amd64.qcow2"
  checksum           = "f5bb8e84eb2b99de53f38b2cfaad68364bdcebace3007235c367678f03b628d18b09fc20ee214c25c85a6f3e6eb4cdb68fce9978337e8939ca1f35d76ecf8407"
  checksum_algorithm = "sha512"
}
