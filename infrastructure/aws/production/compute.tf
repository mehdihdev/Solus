resource "aws_ecr_repository" "api" {
  name                 = "solus/api"
  image_tag_mutability = "IMMUTABLE"

  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_ecr_lifecycle_policy" "api" {
  repository = aws_ecr_repository.api.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Keep the last 30 images"
      selection    = { tagStatus = "any", countType = "imageCountMoreThan", countNumber = 30 }
      action       = { type = "expire" }
    }]
  })
}

resource "aws_ecs_cluster" "main" {
  name = local.name
}

resource "aws_cloudwatch_log_group" "tasks" {
  for_each = toset(["api", "worker"])

  name              = "/solus/prod/${each.key}"
  retention_in_days = 30
}

locals {
  base_container = {
    image     = "${aws_ecr_repository.api.repository_url}:${coalesce(var.image_tag, "none")}"
    essential = true
    secrets = [
      for name in local.injected_secrets : { name = name, valueFrom = aws_secretsmanager_secret.boot[name].arn }
    ]
    # In-flight SOL turns get the longest shutdown Fargate allows.
    stopTimeout = 120
  }

  api_container = merge(local.base_container, {
    name         = "api"
    portMappings = [{ containerPort = 8000, protocol = "tcp" }]
    environment  = [for name, value in local.environment : { name = name, value = value }]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.tasks["api"].name
        awslogs-region        = local.region
        awslogs-stream-prefix = "api"
      }
    }
  })

  # The image's own entry point starts the API and ignores a command, so the worker replaces it.
  # Never through `uv run`: the wrapper would keep the environment readable (SOLUSDEV-330).
  worker_container = merge(local.base_container, {
    name       = "worker"
    entryPoint = ["/app/.venv/bin/arq"]
    command    = ["solus_api.worker_main.WorkerSettings"]
    environment = [
      for name, value in merge(local.environment, {
        VIRTUAL_ENV = "/app/.venv"
        PATH        = "/app/.venv/bin:/usr/local/bin:/usr/local/sbin:/usr/sbin:/usr/bin:/sbin:/bin"
      }) : { name = name, value = value }
    ]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.tasks["worker"].name
        awslogs-region        = local.region
        awslogs-stream-prefix = "worker"
      }
    }
  })
}

resource "aws_ecs_task_definition" "api" {
  count = local.deploy ? 1 : 0

  family                   = "${local.name}-api"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 1024
  memory                   = 2048
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn
  container_definitions    = jsonencode([local.api_container])

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64"
  }

  lifecycle {
    precondition {
      condition     = can(regex("^https://[a-z0-9]+\\.supabase\\.co$", var.supabase_url))
      error_message = "Set supabase_url: without it every sign-in is refused."
    }
  }
}

resource "aws_ecs_task_definition" "worker" {
  count = local.deploy ? 1 : 0

  family                   = "${local.name}-worker"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 1024
  memory                   = 2048
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn
  container_definitions    = jsonencode([local.worker_container])

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64"
  }
}

resource "aws_ecs_service" "api" {
  count      = local.deploy ? 1 : 0
  depends_on = [aws_lb_listener.https, aws_iam_role_policy.execution, aws_iam_role_policy.task]

  name            = "api"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.api[0].arn
  launch_type     = "FARGATE"

  # One, and no autoscaling: companion bridges, telemetry and bench sessions live in this process's
  # memory. A deployment briefly runs two while it hands over.
  desired_count                      = 1
  deployment_minimum_healthy_percent = 100
  deployment_maximum_percent         = 200

  # The first boot applies every migration (600 s) and the corpus (300 s) before it serves.
  health_check_grace_period_seconds = 960
  # The worker does not migrate, so it must wait for the API.
  wait_for_steady_state = true

  network_configuration {
    subnets          = [for subnet in aws_subnet.public : subnet.id]
    security_groups  = [aws_security_group.main["api"].id]
    assign_public_ip = true
  }

  load_balancer {
    target_group_arn = aws_lb_target_group.api.arn
    container_name   = "api"
    container_port   = 8000
  }

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  timeouts {
    create = "40m"
    update = "40m"
  }
}

resource "aws_ecs_service" "worker" {
  count      = local.deploy ? 1 : 0
  depends_on = [aws_ecs_service.api]

  name            = "worker"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.worker[0].arn
  launch_type     = "FARGATE"
  desired_count   = 1

  network_configuration {
    subnets          = [for subnet in aws_subnet.public : subnet.id]
    security_groups  = [aws_security_group.main["worker"].id]
    assign_public_ip = true
  }

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }
}
