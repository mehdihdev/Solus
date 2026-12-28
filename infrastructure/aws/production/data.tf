resource "aws_db_subnet_group" "main" {
  name       = local.name
  subnet_ids = [for subnet in aws_subnet.private : subnet.id]
}

resource "aws_db_parameter_group" "main" {
  name   = "${local.name}-postgres16"
  family = "postgres16"

  parameter {
    name  = "rds.force_ssl"
    value = "1"
    # Already the Postgres 16 default, so AWS records it this way; anything else shows as a change forever.
    apply_method = "pending-reboot"
  }
}

# Declared before the database, which would otherwise create it with no expiry.
resource "aws_cloudwatch_log_group" "database" {
  name              = "/aws/rds/instance/${local.name}/postgresql"
  retention_in_days = 30
}

resource "aws_db_instance" "main" {
  depends_on = [aws_cloudwatch_log_group.database]

  identifier     = local.name
  engine         = "postgres"
  engine_version = "16"
  instance_class = "db.t4g.medium"
  multi_az       = true

  db_name             = "solus"
  username            = "solus"
  password_wo         = ephemeral.random_password.database.result
  password_wo_version = var.credentials_version

  storage_type          = "gp3"
  allocated_storage     = 50
  max_allocated_storage = 200
  storage_encrypted     = true

  db_subnet_group_name   = aws_db_subnet_group.main.name
  parameter_group_name   = aws_db_parameter_group.main.name
  vpc_security_group_ids = [aws_security_group.main["database"].id]
  publicly_accessible    = false

  backup_retention_period   = 14
  backup_window             = "07:00-08:00"
  maintenance_window        = "sun:08:30-sun:09:30"
  copy_tags_to_snapshot     = true
  deletion_protection       = true
  skip_final_snapshot       = false
  final_snapshot_identifier = "${local.name}-final"

  auto_minor_version_upgrade      = true
  enabled_cloudwatch_logs_exports = ["postgresql"]

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_elasticache_subnet_group" "main" {
  name       = local.name
  subnet_ids = [for subnet in aws_subnet.private : subnet.id]
}

resource "aws_elasticache_parameter_group" "main" {
  name   = "${local.name}-valkey8"
  family = "valkey8"

  parameter {
    name  = "maxmemory-policy"
    value = "noeviction"
  }
}

resource "aws_elasticache_replication_group" "main" {
  replication_group_id = local.name
  description          = "Job queue, live channels, quotas and CAD index"
  engine               = "valkey"
  engine_version       = "8.0"
  node_type            = "cache.t4g.small"
  num_cache_clusters   = 1
  parameter_group_name = aws_elasticache_parameter_group.main.name

  transit_encryption_enabled = true
  at_rest_encryption_enabled = true
  auth_token_wo              = ephemeral.random_password.redis.result
  auth_token_wo_version      = var.credentials_version

  subnet_group_name        = aws_elasticache_subnet_group.main.name
  security_group_ids       = [aws_security_group.main["redis"].id]
  snapshot_retention_limit = 3
  maintenance_window       = "sun:09:30-sun:10:30"
}
