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
    key          = "mvp/global/peering.tfstate"
    encrypt      = true
    use_lockfile = true
  }
}

locals {
  regions = jsondecode(file("${path.module}/../../regions.json"))
}

provider "aws" {
  region = "ap-southeast-1"
}

variable "singapore" {
  type = object({
    region            = string
    vpc_id            = string
    vpc_cidr          = string
    route_table_id    = string
    nodes_sg_id       = string
    server_private_ip = string
  })
  validation {
    condition     = var.singapore.region == "ap-southeast-1" && var.singapore.vpc_cidr == local.regions["ap-southeast-1"].vpc && var.singapore.server_private_ip == cidrhost(local.regions["ap-southeast-1"].subnet, 10)
    error_message = "Use the matching singapore attachment from the approved regional inventory."
  }
}


provider "aws" {
  alias  = "mumbai"
  region = "ap-south-1"
}

variable "mumbai" {
  type = object({
    region            = string
    vpc_id            = string
    vpc_cidr          = string
    route_table_id    = string
    nodes_sg_id       = string
    server_private_ip = string
  })
  validation {
    condition     = var.mumbai.region == "ap-south-1" && var.mumbai.vpc_cidr == local.regions["ap-south-1"].vpc && var.mumbai.server_private_ip == cidrhost(local.regions["ap-south-1"].subnet, 10)
    error_message = "Use the matching mumbai attachment from the approved regional inventory."
  }
}

module "mumbai" {
  source = "../../modules/peering"
  providers = {
    aws      = aws
    aws.peer = aws.mumbai
  }
  hub   = var.singapore
  spoke = var.mumbai
}

provider "aws" {
  alias  = "tokyo"
  region = "ap-northeast-1"
}

variable "tokyo" {
  type = object({
    region            = string
    vpc_id            = string
    vpc_cidr          = string
    route_table_id    = string
    nodes_sg_id       = string
    server_private_ip = string
  })
  validation {
    condition     = var.tokyo.region == "ap-northeast-1" && var.tokyo.vpc_cidr == local.regions["ap-northeast-1"].vpc && var.tokyo.server_private_ip == cidrhost(local.regions["ap-northeast-1"].subnet, 10)
    error_message = "Use the matching tokyo attachment from the approved regional inventory."
  }
}

module "tokyo" {
  source = "../../modules/peering"
  providers = {
    aws      = aws
    aws.peer = aws.tokyo
  }
  hub   = var.singapore
  spoke = var.tokyo
}
