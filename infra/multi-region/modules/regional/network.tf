locals {
  config = var.region_config
  stable_tags = {
    Project     = "NT548"
    Environment = "mvp"
    Region      = local.config.region
    Cluster     = local.config.cluster
  }
}

resource "aws_vpc" "regional" {
  cidr_block           = local.config.vpc
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = local.stable_tags
}

resource "aws_subnet" "public" {
  vpc_id                  = aws_vpc.regional.id
  cidr_block              = local.config.subnet
  availability_zone       = var.availability_zone
  map_public_ip_on_launch = false
  tags                    = local.stable_tags
}

resource "aws_internet_gateway" "regional" {
  vpc_id = aws_vpc.regional.id
  tags   = local.stable_tags
}

resource "aws_route_table" "regional" {
  vpc_id = aws_vpc.regional.id
  tags   = local.stable_tags
}

resource "aws_route" "internet" {
  route_table_id         = aws_route_table.regional.id
  destination_cidr_block = "0.0.0.0/0"
  gateway_id             = aws_internet_gateway.regional.id
}

resource "aws_route_table_association" "public" {
  subnet_id      = aws_subnet.public.id
  route_table_id = aws_route_table.regional.id
}

resource "aws_security_group" "nodes" {
  name        = "nt548-${local.config.cluster}-nodes"
  description = "k3s internal traffic and HTTPS egress"
  vpc_id      = aws_vpc.regional.id
  tags        = local.stable_tags
}

resource "aws_vpc_security_group_ingress_rule" "nodes_tcp" {
  for_each                     = toset(["6443", "10250"])
  security_group_id            = aws_security_group.nodes.id
  referenced_security_group_id = aws_security_group.nodes.id
  ip_protocol                  = "tcp"
  from_port                    = tonumber(each.key)
  to_port                      = tonumber(each.key)
}

resource "aws_vpc_security_group_ingress_rule" "flannel" {
  security_group_id            = aws_security_group.nodes.id
  referenced_security_group_id = aws_security_group.nodes.id
  ip_protocol                  = "udp"
  from_port                    = 8472
  to_port                      = 8472
}

resource "aws_vpc_security_group_egress_rule" "local_nodes" {
  security_group_id = aws_security_group.nodes.id
  cidr_ipv4         = local.config.vpc
  ip_protocol       = "-1"
}

resource "aws_vpc_security_group_egress_rule" "https" {
  security_group_id = aws_security_group.nodes.id
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}

resource "aws_security_group" "edge" {
  name        = "nt548-${local.config.cluster}-edge"
  description = "Public HTTPS on the regional server"
  vpc_id      = aws_vpc.regional.id
  tags        = local.stable_tags
}

resource "aws_vpc_security_group_ingress_rule" "edge_https" {
  security_group_id = aws_security_group.edge.id
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}

