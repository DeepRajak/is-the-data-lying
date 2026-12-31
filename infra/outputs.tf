# What you need after "terraform apply": the address of the page, and the values that GitHub needs.

locals {
  site_url = (
    var.use_cloudfront
    ? "https://${aws_cloudfront_distribution.site[0].domain_name}/"
    : "https://${lower(local.github_owner)}.github.io/${local.github_name}/"
  )

  github_actions_variables = {
    AWS_REGION           = var.aws_region
    AWS_ROLE_ARN         = aws_iam_role.github_actions.arn
    DATA_MONITOR_STORAGE = "s3://${aws_s3_bucket.data.id}"

    # Wikimedia only serves automated clients that say how to reach their owner. The repository does
    # that, through its Issues. This address is sent to all three feeds, and it contains the GitHub
    # name of the owner.
    DATA_MONITOR_CONTACT = "https://github.com/${var.github_repository}"

    # Who serves the page. The two after it are left out for GitHub Pages, which does not need them.
    DATA_MONITOR_HOST            = var.use_cloudfront ? "aws" : "github-pages"
    DATA_MONITOR_SITE_BUCKET     = var.use_cloudfront ? aws_s3_bucket.site.id : null
    DATA_MONITOR_DISTRIBUTION_ID = one(aws_cloudfront_distribution.site[*].id)
  }
}

output "site_url" {
  description = "Address of the public page."
  value       = local.site_url
}

# Exactly the variables that .github/workflows/monitor.yml reads. None of them is a secret.
output "github_actions_variables" {
  description = "Add each of these to the GitHub repository as an Actions variable."
  value       = { for name, value in local.github_actions_variables : name => value if value != null }
}
