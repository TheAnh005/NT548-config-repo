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
    key          = "mvp/global/routing-checks.tfstate"
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region = "us-east-1"
}

variable "zone_id" {
  type = string
  validation {
    condition     = can(regex("^Z[A-Z0-9]+$", var.zone_id))
    error_message = "Use the approved public Route 53 hosted zone ID."
  }
}

variable "regional_edges" {
  type = map(object({
    hostname = string
    ipv4     = string
  }))
  validation {
    condition     = toset(keys(var.regional_edges)) == toset(["singapore", "mumbai", "tokyo"]) && length(distinct([for k, v in var.regional_edges : trimsuffix(v.hostname, ".")])) == 3 && alltrue([for v in var.regional_edges : can(cidrnetmask("${v.ipv4}/32")) && can(regex("^[a-z0-9][a-z0-9.-]+[a-z0-9.]$", v.hostname))])
    error_message = "Provide three explicit regional DNS names and IPv4 addresses."
  }
}

resource "aws_route53_record" "regional" {
  for_each        = var.regional_edges
  zone_id         = var.zone_id
  name            = each.value.hostname
  type            = "A"
  ttl             = 60
  records         = [each.value.ipv4]
  allow_overwrite = false
}

resource "aws_route53_health_check" "regional" {
  for_each          = var.regional_edges
  fqdn              = trimsuffix(each.value.hostname, ".")
  ip_address        = each.value.ipv4
  port              = 443
  type              = "HTTPS"
  resource_path     = "/readyz"
  failure_threshold = 3
  request_interval  = 30
  enable_sni        = true
  tags              = { Project = "NT548", Cluster = each.key }
}

output "health_checks" {
  value = { for k, check in aws_route53_health_check.regional : k => check.id }
}

