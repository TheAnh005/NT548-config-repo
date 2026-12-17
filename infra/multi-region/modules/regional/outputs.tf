locals {
  managed_workers = merge({ (local.config.base_worker) = aws_instance.baseline_worker }, aws_instance.worker)
}

output "regional_inventory" {
  value = {
    schema_version  = 1
    aws_region      = local.config.region
    cluster_id      = local.config.cluster
    architecture    = "amd64"
    worker_type     = local.config.worker_type
    worker_vcpu     = 2
    worker_floor    = 1
    worker_selector = { "platform.nt548/pool" = local.config.cluster }
    pod_cidr        = local.config.pods
    service_cidr    = local.config.services
    ingress_ipv4    = aws_eip.server.public_ip
    nodes = merge({
      (local.server_key) = {
        instance_id       = aws_instance.server.id
        instance_type     = aws_instance.server.instance_type
        private_ip        = aws_instance.server.private_ip
        availability_zone = aws_instance.server.availability_zone
        role              = "server"
        protected         = true
      }
      }, {
      for key, instance in local.managed_workers : key => {
        instance_id       = instance.id
        instance_type     = instance.instance_type
        private_ip        = instance.private_ip
        availability_zone = instance.availability_zone
        role              = "worker"
        protected         = key == local.config.base_worker
      }
    })
  }
}

output "peering_attachment" {
  value = {
    region            = local.config.region
    vpc_id            = aws_vpc.regional.id
    vpc_cidr          = local.config.vpc
    route_table_id    = aws_route_table.regional.id
    nodes_sg_id       = aws_security_group.nodes.id
    server_private_ip = aws_instance.server.private_ip
  }
}

