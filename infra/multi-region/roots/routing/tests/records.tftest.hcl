mock_provider "aws" {}

variables {
  zone_id = "ZOFFLINEFIXTURE"
  regional_edges = {
    singapore = { hostname = "sg.example.invalid", ipv4 = "192.0.2.10" }
    mumbai    = { hostname = "in.example.invalid", ipv4 = "192.0.2.11" }
    tokyo     = { hostname = "jp.example.invalid", ipv4 = "192.0.2.12" }
  }
}

run "three_regional_records_and_checks" {
  command = plan
  assert {
    condition     = length(aws_route53_health_check.regional) == 3 && length(aws_route53_record.regional) == 3
    error_message = "Three approved regional checks and records are required."
  }
  assert {
    condition     = alltrue([for check in aws_route53_health_check.regional : check.type == "HTTPS" && check.enable_sni && check.resource_path == "/readyz"])
    error_message = "Every check must verify regional HTTPS readiness using SNI."
  }
}

run "refuse_incomplete_edge_set" {
  command = plan
  variables {
    regional_edges = { singapore = var.regional_edges["singapore"] }
  }
  expect_failures = [var.regional_edges]
}

