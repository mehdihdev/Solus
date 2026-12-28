locals {
  assume_by_ecs = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = {
        StringEquals = { "aws:SourceAccount" = local.account_id }
        ArnLike      = { "aws:SourceArn" = "arn:aws:ecs:${local.region}:${local.account_id}:*" }
      }
    }]
  })
}

# Used by ECS to start a container: pull the image, inject the boot secrets, write the logs.
resource "aws_iam_role" "execution" {
  name               = "${local.name}-execution"
  assume_role_policy = local.assume_by_ecs
}

resource "aws_iam_role_policy" "execution" {
  name = "start-tasks"
  role = aws_iam_role.execution.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = "ecr:GetAuthorizationToken"
        Resource = "*"
      },
      {
        Effect   = "Allow"
        Action   = ["ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
        Resource = aws_ecr_repository.api.arn
      },
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = [for group in aws_cloudwatch_log_group.tasks : "${group.arn}:*"]
      },
      {
        Effect   = "Allow"
        Action   = "secretsmanager:GetSecretValue"
        Resource = [for secret in aws_secretsmanager_secret.boot : secret.arn]
      },
    ]
  })
}

# Used by the running code (boto3).
resource "aws_iam_role" "task" {
  name               = "${local.name}-task"
  assume_role_policy = local.assume_by_ecs
}

resource "aws_iam_role_policy" "task" {
  name = "run-solus"
  role = aws_iam_role.task.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "Artifacts"
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
        Resource = "${local.bucket_arns["artifacts"]}/*"
      },
      {
        Sid      = "ArtifactsList"
        Effect   = "Allow"
        Action   = "s3:ListBucket"
        Resource = local.bucket_arns["artifacts"]
      },
      {
        Sid      = "CadStore"
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
        Resource = "${local.bucket_arns["cad-store"]}/cad/*"
      },
      {
        Sid       = "CadStoreList"
        Effect    = "Allow"
        Action    = "s3:ListBucket"
        Resource  = local.bucket_arns["cad-store"]
        Condition = { StringLike = { "s3:prefix" = "cad/*" } }
      },
      {
        # Customers' connector tokens and the provider keys (connectors/secrets.py).
        Sid    = "ConnectorSecrets"
        Effect = "Allow"
        Action = [
          "secretsmanager:CreateSecret",
          "secretsmanager:DeleteSecret",
          "secretsmanager:GetSecretValue",
          "secretsmanager:PutSecretValue",
        ]
        Resource = "arn:aws:secretsmanager:${local.region}:${local.account_id}:secret:solus/connectors/*"
      },
      {
        # Academic verification codes (ADR-042).
        Sid       = "AcademicMail"
        Effect    = "Allow"
        Action    = "ses:SendEmail"
        Resource  = "*"
        Condition = { StringEquals = { "ses:FromAddress" = local.mail_from } }
      },
    ]
  })
}
