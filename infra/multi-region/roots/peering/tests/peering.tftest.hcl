mock_provider "aws" {}
mock_provider "aws" {
  alias = "mumbai"
}
mock_provider "aws" {
  alias = "tokyo"
}

variables {
  singapore = {
    region            = "ap-southeast-1"
    vpc_id            = "vpc-00000000000000001"
    vpc_cidr          = "10.64.16.0/20"
    route_table_id    = "rtb-00000000000000001"
    nodes_sg_id       = "sg-00000000000000001"
    server_private_ip = "10.64.16.10"
  }
  mumbai = {
    region            = "ap-south-1"
    vpc_id            = "vpc-00000000000000002"
    vpc_cidr          = "10.64.32.0/20"
    route_table_id    = "rtb-00000000000000002"
    nodes_sg_id       = "sg-00000000000000002"
    server_private_ip = "10.64.32.10"
  }
  tokyo = {
    region            = "ap-northeast-1"
    vpc_id            = "vpc-00000000000000003"
    vpc_cidr          = "10.64.48.0/20"
    route_table_id    = "rtb-00000000000000003"
    nodes_sg_id       = "sg-00000000000000003"
    server_private_ip = "10.64.48.10"
  }
}

run "two_explicit_hub_spoke_peers" {
  command = plan
}

run "reject_swapped_attachment" {
  command = plan
  variables {
    mumbai = var.tokyo
  }
  expect_failures = [var.mumbai]
}

