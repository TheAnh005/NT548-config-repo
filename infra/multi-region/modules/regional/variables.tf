variable "availability_zone" {
  type = string
}

variable "instance_profile" {
  type = string
  validation {
    condition     = length(trimspace(var.instance_profile)) > 0
    error_message = "An approved SSM instance profile name is required."
  }
}

variable "capacity" {
  type = object({
    quota_vcpu    = number
    other_vcpu    = number
    reserved_vcpu = number
    checked_at    = string
    valid_until   = string
  })
  validation {
    condition     = alltrue([for v in [var.capacity.quota_vcpu, var.capacity.other_vcpu, var.capacity.reserved_vcpu] : v >= 0 && floor(v) == v]) && can(timecmp(var.capacity.checked_at, var.capacity.valid_until))
    error_message = "Quota facts require non-negative integer vCPU and RFC3339 timestamps."
  }
}

variable "approval" {
  type = object({
    id                       = string
    valid_until              = string
    current_extra_workers    = set(string)
    add                      = optional(string)
    remove                   = optional(string)
    drained_instance_id      = optional(string)
    total_microusd           = number
    incremental_microusd     = number
    total_cap_microusd       = number
    incremental_cap_microusd = number
  })
  validation {
    condition     = can(regex("^[0-9a-f]{64}$", var.approval.id)) && can(timecmp(var.approval.valid_until, var.approval.valid_until)) && alltrue([for v in [var.approval.total_microusd, var.approval.total_cap_microusd, var.approval.incremental_cap_microusd] : v >= 0 && floor(v) == v]) && floor(var.approval.incremental_microusd) == var.approval.incremental_microusd
    error_message = "Approval requires a digest, expiration and integral micro-USD forecast/caps."
  }
}

variable "extra_workers" {
  type    = set(string)
  default = []
}

variable "region_config" {
  type = object({
    region      = string
    cluster     = string
    ami         = string
    server_type = string
    worker_type = string
    server_disk = number
    worker_disk = number
    vpc         = string
    subnet      = string
    pods        = string
    services    = string
    base_worker = string
  })
}

