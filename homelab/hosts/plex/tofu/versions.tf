# OpenTofu configuration for the guests on plex.
# Applied by .github/workflows/plex-guests.yml on plex itself. Try a change first with
# whatif.sh. Never run `tofu apply` by hand.

terraform {
  required_version = "~> 1.13.0"

  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = "0.125.1"
    }
  }

  # State lives on plex, outside the repo, and is encrypted (see the encryption block).
  backend "local" {
    path = "/var/lib/homelab/tofu/terraform.tfstate"
  }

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

# The API token comes from the environment variable PROXMOX_VE_API_TOKEN.
# There is no ssh block on purpose: nothing here needs SSH (cloud-init files are placed by
# the workflow, disks are imported through the API).
provider "proxmox" {
  endpoint = "https://plex.lan:8006/"
}

locals {
  node       = "plex"
  gateway    = "192.168.1.1"
  dns_server = "192.168.1.10"
}
