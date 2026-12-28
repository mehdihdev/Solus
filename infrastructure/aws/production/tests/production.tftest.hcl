# Offline checks: the AWS provider is mocked, so this needs no account and creates nothing.
#   cd infrastructure/aws/production && tofu init -backend=false && tofu test

mock_provider "aws" {
  mock_data "aws_availability_zones" {
    defaults = { names = ["us-east-1a", "us-east-1b", "us-east-1c"] }
  }
  # The provider checks the shape of ARNs even when mocked.
  mock_resource "aws_sns_topic" {
    defaults = { arn = "arn:aws:sns:us-east-1:090618480275:mock" }
  }
  mock_resource "aws_lb" {
    defaults = { arn = "arn:aws:elasticloadbalancing:us-east-1:090618480275:loadbalancer/app/mock/0123456789abcdef" }
  }
  mock_resource "aws_lb_target_group" {
    defaults = { arn = "arn:aws:elasticloadbalancing:us-east-1:090618480275:targetgroup/mock/0123456789abcdef" }
  }
  mock_resource "aws_acm_certificate" {
    defaults = { arn = "arn:aws:acm:us-east-1:090618480275:certificate/mock" }
  }
  mock_resource "aws_wafv2_web_acl" {
    defaults = { arn = "arn:aws:wafv2:us-east-1:090618480275:regional/webacl/mock/mock" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::090618480275:role/mock" }
  }
  mock_resource "aws_secretsmanager_secret" {
    defaults = { arn = "arn:aws:secretsmanager:us-east-1:090618480275:secret:mock" }
  }
  mock_resource "aws_ecr_repository" {
    defaults = { arn = "arn:aws:ecr:us-east-1:090618480275:repository/mock" }
  }
  mock_resource "aws_ecs_task_definition" {
    defaults = { arn = "arn:aws:ecs:us-east-1:090618480275:task-definition/mock:1" }
  }
  mock_resource "aws_cloudwatch_log_group" {
    defaults = { arn = "arn:aws:logs:us-east-1:090618480275:log-group:mock" }
  }
}

variables {
  alarm_email = "alerts@example.com"
}

run "foundation_without_an_image" {
  command = plan

  assert {
    condition     = length(aws_ecs_service.api) == 0 && length(aws_ecs_service.worker) == 0
    error_message = "No service may start before an image, a certificate and the secrets exist."
  }
  assert {
    condition     = length(aws_lb_listener.https) == 0
    error_message = "The HTTPS listener needs an issued certificate, so it waits for the second stage."
  }
  assert {
    condition     = !aws_db_instance.main.publicly_accessible && aws_db_instance.main.storage_encrypted && aws_db_instance.main.deletion_protection && aws_db_instance.main.multi_az
    error_message = "The database must be private, encrypted, protected from deletion and Multi-AZ."
  }
  assert {
    condition     = aws_db_instance.main.backup_retention_period == 14 && !aws_db_instance.main.skip_final_snapshot
    error_message = "The database keeps 14 days of backups and a final snapshot."
  }
  assert {
    condition     = one([for p in aws_db_parameter_group.main.parameter : p.value if p.name == "rds.force_ssl"]) == "1"
    error_message = "The database must refuse connections without TLS."
  }
  assert {
    condition     = one([for p in aws_elasticache_parameter_group.main.parameter : p.value if p.name == "maxmemory-policy"]) == "noeviction"
    error_message = "Redis holds the job queue and the CAD index: it must never evict."
  }
  assert {
    condition     = aws_elasticache_replication_group.main.transit_encryption_enabled && aws_elasticache_replication_group.main.at_rest_encryption_enabled && aws_elasticache_replication_group.main.num_cache_clusters == 1
    error_message = "Redis is encrypted, and cluster mode stays off (ADR-037 uses PSUBSCRIBE)."
  }
  assert {
    condition     = aws_lb.main.idle_timeout == 300
    error_message = "SOL turns stream for longer than the 60 second default."
  }
  assert {
    condition = alltrue([
      for b in aws_s3_bucket_public_access_block.private :
      b.block_public_acls && b.block_public_policy && b.ignore_public_acls && b.restrict_public_buckets
    ]) && length(aws_s3_bucket_public_access_block.private) == length(aws_s3_bucket.private)
    error_message = "Every bucket blocks all public access."
  }
  assert {
    condition     = aws_ecr_repository.api.image_tag_mutability == "IMMUTABLE"
    error_message = "A deployed tag must always mean the same image."
  }
}

run "only_the_load_balancer_faces_the_internet" {
  command = plan

  assert {
    condition     = toset([for r in aws_vpc_security_group_ingress_rule.alb_public : r.from_port]) == toset([80, 443])
    error_message = "The load balancer opens 80 and 443 only."
  }
  assert {
    condition = alltrue([
      for r in concat(
        [aws_vpc_security_group_ingress_rule.api_from_alb],
        values(aws_vpc_security_group_ingress_rule.database),
        values(aws_vpc_security_group_ingress_rule.redis),
      ) : r.cidr_ipv4 == null && r.cidr_ipv6 == null
    ])
    error_message = "Tasks, database and Redis accept traffic from security groups, never address ranges."
  }
}

run "services" {
  command = plan

  variables {
    image_tag    = "0123abcd"
    supabase_url = "https://example.supabase.co"
  }

  assert {
    condition     = aws_ecs_service.api[0].desired_count == 1
    error_message = "Bridge and bench sessions live in process memory: exactly one API task."
  }
  assert {
    condition     = aws_ecs_service.api[0].health_check_grace_period_seconds >= 600
    error_message = "The first boot runs every migration and the corpus before it serves."
  }
  assert {
    condition     = local.worker_container.entryPoint == ["/app/.venv/bin/arq"] && local.worker_container.command == ["solus_api.worker_main.WorkerSettings"]
    error_message = "Without its own entry point the worker would start a second API."
  }
  assert {
    condition     = local.environment["SOLUS_APP_ENV"] == "production"
    error_message = "Safety checks in the API key on this exact value."
  }
  assert {
    condition     = length(setintersection(keys(local.environment), keys(local.secret_names))) == 0
    error_message = "A secret must never appear as a plain environment value."
  }
  assert {
    condition     = local.api_container.secrets == local.worker_container.secrets
    error_message = "The API and the worker must share every secret, the vote salt above all."
  }
}

run "optional_secrets_are_injected_only_when_enabled" {
  command = plan

  variables {
    image_tag        = "0123abcd"
    supabase_url     = "https://example.supabase.co"
    optional_secrets = ["SOLUS_SENTRY_DSN"]
  }

  assert {
    condition     = contains(local.injected_secrets, "SOLUS_SENTRY_DSN") && !contains(local.injected_secrets, "SOLUS_GITHUB_CLIENT_SECRET")
    error_message = "ECS refuses to start a task whose secret has no value yet."
  }
}

run "refuses_a_mutable_tag" {
  command = plan
  variables {
    image_tag    = "latest"
    supabase_url = "https://example.supabase.co"
  }
  expect_failures = [var.image_tag]
}

run "refuses_services_without_supabase" {
  command = plan
  variables {
    image_tag    = "0123abcd"
    supabase_url = "" # set explicitly: tests also read production.auto.tfvars
  }
  expect_failures = [aws_ecs_task_definition.api]
}

run "no_firewall_rule_blocks_on_a_request_body" {
  command = plan

  assert {
    condition = alltrue(flatten([
      for r in aws_wafv2_web_acl.api.rule : [
        for g in r.statement[0].managed_rule_group_statement :
        length(r.override_action[0].count) == 1 || (
          g.name == "AWSManagedRulesKnownBadInputsRuleSet"
          ? toset(g.rule_action_override[*].name) == toset(["JavaDeserializationRCE_BODY", "Log4JRCE_BODY", "ReactJSRCE_BODY"])
          : g.name == "AWSManagedRulesAmazonIpReputationList"
        )
      ]
    ]))
    error_message = "Customers' source code and webhook bodies would be refused."
  }
}

run "refuses_a_secret_as_a_plain_setting" {
  command = plan
  variables {
    extra_environment = { SOLUS_REDIS_URL = "rediss://example" }
  }
  expect_failures = [var.extra_environment]
}

run "refuses_a_localhost_oauth_return" {
  command = plan
  variables {
    oauth_redirect_app = "http://localhost:5173/#/onboarding"
  }
  expect_failures = [var.oauth_redirect_app]
}
