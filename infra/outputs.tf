# What you need after "terraform apply": the address of the page, and the values that GitHub needs.

locals {
  site_url = "https://${aws_cloudfront_distribution.site.domain_name}/"
}

output "site_url" {
  description = "Address of the public page."
  value       = local.site_url
}

# Exactly the variables that .github/workflows/monitor.yml reads. None of them is a secret.
output "github_actions_variables" {
  description = "Add each of these to the GitHub repository as an Actions variable."
  value = {
    AWS_REGION                   = var.aws_region
    AWS_ROLE_ARN                 = aws_iam_role.github_actions.arn
    DATA_MONITOR_STORAGE         = "s3://${aws_s3_bucket.data.id}"
    DATA_MONITOR_SITE_BUCKET     = aws_s3_bucket.site.id
    DATA_MONITOR_DISTRIBUTION_ID = aws_cloudfront_distribution.site.id

    # Wikimedia only serves automated clients that say how to reach their owner. The repository does
    # that, through its Issues. This address is sent to all three feeds, and it contains the GitHub
    # name of the owner.
    DATA_MONITOR_CONTACT = "https://github.com/${var.github_repository}"
  }
}
