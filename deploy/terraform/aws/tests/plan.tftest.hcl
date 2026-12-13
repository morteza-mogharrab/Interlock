# Plans (and once, applies) the whole module against mocked providers: no AWS account or credentials needed.
# Run with `terraform test` (CI does). It proves the expressions evaluate and checks the
# security properties that matter most, not that AWS accepts every argument.

mock_provider "aws" {
  mock_data "aws_availability_zones" {
    defaults = { names = ["ca-central-1a", "ca-central-1b", "ca-central-1d"] }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
  # Realistic ARNs, for the one mocked apply below.
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::111122223333:role/mock" }
  }
  mock_resource "aws_lb" {
    defaults = { arn = "arn:aws:elasticloadbalancing:ca-central-1:111122223333:loadbalancer/app/mock/0123456789abcdef", dns_name = "mock.ca-central-1.elb.amazonaws.com" }
  }
  mock_resource "aws_lb_target_group" {
    defaults = { arn = "arn:aws:elasticloadbalancing:ca-central-1:111122223333:targetgroup/mock/0123456789abcdef" }
  }
  mock_resource "aws_db_instance" {
    defaults = { master_user_secret = [{ secret_arn = "arn:aws:secretsmanager:ca-central-1:111122223333:secret:rds-mock", kms_key_id = "", secret_status = "active" }] }
  }
  mock_resource "aws_lb_listener" {
    defaults = { arn = "arn:aws:elasticloadbalancing:ca-central-1:111122223333:listener/app/mock/0123456789abcdef/0123456789abcdef" }
  }
  mock_resource "aws_secretsmanager_secret" {
    defaults = { arn = "arn:aws:secretsmanager:ca-central-1:111122223333:secret:mock" }
  }
  mock_resource "aws_kms_key" {
    defaults = { arn = "arn:aws:kms:ca-central-1:111122223333:key/00000000-0000-0000-0000-000000000000" }
  }
  mock_resource "aws_ecs_cluster" {
    defaults = { arn = "arn:aws:ecs:ca-central-1:111122223333:cluster/mock" }
  }
  mock_resource "aws_ecs_task_definition" {
    defaults = { arn = "arn:aws:ecs:ca-central-1:111122223333:task-definition/mock:1", arn_without_revision = "arn:aws:ecs:ca-central-1:111122223333:task-definition/mock" }
  }
  mock_resource "aws_s3_bucket" {
    defaults = { arn = "arn:aws:s3:::mock-anchors" }
  }
  mock_resource "aws_cloudwatch_log_group" {
    defaults = { arn = "arn:aws:logs:ca-central-1:111122223333:log-group:mock" }
  }
  mock_resource "aws_service_discovery_service" {
    defaults = { arn = "arn:aws:servicediscovery:ca-central-1:111122223333:service/srv-mock" }
  }
  mock_resource "aws_acm_certificate" {
    defaults = { arn = "arn:aws:acm:ca-central-1:111122223333:certificate/mock" }
  }
}

mock_provider "random" {}

variables {
  region          = "ca-central-1"
  trial_mode      = true
  admin_email     = "admin@example.com"
  certificate_arn = ""
  workloads       = true
}

run "trial_plan" {
  command = plan

  assert {
    condition     = aws_s3_bucket_object_lock_configuration.anchors.rule[0].default_retention[0].mode == "COMPLIANCE"
    error_message = "Audit anchors must be written under S3 Object Lock in compliance mode."
  }

  assert {
    condition     = aws_kms_key.signing.customer_master_key_spec == "RSA_2048" && aws_kms_key.signing.key_usage == "SIGN_VERIFY"
    error_message = "Run tokens must be signed by an RSA KMS key that never leaves KMS."
  }

  assert {
    condition     = aws_db_instance.main.publicly_accessible == false && aws_db_instance.main.storage_encrypted
    error_message = "The database must be private and encrypted."
  }

}

run "agents_and_tools_are_fenced" {
  # A mocked apply (nothing reaches AWS) so security group ids are known.
  command = apply

  assert {
    condition     = aws_ecs_service.svc["worker"].network_configuration[0].security_groups == toset([aws_security_group.agents.id])
    error_message = "The worker must run in the agents security group."
  }

  assert {
    condition     = alltrue([for r in aws_security_group.db.ingress : !contains(r.security_groups, aws_security_group.tools.id) && !contains(r.security_groups, aws_security_group.agents.id)])
    error_message = "Neither tool servers nor the worker may reach the database."
  }

  assert {
    condition     = alltrue([for e in aws_security_group.tools.egress : e.from_port == 443 && length(coalesce(e.cidr_blocks, [])) == 0])
    error_message = "Tool servers may talk only to the VPC endpoints."
  }
}

run "workloads_are_registered_not_seeded" {
  command = plan

  assert {
    condition     = contains(keys(aws_ecs_service.svc), "tool-bids") && contains(keys(aws_ecs_service.svc), "tool-repo")
    error_message = "workloads = true must run the bids and repo tool servers."
  }

  assert {
    condition     = !strcontains(local.seed_tool_servers, "bids") && !strcontains(local.seed_tool_servers, "repo")
    error_message = "Workload tool servers are registered by interlock-admin apply, never seeded by the runtime."
  }
}

run "production_needs_oidc" {
  command = plan

  variables {
    trial_mode = false
  }

  expect_failures = [var.oidc_issuer]
}

run "production_plan" {
  command = plan

  variables {
    trial_mode         = false
    oidc_issuer        = "https://login.example.com/tenant/v2.0"
    oidc_jwks_url      = "https://login.example.com/tenant/discovery/v2.0/keys"
    model_provider     = "anthropic"
    anthropic_api_key  = "test-not-a-key"
    temporal_address   = "interlock.a1b2c.tmprl.cloud:7233"
    temporal_namespace = "interlock.a1b2c"
    temporal_api_key   = "test-not-a-key"
    certificate_arn    = "arn:aws:acm:ca-central-1:111122223333:certificate/00000000-0000-0000-0000-000000000000"
    public_hostname    = "interlock.example.com"
    db_multi_az        = true
    workloads          = false
  }

  assert {
    condition     = length(aws_lb_listener.https) == 1
    error_message = "A certificate must turn on the HTTPS listener."
  }

  assert {
    condition     = !contains(keys(aws_ecs_service.svc), "temporal")
    error_message = "With Temporal Cloud configured, no self-hosted Temporal service should be created."
  }

  assert {
    condition     = length(output.workload_tool_urls) == 0
    error_message = "Workload tool servers are opt-in."
  }
}
