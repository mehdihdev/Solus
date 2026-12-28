locals {
  trail_arn = "arn:aws:cloudtrail:${local.region}:${local.account_id}:trail/${local.name}"

  # missing = "breaching" where silence itself means the thing is down.
  alarms = merge({
    database-cpu = {
      namespace  = "AWS/RDS", metric = "CPUUtilization", stat = "Average", above = 80, missing = "missing"
      dimensions = { DBInstanceIdentifier = aws_db_instance.main.identifier }
    }
    redis-memory = {
      namespace  = "AWS/ElastiCache", metric = "DatabaseMemoryUsagePercentage", stat = "Maximum", above = 75, missing = "missing"
      dimensions = { CacheClusterId = "${aws_elasticache_replication_group.main.id}-001" }
    }
    }, local.deploy ? {
    api-errors = {
      namespace  = "AWS/ApplicationELB", metric = "HTTPCode_Target_5XX_Count", stat = "Sum", above = 10, missing = "notBreaching"
      dimensions = { LoadBalancer = aws_lb.main.arn_suffix }
    }
    api-cpu = {
      namespace  = "AWS/ECS", metric = "CPUUtilization", stat = "Average", above = 80, missing = "breaching"
      dimensions = { ClusterName = aws_ecs_cluster.main.name, ServiceName = "api" }
    }
    api-memory = {
      namespace  = "AWS/ECS", metric = "MemoryUtilization", stat = "Maximum", above = 80, missing = "breaching"
      dimensions = { ClusterName = aws_ecs_cluster.main.name, ServiceName = "api" }
    }
    worker-memory = {
      namespace  = "AWS/ECS", metric = "MemoryUtilization", stat = "Maximum", above = 80, missing = "breaching"
      dimensions = { ClusterName = aws_ecs_cluster.main.name, ServiceName = "worker" }
    }
  } : {})
}

resource "aws_sns_topic" "alarms" {
  name = "${local.name}-alarms"
}

resource "aws_sns_topic_subscription" "email" {
  count = var.alarm_email == null ? 0 : 1

  topic_arn = aws_sns_topic.alarms.arn
  protocol  = "email"
  endpoint  = var.alarm_email
}

resource "aws_cloudwatch_metric_alarm" "high" {
  for_each = local.alarms

  alarm_name          = "${local.name}-${each.key}"
  namespace           = each.value.namespace
  metric_name         = each.value.metric
  dimensions          = each.value.dimensions
  statistic           = each.value.stat
  comparison_operator = "GreaterThanThreshold"
  threshold           = each.value.above
  period              = 60
  evaluation_periods  = 5
  treat_missing_data  = each.value.missing
  alarm_actions       = [aws_sns_topic.alarms.arn]
  ok_actions          = [aws_sns_topic.alarms.arn]
}

resource "aws_cloudwatch_metric_alarm" "database_storage" {
  alarm_name          = "${local.name}-database-storage"
  namespace           = "AWS/RDS"
  metric_name         = "FreeStorageSpace"
  dimensions          = { DBInstanceIdentifier = aws_db_instance.main.identifier }
  statistic           = "Minimum"
  comparison_operator = "LessThanThreshold"
  threshold           = 10 * 1024 * 1024 * 1024
  period              = 300
  evaluation_periods  = 2
  alarm_actions       = [aws_sns_topic.alarms.arn]
}

resource "aws_cloudwatch_metric_alarm" "api_down" {
  count = local.deploy ? 1 : 0

  alarm_name  = "${local.name}-api-down"
  namespace   = "AWS/ApplicationELB"
  metric_name = "HealthyHostCount"
  dimensions = {
    LoadBalancer = aws_lb.main.arn_suffix
    TargetGroup  = aws_lb_target_group.api.arn_suffix
  }
  statistic           = "Minimum"
  comparison_operator = "LessThanThreshold"
  threshold           = 1
  period              = 60
  evaluation_periods  = 2
  treat_missing_data  = "breaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
  ok_actions          = [aws_sns_topic.alarms.arn]
}

resource "aws_cloudtrail" "main" {
  depends_on = [aws_s3_bucket_policy.private]

  name                       = local.name
  s3_bucket_name             = aws_s3_bucket.private["trail"].id
  is_multi_region_trail      = true
  enable_log_file_validation = true
}

resource "aws_guardduty_detector" "main" {
  enable = true
}
