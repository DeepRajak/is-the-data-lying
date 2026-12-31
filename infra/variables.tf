# The values without a default are the ones only the owner knows. Put them in terraform.tfvars.

variable "github_repository" {
  description = "The one GitHub repository that may use AWS, written as owner/name with the same capitals as on GitHub."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9_-]+/[A-Za-z0-9._-]+$", var.github_repository))
    error_message = "Write the repository as owner/name, for example octo-org/data-monitor."
  }
}

variable "github_owner_id" {
  description = "The number GitHub gave the repository's owner. docs/aws-setup.md shows how to look it up."
  type        = string

  validation {
    condition     = can(regex("^[1-9][0-9]*$", var.github_owner_id))
    error_message = "The owner ID is a number, for example 583231."
  }
}

variable "github_repository_id" {
  description = "The number GitHub gave the repository itself."
  type        = string

  validation {
    condition     = can(regex("^[1-9][0-9]*$", var.github_repository_id))
    error_message = "The repository ID is a number, for example 1296269."
  }
}

variable "budget_email" {
  description = "Where AWS sends the spending alerts. There is no default, so they cannot go to the wrong person."
  type        = string

  validation {
    condition     = can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.budget_email))
    error_message = "Write a full email address."
  }
}

variable "budget_limit_usd" {
  description = "Monthly spending, in US dollars, that the alerts are measured against and that blocks the hourly job."
  type        = number
  default     = 5

  validation {
    condition     = var.budget_limit_usd > 0
    error_message = "The limit must be more than 0."
  }
}

variable "create_github_oidc_provider" {
  description = "An AWS account can hold only one sign-in provider for GitHub. Set this to false if yours already has it."
  type        = bool
  default     = true
}

variable "use_cloudfront" {
  description = "Whether AWS serves the page. Set this to false to use GitHub Pages instead, for example while AWS still has to verify a new account for CloudFront. The measurements are kept on AWS either way."
  type        = bool
  default     = true
}

variable "aws_region" {
  description = "Region of the two buckets. CloudFront, IAM and budgets do not belong to a region."
  type        = string
  default     = "us-east-1"

  validation {
    condition     = can(regex("^[a-z]{2}(-[a-z]+)+-[0-9]$", var.aws_region))
    error_message = "Write the region's code, for example us-east-1 or eu-west-1."
  }
}

variable "project_name" {
  description = "Start of the name of everything that is created."
  type        = string
  default     = "data-monitor"

  validation {
    # A bucket name has at most 63 characters, and "-data-" plus the account number needs 18.
    condition     = can(regex("^[a-z][a-z0-9-]{1,28}[a-z0-9]$", var.project_name))
    error_message = "Use 3 to 30 lowercase letters, digits and hyphens, starting with a letter."
  }
}
