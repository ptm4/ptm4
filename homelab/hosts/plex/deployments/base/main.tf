# Deployment "base": things every VM deployment relies on. Today: the cloud images.
# It has its own state like every other deployment and is always applied first.
#
# Cloud images, downloaded by Proxmox itself straight into the "local" storage.
# The URL points at a dated build, never at "latest", so the checksum stays valid.

resource "proxmox_download_file" "debian13" {
  content_type       = "import"
  datastore_id       = "local"
  node_name          = var.host
  url                = "https://cloud.debian.org/images/cloud/trixie/20261130-2678/debian-13-genericcloud-amd64-20261130-2678.qcow2"
  file_name          = "debian-13-genericcloud-amd64.qcow2"
  checksum           = "f5bb8e84eb2b99de53f38b2cfaad68364bdcebace3007235c367678f03b628d18b09fc20ee214c25c85a6f3e6eb4cdb68fce9978337e8939ca1f35d76ecf8407"
  checksum_algorithm = "sha512"
}

# Ubuntu 26.04 LTS server cloud image. Ubuntu publishes it as ".img"; it is a qcow2 file, so
# it is stored under a ".qcow2" name (Proxmox only imports disks with a known extension).
resource "proxmox_download_file" "ubuntu2604" {
  content_type       = "import"
  datastore_id       = "local"
  node_name          = var.host
  url                = "https://cloud-images.ubuntu.com/releases/resolute/release-20261129/ubuntu-26.04-server-cloudimg-amd64.img"
  file_name          = "ubuntu-26.04-server-cloudimg-amd64.qcow2"
  checksum           = "28e6cfe70a195c262710462f8047639f7948b48adcb4a3f1417fe1a53850ab6d"
  checksum_algorithm = "sha256"
}
