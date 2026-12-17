mock_provider "aws" {}

variables {
  region_config     = jsondecode(file("../../regions.json"))["ap-southeast-1"]
  availability_zone = "ap-southeast-1a"
  instance_profile  = "offline-ssm-profile"
  capacity = {
    quota_vcpu    = 16
    other_vcpu    = 0
    reserved_vcpu = 0
    checked_at    = timeadd(timestamp(), "-1m")
    valid_until   = timeadd(timestamp(), "10m")
  }
  approval = {
    id                       = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    valid_until              = timeadd(timestamp(), "8m")
    current_extra_workers    = []
    total_microusd           = 100
    incremental_microusd     = 0
    total_cap_microusd       = 200
    incremental_cap_microusd = 100
  }
}

run "singapore_baseline" {
  command = plan

  assert {
    condition     = length(aws_instance.worker) == 0 && aws_instance.server.instance_type == "t3.large" && aws_instance.baseline_worker.instance_type == "t3.medium"
    error_message = "Expected fixed Singapore baseline."
  }
  assert {
    condition     = aws_instance.server.disable_api_termination && aws_instance.baseline_worker.disable_api_termination && !aws_instance.server.associate_public_ip_address
    error_message = "Expected protected fixed identities and EIP managed separately."
  }
  assert {
    condition     = aws_vpc_security_group_ingress_rule.edge_https.from_port == 443 && aws_vpc_security_group_ingress_rule.nodes_tcp["6443"].cidr_ipv4 == null
    error_message = "Expected HTTPS edge and internal-only Kubernetes API."
  }
}
run "mumbai_baseline" {
  command = plan
  variables {
    region_config     = jsondecode(file("../../regions.json"))["ap-south-1"]
    availability_zone = "ap-south-1a"
    capacity          = merge(var.capacity, { quota_vcpu = 5 })

  }
  assert {
    condition     = aws_instance.server.instance_type == "t3.medium" && length(aws_instance.worker) == 0
    error_message = "Expected fixed Mumbai baseline."
  }
}
run "tokyo_baseline" {
  command = plan
  variables {
    region_config     = jsondecode(file("../../regions.json"))["ap-northeast-1"]
    availability_zone = "ap-northeast-1a"
    capacity          = merge(var.capacity, { quota_vcpu = 5 })

  }
  assert {
    condition     = aws_instance.server.instance_type == "t3.medium" && length(aws_instance.worker) == 0
    error_message = "Expected fixed Tokyo baseline."
  }
}
run "singapore_add" {
  command = plan
  variables {
    region_config     = jsondecode(file("../../regions.json"))["ap-southeast-1"]
    availability_zone = "ap-southeast-1a"
    capacity          = merge(var.capacity, { quota_vcpu = 16 })
    extra_workers     = ["singapore-worker-02"]
    approval          = merge(var.approval, { add = "singapore-worker-02" })
  }
  assert {
    condition     = length(aws_instance.worker) == 1 && contains(keys(aws_instance.worker), "singapore-worker-02") && aws_instance.baseline_worker.tags.WorkerKey == "singapore-worker-01"
    error_message = "Expected one stable Singapore worker addition."
  }
}
run "singapore_return_to_baseline" {
  command = plan
  variables {
    region_config     = jsondecode(file("../../regions.json"))["ap-southeast-1"]
    availability_zone = "ap-southeast-1a"
    capacity          = merge(var.capacity, { quota_vcpu = 16 })
    approval = merge(var.approval, {
      current_extra_workers = ["singapore-worker-02"]
      remove                = "singapore-worker-02"
      drained_instance_id   = "i-0123456789abcdef0"
    })
  }
  assert {
    condition     = length(aws_instance.worker) == 0 && aws_instance.baseline_worker.disable_api_termination
    error_message = "Expected one remaining protected worker."
  }
}
run "mumbai_quota_guard" {
  command = plan
  variables {
    region_config     = jsondecode(file("../../regions.json"))["ap-south-1"]
    availability_zone = "ap-south-1a"
    capacity          = merge(var.capacity, { quota_vcpu = 5 })
    extra_workers     = ["mumbai-worker-02"]
    approval          = merge(var.approval, { add = "mumbai-worker-02" })
  }
  expect_failures = [aws_instance.server]
}
run "tokyo_quota_guard" {
  command = plan
  variables {
    region_config     = jsondecode(file("../../regions.json"))["ap-northeast-1"]
    availability_zone = "ap-northeast-1a"
    capacity          = merge(var.capacity, { quota_vcpu = 5 })
    extra_workers     = ["tokyo-worker-02"]
    approval          = merge(var.approval, { add = "tokyo-worker-02" })
  }
  expect_failures = [aws_instance.server]
}
run "last_worker_guard" {
  command = plan
  variables {
    region_config     = jsondecode(file("../../regions.json"))["ap-southeast-1"]
    availability_zone = "ap-southeast-1a"
    capacity          = merge(var.capacity, { quota_vcpu = 16 })
    approval = merge(var.approval, {
      current_extra_workers = ["singapore-worker-01"]
      remove                = "singapore-worker-01"
      drained_instance_id   = "i-0123456789abcdef0"
    })
  }
  expect_failures = [aws_instance.server]
}
run "budget_guard" {
  command = plan
  variables {
    region_config     = jsondecode(file("../../regions.json"))["ap-southeast-1"]
    availability_zone = "ap-southeast-1a"
    capacity          = merge(var.capacity, { quota_vcpu = 16 })
    approval          = merge(var.approval, { total_microusd = 201 })
  }
  expect_failures = [aws_instance.server]
}
run "drain_guard" {
  command = plan
  variables {
    region_config     = jsondecode(file("../../regions.json"))["ap-southeast-1"]
    availability_zone = "ap-southeast-1a"
    capacity          = merge(var.capacity, { quota_vcpu = 16 })
    approval = merge(var.approval, {
      current_extra_workers = ["singapore-worker-02"]
      remove                = "singapore-worker-02"
    })
  }
  expect_failures = [aws_instance.server]
}
