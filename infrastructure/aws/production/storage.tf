locals {
  buckets = {
    artifacts = "${local.name}-artifacts-${local.account_id}"
    cad-store = "${local.name}-cad-store-${local.account_id}"
    trail     = "${local.name}-trail-${local.account_id}"
  }
  bucket_arns = { for key, name in local.buckets : key => "arn:aws:s3:::${name}" }

  tls_only = {
    for key, arn in local.bucket_arns : key => {
      Sid       = "TlsOnly"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = [arn, "${arn}/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }
  }
  extra_statements = {
    # No equivalent rule on artifacts: the API sends no encryption header there, and S3 encrypts
    # every object by default anyway.
    cad-store = [{
      Sid       = "EncryptedPutsOnly"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:PutObject"
      Resource  = "${local.bucket_arns["cad-store"]}/*"
      Condition = { Null = { "s3:x-amz-server-side-encryption" = "true" } }
    }]
    trail = [
      {
        Sid       = "TrailAclCheck"
        Effect    = "Allow"
        Principal = { Service = "cloudtrail.amazonaws.com" }
        Action    = "s3:GetBucketAcl"
        Resource  = local.bucket_arns["trail"]
        Condition = { StringEquals = { "aws:SourceArn" = local.trail_arn } }
      },
      {
        Sid       = "TrailWrite"
        Effect    = "Allow"
        Principal = { Service = "cloudtrail.amazonaws.com" }
        Action    = "s3:PutObject"
        Resource  = "${local.bucket_arns["trail"]}/AWSLogs/${local.account_id}/*"
        Condition = { StringEquals = {
          "aws:SourceArn" = local.trail_arn
          "s3:x-amz-acl"  = "bucket-owner-full-control"
        } }
      },
    ]
  }
}

# Versioning stays off on purpose: revoking a source must really delete its CAD (ADR-038), and
# artifacts are short-lived except the extension bundles, which the API can publish again.
resource "aws_s3_bucket" "private" {
  for_each = local.buckets
  bucket   = each.value

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_public_access_block" "private" {
  for_each = local.buckets

  bucket                  = aws_s3_bucket.private[each.key].id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_policy" "private" {
  for_each   = local.buckets
  depends_on = [aws_s3_bucket_public_access_block.private]

  bucket = aws_s3_bucket.private[each.key].id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = concat([local.tls_only[each.key]], lookup(local.extra_statements, each.key, []))
  })
}

resource "aws_s3_bucket_lifecycle_configuration" "trail" {
  bucket = aws_s3_bucket.private["trail"].id

  rule {
    id     = "one-year"
    status = "Enabled"
    filter {}
    expiration {
      days = 365
    }
  }
}
