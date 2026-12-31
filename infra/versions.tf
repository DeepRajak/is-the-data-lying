# Which versions of Terraform and the AWS provider to use, and how to sign in to AWS.

terraform {
  required_version = "~> 1.17"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75"
    }
  }

  # There is no backend block, so the state file stays in this folder. That is enough for one
  # person. Git ignores it, and it must never be committed: docs/aws-setup.md explains why.
}

provider "aws" {
  region = var.aws_region

  # Marks everything this project owns, which makes it easy to find in the AWS console.
  default_tags {
    tags = {
      Project   = var.project_name
      ManagedBy = "terraform"
    }
  }
}

data "aws_caller_identity" "current" {}
