# Lets the hourly GitHub Actions job into AWS without storing a key anywhere. GitHub gives each
# job a signed note saying which repository and branch it runs for. AWS checks the signature and
# the conditions below, then hands out credentials that stop working after an hour.

locals {
  github_issuer = "token.actions.githubusercontent.com"

  # What the note must say, letter for letter. The two numbers are never reused, so nobody can get
  # in by registering a deleted or renamed repository's old name. GitHub includes them for
  # repositories created after 15 July 2026. Older ones have to switch them on first.
  github_owner   = split("/", var.github_repository)[0]
  github_name    = split("/", var.github_repository)[1]
  github_subject = "repo:${local.github_owner}@${var.github_owner_id}/${local.github_name}@${var.github_repository_id}:ref:refs/heads/main"

  github_provider_arn = (
    var.create_github_oidc_provider
    ? aws_iam_openid_connect_provider.github[0].arn
    : data.aws_iam_openid_connect_provider.github[0].arn
  )
}

# One of these two is used, depending on whether the account already has a provider for GitHub.
resource "aws_iam_openid_connect_provider" "github" {
  count = var.create_github_oidc_provider ? 1 : 0

  url            = "https://${local.github_issuer}"
  client_id_list = ["sts.amazonaws.com"]
}

data "aws_iam_openid_connect_provider" "github" {
  count = var.create_github_oidc_provider ? 0 : 1

  url = "https://${local.github_issuer}"
}

data "aws_iam_policy_document" "github_trust" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [local.github_provider_arn]
    }

    # The note was written for AWS, not for some other service.
    condition {
      test     = "StringEquals"
      variable = "${local.github_issuer}:aud"
      values   = ["sts.amazonaws.com"]
    }

    # Exactly this repository, exactly its main branch. StringEquals allows no wildcards.
    condition {
      test     = "StringEquals"
      variable = "${local.github_issuer}:sub"
      values   = [local.github_subject]
    }
  }
}

resource "aws_iam_role" "github_actions" {
  name               = "${var.project_name}-github-actions"
  description        = "Hourly job of the ${var.github_repository} repository"
  assume_role_policy = data.aws_iam_policy_document.github_trust.json
}

# Everything the job may do. It can delete nothing, because no step needs to.
data "aws_iam_policy_document" "github_permissions" {
  statement {
    sid       = "ListMeasurements"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.data.arn]

    # S3 also asks for this permission when a file does not exist: with it the answer is "not
    # found", without it "access denied". That question may come without a prefix, and "IfExists"
    # lets it through. The price: a list request without a prefix is allowed as well.
    condition {
      test     = "StringLikeIfExists"
      variable = "s3:prefix"
      values   = ["raw/*"]
    }
  }

  statement {
    sid       = "ReadAndWriteMeasurements"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${aws_s3_bucket.data.arn}/raw/*"]
  }

  # The last two are only needed while AWS serves the page.
  dynamic "statement" {
    for_each = aws_cloudfront_distribution.site

    content {
      sid       = "UploadPage"
      actions   = ["s3:PutObject"]
      resources = ["${aws_s3_bucket.site.arn}/*"]
    }
  }

  dynamic "statement" {
    for_each = aws_cloudfront_distribution.site

    content {
      sid       = "RefreshPage"
      actions   = ["cloudfront:CreateInvalidation"]
      resources = [statement.value.arn]
    }
  }
}

resource "aws_iam_role_policy" "github_actions" {
  name   = "hourly-job"
  role   = aws_iam_role.github_actions.id
  policy = data.aws_iam_policy_document.github_permissions.json
}
