# One Linux VM on plex, created from a cloud image, configured by cloud-init.
# Conventions (runbook section 5, decision 4):
#   IP    = 192.168.1.<ip_last>, ip_last from 13 to 23
#   VMID  = 100 + ip_last
#   MAC   = BC:24:11:00:01:<ip_last as two hex digits>
#   cloud-init user-data = homelab/terraform/deployments/<name>/cloud-init.yaml, installed as
#                          local:snippets/<name>.yaml

terraform {
  required_providers {
    proxmox = {
      source = "bpg/proxmox"
    }
  }
}

variable "name" {
  description = "VM name and hostname. Must equal the deployment folder name."
  type        = string
}

variable "ip_last" {
  description = "Last octet of the address, 13 to 23."
  type        = number

  validation {
    condition     = var.ip_last >= 13 && var.ip_last <= 23
    error_message = "ip_last must be between 13 and 23 (the guest range on this LAN)."
  }
}

variable "image_id" {
  description = "Volume id of the cloud image to import the disk from. Images are downloaded by deployments/base."
  type        = string
  default     = "local:import/debian-13-genericcloud-amd64.qcow2"
}

variable "node" {
  type    = string
  default = "plex"
}

variable "gateway" {
  type    = string
  default = "192.168.1.1"
}

variable "dns_server" {
  type    = string
  default = "192.168.1.10"
}

variable "cores" {
  type    = number
  default = 2
}

variable "memory_mb" {
  type    = number
  default = 2048
}

variable "disk_gb" {
  type    = number
  default = 16
}

variable "tags" {
  type    = list(string)
  default = []
}

variable "protect" {
  description = "true for a guest that holds data: Proxmox then refuses to delete it or its disks."
  type        = bool
  default     = false
}

locals {
  vmid = 100 + var.ip_last
  ip   = "192.168.1.${var.ip_last}"
  mac  = format("BC:24:11:00:01:%02X", var.ip_last)
}

resource "proxmox_virtual_environment_vm" "this" {
  name        = var.name
  node_name   = var.node
  vm_id       = local.vmid
  description = "Managed by OpenTofu (homelab/terraform/deployments). Do not change in the UI."
  tags        = sort(concat(["tofu"], var.tags))
  on_boot     = true
  protection  = var.protect

  agent {
    enabled = true
  }

  cpu {
    cores = var.cores
    type  = "host"
  }

  memory {
    dedicated = var.memory_mb
  }

  operating_system {
    type = "l26"
  }

  serial_device {}

  disk {
    datastore_id = "local-zfs"
    import_from  = var.image_id
    interface    = "virtio0"
    iothread     = true
    discard      = "on"
    size         = var.disk_gb
  }

  initialization {
    datastore_id = "local-zfs"

    ip_config {
      ipv4 {
        address = "${local.ip}/24"
        gateway = var.gateway
      }
    }

    dns {
      servers = [var.dns_server]
      domain  = "lan"
    }

    user_data_file_id = "local:snippets/${var.name}.yaml"
  }

  network_device {
    bridge      = "vmbr0"
    mac_address = local.mac
  }
}

output "ip" {
  value = local.ip
}

output "vmid" {
  value = local.vmid
}

output "mac" {
  value = local.mac
}
