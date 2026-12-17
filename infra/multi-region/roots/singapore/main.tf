terraform {
  required_version = ">= 1.10, < 2.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
  backend "s3" {
    region       = "ap-southeast-1"
    key          = "mvp/ap-southeast-1/cluster.tfstate"
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region = "ap-southeast-1"
}

module "regional" {
  source            = "../../modules/regional"
  region_config     = jsondecode(file("${path.module}/../../regions.json"))["ap-southeast-1"]
  availability_zone = var.availability_zone
  instance_profile  = var.instance_profile
  capacity          = var.capacity
  approval          = var.approval
  extra_workers     = var.extra_workers
}

output "regional_inventory" {
  value = module.regional.regional_inventory
}

output "peering_attachment" {
  value = module.regional.peering_attachment
}

