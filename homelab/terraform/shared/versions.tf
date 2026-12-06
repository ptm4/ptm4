# Shared by every deployment under homelab/hosts/<host>/deployments/.
# run.sh (used by the workflow plex-guests.yml, by whatif.sh and by the repo checks) COPIES this file into a
# deployment folder as zz_shared.tf before running OpenTofu there. Do not copy it by hand
# and do not commit the copies (they are in .gitignore).

terraform {
  required_version = "~> 1.13.0"

  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = "0.125.1"
    }
  }

  # One state file per deployment, on the hypervisor itself, outside the repo. The path is passed at init:
  #   -backend-config="path=/var/lib/homelab/tofu/state/<deployment>.tfstate"
  backend "local" {}

  # State and plan files are encrypted with a passphrase from /etc/homelab/plex-tofu.env.
  # Do NOT rename the key provider or the method: the encrypted state refers to these names.
  encryption {
    key_provider "pbkdf2" "main" {
      passphrase = var.state_passphrase
    }

    method "aes_gcm" "main" {
      keys = key_provider.pbkdf2.main
    }

    state {
      method   = method.aes_gcm.main
      enforced = true
    }

    plan {
      method   = method.aes_gcm.main
      enforced = true
    }
  }
}

variable "state_passphrase" {
  description = "Passphrase for state and plan encryption. Set by TF_VAR_state_passphrase."
  type        = string
  sensitive   = true
}

variable "host" {
  description = "The hypervisor this deployment belongs to, which is also its Proxmox node name. Set by run.sh (TF_VAR_host) from the folder the deployment is in."
  type        = string
}

# Nothing host-specific is written here, so every hypervisor uses this same file:
#   PROXMOX_VE_ENDPOINT   set by run.sh from the host name (https://<host>.lan:8006/)
#   PROXMOX_VE_API_TOKEN  from /etc/homelab/<host>-tofu.env on that host
# There is no ssh block on purpose: nothing here needs SSH (cloud-init files are placed by
# the workflow, disks are imported through the API).
provider "proxmox" {}
