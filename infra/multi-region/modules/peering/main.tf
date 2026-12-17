terraform {
  required_providers {
    aws = {
      source                = "hashicorp/aws"
      configuration_aliases = [aws.peer]
    }
  }
}

variable "hub" { type = object({
  region            = string
  vpc_id            = string
  vpc_cidr          = string
  route_table_id    = string
  nodes_sg_id       = string
  server_private_ip = string
}) }
variable "spoke" { type = object({
  region            = string
  vpc_id            = string
  vpc_cidr          = string
  route_table_id    = string
  nodes_sg_id       = string
  server_private_ip = string
}) }

resource "aws_vpc_peering_connection" "regional" {
  vpc_id      = var.hub.vpc_id
  peer_vpc_id = var.spoke.vpc_id
  peer_region = var.spoke.region
  auto_accept = false
  tags        = { Project = "NT548", Environment = "mvp" }

  lifecycle {
    precondition {
      condition     = var.hub.region == "ap-southeast-1" && contains(["ap-south-1", "ap-northeast-1"], var.spoke.region) && var.hub.vpc_cidr != var.spoke.vpc_cidr
      error_message = "Peering must connect Singapore to an approved distinct regional VPC."
    }
  }
}

resource "aws_vpc_peering_connection_accepter" "regional" {
  provider                  = aws.peer
  vpc_peering_connection_id = aws_vpc_peering_connection.regional.id
  auto_accept               = true
  tags                      = { Project = "NT548", Environment = "mvp" }
}

resource "aws_route" "hub_to_spoke" {
  route_table_id            = var.hub.route_table_id
  destination_cidr_block    = var.spoke.vpc_cidr
  vpc_peering_connection_id = aws_vpc_peering_connection_accepter.regional.id
}

resource "aws_route" "spoke_to_hub" {
  provider                  = aws.peer
  route_table_id            = var.spoke.route_table_id
  destination_cidr_block    = var.hub.vpc_cidr
  vpc_peering_connection_id = aws_vpc_peering_connection_accepter.regional.id
}

resource "aws_vpc_security_group_ingress_rule" "from_management" {
  for_each          = toset(["6443", "9443"])
  provider          = aws.peer
  security_group_id = var.spoke.nodes_sg_id
  cidr_ipv4         = "${var.hub.server_private_ip}/32"
  ip_protocol       = "tcp"
  from_port         = tonumber(each.key)
  to_port           = tonumber(each.key)
}

moved {
  from = aws_vpc_security_group_ingress_rule.from_management
  to   = aws_vpc_security_group_ingress_rule.from_management["6443"]
}

resource "aws_vpc_security_group_egress_rule" "to_regional_api" {
  for_each          = toset(["6443", "9443"])
  security_group_id = var.hub.nodes_sg_id
  cidr_ipv4         = "${var.spoke.server_private_ip}/32"
  ip_protocol       = "tcp"
  from_port         = tonumber(each.key)
  to_port           = tonumber(each.key)
}

moved {
  from = aws_vpc_security_group_egress_rule.to_regional_api
  to   = aws_vpc_security_group_egress_rule.to_regional_api["6443"]
}

