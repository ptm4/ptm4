# One Linux VM on a Proxmox host, created from a cloud image, configured by cloud-init.
# Shared by every host: a VM is one folder under homelab/hosts/<host>/deployments/<name>/
# whose main.tf calls this module.
# Conventions:
#   IP    = 192.168.1.<ip_last>, ip_last from 200 to 253. The router's DHCP pool ends at
#           .199, so these addresses are never handed to another device and a VM needs no
#           reservation in the router. Every hypervisor draws from this one block;
#           homelab/terraform/addresses.sh shows who has what and refuses duplicates.
#   VMID  = ip_last                  (192.168.1.200 is VM 200: the ID in the Proxmox tree
#           is the last number of the address)
#   MAC   = BC:24:11:00:01:<ip_last as two hex digits>
#   cloud-init user-data = that folder's cloud-init.yaml, installed as local:snippets/<name>.yaml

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
  description = "Last octet of the address, 200 to 253."
  type        = number

  validation {
    condition     = var.ip_last >= 200 && var.ip_last <= 253
    error_message = "ip_last must be between 200 and 253 (the VM block, outside the router's DHCP pool)."
  }
}

variable "image" {
  description = "Which cloud image the VM's disk is copied from: debian-13 or ubuntu-26.04. The images are downloaded by the host's deployments/base."
  type        = string
  default     = "debian-13"

  validation {
    condition     = contains(["debian-13", "ubuntu-26.04"], var.image)
    error_message = "image must be \"debian-13\" or \"ubuntu-26.04\". To offer another one, add it to deployments/base and to local.images in this module."
  }
}

variable "node" {
  description = "Proxmox node (hypervisor) the VM runs on. Every main.tf passes node = var.host."
  type        = string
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
  # name used in a VM's main.tf  =>  where deployments/base stored that image
  images = {
    "debian-13"    = "local:import/debian-13-genericcloud-amd64.qcow2"
    "ubuntu-26.04" = "local:import/ubuntu-26.04-server-cloudimg-amd64.qcow2"
  }
  vmid = var.ip_last
  ip   = "192.168.1.${var.ip_last}"
  mac  = format("BC:24:11:00:01:%02X", var.ip_last)
}

resource "proxmox_virtual_environment_vm" "this" {
  name        = var.name
  node_name   = var.node
  vm_id       = local.vmid
  description = "Managed by OpenTofu (homelab/hosts/${var.node}/deployments/${var.name}). Do not change in the UI."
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
    import_from  = local.images[var.image]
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
