locals {
  current         = var.approval.current_extra_workers
  extra_prefix    = "^${local.config.cluster}-worker-(0[2-9]|[12][0-9]|3[0-2])$"
  additions       = setsubtract(var.extra_workers, local.current)
  removals        = setsubtract(local.current, var.extra_workers)
  approved_add    = var.approval.add == null ? toset([]) : toset([var.approval.add])
  approved_remove = var.approval.remove == null ? toset([]) : toset([var.approval.remove])
  server_key      = "${local.config.cluster}-server-01"
  ssm_bootstrap   = replace(file("${path.module}/ssm-bootstrap.sh"), "\r\n", "\n")
  # Two vCPU per baseline server and worker type, including the protected agent.
  required_vcpu = 4 + 2 * max(length(var.extra_workers), length(local.current))
}

resource "aws_instance" "server" {
  ami                         = local.config.ami
  instance_type               = local.config.server_type
  subnet_id                   = aws_subnet.public.id
  private_ip                  = cidrhost(local.config.subnet, 10)
  vpc_security_group_ids      = [aws_security_group.nodes.id, aws_security_group.edge.id]
  associate_public_ip_address = false
  iam_instance_profile        = var.instance_profile
  user_data                   = local.ssm_bootstrap
  disable_api_termination     = true
  tags                        = merge(local.stable_tags, { Name = local.server_key, Role = "server", WorkerKey = "" })
  volume_tags                 = local.stable_tags

  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }
  root_block_device {
    encrypted   = true
    volume_type = "gp3"
    volume_size = local.config.server_disk
  }
  credit_specification {
    cpu_credits = "standard"
  }
  lifecycle {
    prevent_destroy = true
    ignore_changes  = [associate_public_ip_address]

    precondition {
      condition     = startswith(var.availability_zone, local.config.region) && length(var.availability_zone) == length(local.config.region) + 1
      error_message = "An approved Availability Zone in the root region is required."
    }
    precondition {
      condition     = alltrue([for k in setunion(local.current, var.extra_workers) : can(regex(local.extra_prefix, k))]) && local.additions == local.approved_add && local.removals == local.approved_remove && length(local.additions) + length(local.removals) <= 1
      error_message = "Scale requires a single exact approved extra-worker action; baseline worker is protected."
    }
    precondition {
      condition     = length(local.removals) == 0 || can(regex("^i-[0-9a-f]{8,17}$", var.approval.drained_instance_id))
      error_message = "Scale-in requires a drained instance identity from the verified plan gate."
    }
    precondition {
      condition     = local.required_vcpu + var.capacity.other_vcpu + var.capacity.reserved_vcpu <= var.capacity.quota_vcpu
      error_message = "Regional Standard On-Demand vCPU quota does not permit this worker transition."
    }
    precondition {
      condition     = timecmp(var.capacity.checked_at, plantimestamp()) <= 0 && timecmp(plantimestamp(), var.capacity.valid_until) < 0 && timecmp(var.capacity.valid_until, timeadd(var.capacity.checked_at, "30m")) <= 0
      error_message = "Fresh regional quota evidence with at most 30 minutes validity is required."
    }
    precondition {
      condition     = timecmp(plantimestamp(), var.approval.valid_until) < 0 && var.approval.total_microusd <= var.approval.total_cap_microusd && var.approval.incremental_microusd <= var.approval.incremental_cap_microusd
      error_message = "Expired approval or proposed spend exceeds its total/incremental cap."
    }
  }
}

resource "aws_eip" "server" {
  domain     = "vpc"
  instance   = aws_instance.server.id
  tags       = local.stable_tags
  depends_on = [aws_internet_gateway.regional]
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_instance" "baseline_worker" {
  ami                         = local.config.ami
  instance_type               = local.config.worker_type
  subnet_id                   = aws_subnet.public.id
  vpc_security_group_ids      = [aws_security_group.nodes.id]
  associate_public_ip_address = true
  iam_instance_profile        = var.instance_profile
  user_data                   = local.ssm_bootstrap
  disable_api_termination     = true
  tags                        = merge(local.stable_tags, { Name = local.config.base_worker, Role = "worker", WorkerKey = local.config.base_worker })
  volume_tags                 = local.stable_tags

  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }
  root_block_device {
    encrypted   = true
    volume_type = "gp3"
    volume_size = local.config.worker_disk
  }
  credit_specification {
    cpu_credits = "standard"
  }
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_instance" "worker" {
  for_each                    = var.extra_workers
  ami                         = local.config.ami
  instance_type               = local.config.worker_type
  subnet_id                   = aws_subnet.public.id
  vpc_security_group_ids      = [aws_security_group.nodes.id]
  associate_public_ip_address = true
  iam_instance_profile        = var.instance_profile
  user_data                   = local.ssm_bootstrap
  disable_api_termination     = false
  tags                        = merge(local.stable_tags, { Name = each.key, Role = "worker", WorkerKey = each.key })
  volume_tags                 = local.stable_tags

  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }
  root_block_device {
    encrypted   = true
    volume_type = "gp3"
    volume_size = 20
  }
  credit_specification {
    cpu_credits = "standard"
  }
  depends_on = [aws_instance.server]
}

