# Sends an email when the bill starts to look wrong, and blocks the hourly job when the limit is
# reached. The amount counts the whole AWS account, but only this project's job is blocked.

resource "aws_budgets_budget" "monthly" {
  name         = "${var.project_name}-monthly"
  budget_type  = "COST"
  time_unit    = "MONTHLY"
  limit_amount = tostring(var.budget_limit_usd)
  limit_unit   = "USD"

  # Count what things cost before free credits are taken off. Otherwise the budget would stay at
  # zero until the credits are gone, and the first alert would come too late.
  cost_types {
    include_credit = false
    include_refund = false
  }

  notification {
    notification_type          = "ACTUAL"
    comparison_operator        = "GREATER_THAN"
    threshold                  = 80
    threshold_type             = "PERCENTAGE"
    subscriber_email_addresses = [var.budget_email]
  }

  notification {
    notification_type          = "FORECASTED"
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    subscriber_email_addresses = [var.budget_email]
  }
}

# ---------- The stop ----------

# At the limit, AWS Budgets attaches this policy to the hourly job's role. Refusing always wins over
# allowing in AWS, so from that moment the job can do nothing. A new month removes it again.
data "aws_iam_policy_document" "stop" {
  statement {
    sid       = "SpendingLimitReached"
    effect    = "Deny"
    actions   = ["*"]
    resources = ["*"]
  }
}

resource "aws_iam_policy" "stop" {
  name        = "${var.project_name}-stop"
  description = "Blocks the hourly job once the monthly budget is used up"
  policy      = data.aws_iam_policy_document.stop.json
}

resource "aws_budgets_budget_action" "stop" {
  budget_name        = aws_budgets_budget.monthly.name
  action_type        = "APPLY_IAM_POLICY"
  approval_model     = "AUTOMATIC"
  notification_type  = "ACTUAL"
  execution_role_arn = aws_iam_role.budget_stop.arn

  action_threshold {
    action_threshold_type  = "PERCENTAGE"
    action_threshold_value = 100
  }

  definition {
    iam_action_definition {
      policy_arn = aws_iam_policy.stop.arn
      roles      = [aws_iam_role.github_actions.name]
    }
  }

  subscriber {
    subscription_type = "EMAIL"
    address           = var.budget_email
  }

  # Without its permissions the stop would be there but could not act.
  depends_on = [aws_iam_role_policy.budget_stop]
}

# The role AWS Budgets uses to do that. Only this one budget may use it.
data "aws_iam_policy_document" "budget_stop_trust" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["budgets.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }

    # The budget itself, and the actions that belong to it.
    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = [aws_budgets_budget.monthly.arn, "${aws_budgets_budget.monthly.arn}/*"]
    }
  }
}

resource "aws_iam_role" "budget_stop" {
  name               = "${var.project_name}-budget-stop"
  description        = "Lets AWS Budgets block the hourly job at the spending limit"
  assume_role_policy = data.aws_iam_policy_document.budget_stop_trust.json
}

# It can attach or remove that one policy on that one role, and nothing else.
data "aws_iam_policy_document" "budget_stop_permissions" {
  statement {
    sid       = "SwitchTheStopOnAndOff"
    actions   = ["iam:AttachRolePolicy", "iam:DetachRolePolicy"]
    resources = [aws_iam_role.github_actions.arn]

    condition {
      test     = "ArnEquals"
      variable = "iam:PolicyARN"
      values   = [aws_iam_policy.stop.arn]
    }
  }
}

resource "aws_iam_role_policy" "budget_stop" {
  name   = "switch-the-stop"
  role   = aws_iam_role.budget_stop.id
  policy = data.aws_iam_policy_document.budget_stop_permissions.json
}
