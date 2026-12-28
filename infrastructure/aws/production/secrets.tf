resource "aws_secretsmanager_secret" "boot" {
  for_each = local.secret_names

  name                    = "${local.name}/boot/${each.value}"
  description             = "Injected into the API and worker as ${each.key}"
  recovery_window_in_days = 30
}

# Ephemeral values and write-only arguments: the passwords go to RDS, Redis and Secrets Manager and
# are never written to the plan or the state.
ephemeral "random_password" "database" {
  length  = 40
  special = false
}

ephemeral "random_password" "redis" {
  length  = 64
  special = false
}

ephemeral "random_password" "vote_salt" {
  length  = 64
  special = false
}

resource "aws_secretsmanager_secret_version" "database_url" {
  secret_id                = aws_secretsmanager_secret.boot["SOLUS_DATABASE_URL"].id
  secret_string_wo         = "postgresql+asyncpg://${aws_db_instance.main.username}:${ephemeral.random_password.database.result}@${aws_db_instance.main.endpoint}/${aws_db_instance.main.db_name}?ssl=require"
  secret_string_wo_version = var.credentials_version
}

resource "aws_secretsmanager_secret_version" "redis_url" {
  secret_id                = aws_secretsmanager_secret.boot["SOLUS_REDIS_URL"].id
  secret_string_wo         = "rediss://:${ephemeral.random_password.redis.result}@${aws_elasticache_replication_group.main.primary_endpoint_address}:6379/0"
  secret_string_wo_version = var.credentials_version
}

# Fixed at version 1: a new salt would forget who has already voted (toolkb/sharing.py).
resource "aws_secretsmanager_secret_version" "vote_salt" {
  secret_id                = aws_secretsmanager_secret.boot["SOLUS_TOOLKB_VOTE_SALT"].id
  secret_string_wo         = ephemeral.random_password.vote_salt.result
  secret_string_wo_version = 1
}
