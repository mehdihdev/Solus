terraform {
  required_version = ">= 1.11"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.9"
    }
  }

  # Created once by ./bootstrap. The lock is a file in the same bucket.
  backend "s3" {
    bucket       = "solus-tofu-state-090618480275"
    key          = "production/terraform.tfstate"
    region       = "us-east-1"
    profile      = "solus-prod"
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region  = local.region
  profile = "solus-prod"
  # Refuses to run against staging (344838028176) or anything else.
  allowed_account_ids = [local.account_id]

  default_tags {
    tags = {
      Project     = "solus"
      Environment = "production"
      ManagedBy   = "opentofu"
    }
  }
}
