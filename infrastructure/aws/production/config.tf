# What the containers are told. Names are checked against the API's own settings by
# infrastructure/ci/tests/test_production_config.py.

locals {
  account_id = "090618480275"
  region     = "us-east-1"
  name       = "solus-prod"
  domain     = "api.solusforge.com"
  vpc_cidr   = "10.40.0.0/16"
  deploy     = var.image_tag != null
  mail_from  = "verify@solusforge.com"

  environment = merge(var.extra_environment, {
    SOLUS_APP_ENV                       = "production"
    SOLUS_AWS_REGION                    = local.region
    SOLUS_BUILD_SHA                     = coalesce(var.image_tag, "none")
    SOLUS_PUBLIC_API_BASE_URL           = "https://${local.domain}"
    SOLUS_SUPABASE_URL                  = var.supabase_url
    SOLUS_CORS_ORIGINS                  = join(",", var.cors_origins)
    SOLUS_ARTIFACT_S3_BUCKET            = aws_s3_bucket.private["artifacts"].bucket
    SOLUS_CAD_STORE_S3_BUCKET           = aws_s3_bucket.private["cad-store"].bucket
    SOLUS_OAUTH_REDIRECT_APP            = var.oauth_redirect_app
    SOLUS_ACADEMIC_EMAIL_SENDER         = "Solus <${local.mail_from}>"
    SOLUS_STRIPE_PLAN_PRICES            = jsonencode(var.stripe_plan_prices)
    SOLUS_STRIPE_PACK_CREDITS           = jsonencode(var.stripe_pack_credits)
    SOLUS_STRIPE_PACK_USD               = jsonencode(var.stripe_pack_usd)
    SOLUS_STRIPE_TRIAL_DAYS             = tostring(var.stripe_trial_days)
    SOLUS_STAFF_USER_IDS                = join(",", var.staff_user_ids)
    SOLUS_MIGRATE_TIMEOUT_SECONDS       = "600"
    SOLUS_CORPUS_INGEST_TIMEOUT_SECONDS = "300"
    # uvicorn trusts X-Forwarded-For from the load balancer only, so rate limits see real clients.
    FORWARDED_ALLOW_IPS = local.vpc_cidr
    }, var.first_party_publisher_id == "" ? {} : {
    SOLUS_FIRST_PARTY_PUBLISHER_ID = var.first_party_publisher_id
  })

  # Setting name -> secret name under solus-prod/boot/. The runtime store (solus/connectors/*) is
  # separate, so the running API cannot read these through its own role.
  generated_secret_names = {
    SOLUS_DATABASE_URL     = "database-url"
    SOLUS_REDIS_URL        = "redis-url"
    SOLUS_TOOLKB_VOTE_SALT = "toolkb-vote-salt"
  }
  human_secret_names = {
    SOLUS_SUPABASE_JWT_SECRET       = "supabase-jwt-secret"
    SOLUS_SUPABASE_SERVICE_ROLE_KEY = "supabase-service-role-key"
    SOLUS_STRIPE_WEBHOOK_SECRET     = "stripe-webhook-secret"
  }
  optional_secret_map = {
    SOLUS_SENTRY_DSN                = "sentry-dsn"
    SOLUS_GITHUB_CLIENT_SECRET      = "github-client-secret"
    SOLUS_GITLAB_CLIENT_SECRET      = "gitlab-client-secret"
    SOLUS_ONSHAPE_CLIENT_SECRET     = "onshape-client-secret"
    SOLUS_GITHUB_APP_CLIENT_SECRET  = "github-app-client-secret"
    SOLUS_GITHUB_APP_PRIVATE_KEY    = "github-app-private-key"
    SOLUS_GITHUB_APP_WEBHOOK_SECRET = "github-app-webhook-secret"
  }
  optional_secret_names = keys(local.optional_secret_map)
  secret_names          = merge(local.generated_secret_names, local.human_secret_names, local.optional_secret_map)

  injected_secrets = concat(
    keys(local.generated_secret_names),
    keys(local.human_secret_names),
    sort(tolist(var.optional_secrets)),
  )
}
