"""Checks on the Terraform and workflow files that need neither Terraform nor AWS.

Each one is about a mistake that would be silent or expensive: access that is too wide, history
that can be deleted, or two files that no longer agree.
"""

import re
from pathlib import Path

import pytest
import yaml

from data_monitor.config import ROOT, SITE_DIR

INFRA = ROOT / "infra"
WORKFLOWS = ROOT / ".github" / "workflows"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


# All Terraform files as one text, without the comments.
TERRAFORM = re.sub(r"^\s*#.*\n", "", "".join(map(read, sorted(INFRA.glob("*.tf")))), flags=re.M)
CI = read(WORKFLOWS / "ci.yml")
MONITOR = read(WORKFLOWS / "monitor.yml")
TIMER = read(WORKFLOWS / "timer.yml")


def block(header: str) -> str:
    """One Terraform block. "terraform fmt" puts its closing brace at the start of a line."""
    start = TERRAFORM.index(header + " {")
    return TERRAFORM[start : TERRAFORM.index("\n}", start)]


def listed(name: str, text: str = TERRAFORM) -> set[str]:
    """Every quoted value in a list called `name`, as in: actions = ["s3:GetObject"]."""
    lists = re.findall(rf"\b{name}\s*=\s*\[(.*?)\]", text, re.S)
    return {value for values in lists for value in re.findall(r'"(.*?)"', values)}


# ---------- Who may do what in AWS ----------


def test_nothing_is_allowed_for_everyone_or_on_everything():
    stop = block('data "aws_iam_policy_document" "stop"')
    allowed = TERRAFORM.replace(stop, "")
    assert "Deny" not in allowed
    actions, identifiers = listed("actions", allowed), listed("identifiers", allowed)
    assert actions and identifiers and listed("resources", allowed)
    assert not [value for value in actions | identifiers if "*" in value]
    assert "*" not in listed("resources", allowed)


def test_the_hourly_job_can_do_only_what_it_needs():
    """In particular it can delete nothing. A longer list should be a deliberate decision."""
    permissions = block('data "aws_iam_policy_document" "github_permissions"')
    assert listed("actions", permissions) == {
        "s3:ListBucket",
        "s3:GetObject",
        "s3:PutObject",
        "cloudfront:CreateInvalidation",
    }
    assert listed("values", permissions) == {"raw/*"}
    assert {value for value in listed("resources", permissions) if ".data.arn" in value} == {
        "${aws_s3_bucket.data.arn}/raw/*",
    }


def test_only_the_main_branch_of_one_repository_gets_in():
    trust = block('data "aws_iam_policy_document" "github_trust"')
    assert re.findall(r'test\s*= "(\w+)"', trust) == ["StringEquals", "StringEquals"]
    assert re.findall(r'variable = "\$\{local\.github_issuer\}:(\w+)"', trust) == ["aud", "sub"]

    [subject] = re.findall(r'github_subject\s*= "(.*)"', TERRAFORM)
    assert "*" not in subject
    assert "@${var.github_owner_id}/" in subject and "@${var.github_repository_id}:" in subject
    assert subject.endswith(":ref:refs/heads/main")


def test_the_site_bucket_trusts_only_our_own_distribution():
    """CloudFront is one service for all customers, so naming the service alone is not enough."""
    policy = block('data "aws_iam_policy_document" "site_bucket"')
    assert listed("actions", policy) == {"s3:GetObject"}
    assert '"AWS:SourceArn"' in policy
    assert "[aws_cloudfront_distribution.site[0].arn]" in policy


def test_the_spending_limit_blocks_the_hourly_job_by_itself():
    stop = block('data "aws_iam_policy_document" "stop"')
    assert stop.count("statement {") == 1 and re.search(r'effect\s*= "Deny"', stop)
    assert listed("actions", stop) == listed("resources", stop) == {"*"}

    action = block('resource "aws_budgets_budget_action" "stop"')
    for name, value in {
        "budget_name": "aws_budgets_budget.monthly.name",
        "action_type": '"APPLY_IAM_POLICY"',
        "approval_model": '"AUTOMATIC"',
        "notification_type": '"ACTUAL"',
        "action_threshold_type": '"PERCENTAGE"',
        "action_threshold_value": "100",
        "policy_arn": "aws_iam_policy.stop.arn",
        "roles": "[aws_iam_role.github_actions.name]",
    }.items():
        assert re.search(rf"\b{name}\s*= {re.escape(value)}$", action, re.M), name


def test_the_stop_can_change_nothing_but_the_hourly_job():
    """A role that may attach any policy could give itself every right in the account."""
    permissions = block('data "aws_iam_policy_document" "budget_stop_permissions"')
    assert listed("actions", permissions) == {"iam:AttachRolePolicy", "iam:DetachRolePolicy"}
    assert "= [aws_iam_role.github_actions.arn]" in permissions
    assert '"iam:PolicyARN"' in permissions and "= [aws_iam_policy.stop.arn]" in permissions

    trust = block('data "aws_iam_policy_document" "budget_stop_trust"')
    assert listed("identifiers", trust) == {"budgets.amazonaws.com"}
    assert '"aws:SourceAccount"' in trust and '"aws:SourceArn"' in trust


def test_no_long_lived_aws_keys_anywhere():
    assert "aws_iam_access_key" not in TERRAFORM and "aws_iam_user" not in TERRAFORM
    for text in (CI, MONITOR, TIMER):
        assert not re.search(r"secrets\.|access.key", text, re.I)


# ---------- What is stored ----------


@pytest.mark.parametrize(
    "bucket", re.findall(r'^resource "aws_s3_bucket" "(\w+)"', TERRAFORM, re.M)
)
def test_every_bucket_is_private_and_encrypted(bucket):
    access = block(f'resource "aws_s3_bucket_public_access_block" "{bucket}"')
    assert access.count("= true") == 4
    assert block(f'resource "aws_s3_bucket_server_side_encryption_configuration" "{bucket}"')


def test_the_history_cannot_be_deleted_by_accident():
    bucket = block('resource "aws_s3_bucket" "data"')
    assert "prevent_destroy = true" in bucket and "force_destroy" not in bucket
    assert '"Enabled"' in block('resource "aws_s3_bucket_versioning" "data"')
    # Replaced copies may expire, the current ones never.
    lifecycle = block('resource "aws_s3_bucket_lifecycle_configuration" "data"')
    assert "noncurrent_version_expiration {" in lifecycle
    assert not re.search(r"\bexpiration \{", lifecycle)


# ---------- What the owner fills in ----------


def test_a_forgotten_placeholder_is_refused():
    """Otherwise a spending alert could go to an address that does not exist."""
    example = read(INFRA / "terraform.tfvars.example")
    placeholders = dict(re.findall(r'^(\w+)\s*= "(.*)"$', example, re.M))
    variables = {
        name: block(f'variable "{name}"') for name in re.findall(r'variable "(\w+)"', TERRAFORM)
    }
    required = {
        name for name, text in variables.items() if not re.search(r"^  default ", text, re.M)
    }

    assert placeholders.keys() == required
    assert "budget_email" in required
    for name, value in placeholders.items():
        [pattern] = re.findall(r'regex\("(.*)", var\.', variables[name])
        assert not re.search(pattern.replace("\\\\", "\\"), value), name


def test_the_monitor_reads_exactly_the_variables_terraform_prints():
    settings = TERRAFORM[TERRAFORM.index("  github_actions_variables = {") :]
    printed = set(re.findall(r"^    (\w+)\s*= ", settings[: settings.index("\n  }")], re.M))
    assert set(re.findall(r"\bvars\.(\w+)", MONITOR)) == printed
    # A missing role skips the job. Any other missing variable must stop it with a message.
    checks = yaml.safe_load(MONITOR)["jobs"]["run"]["steps"][0]["run"]
    assert set(re.findall(r"\b[A-Z_]{6,}\b", checks)) == printed - {"AWS_ROLE_ARN"}


def test_github_pages_gets_the_page_but_no_way_into_aws():
    jobs = yaml.safe_load(MONITOR)["jobs"]
    pages = jobs["pages"]
    assert pages["needs"] == "run"
    assert pages["permissions"] == {"pages": "write", "id-token": "write"}
    # The environment replaces the branch in the note that AWS checks, so AWS refuses this job.
    assert pages["environment"]["name"] == "github-pages"
    assert not [step for step in pages["steps"] if "aws" in step["uses"]]

    [hand_over] = [step for step in jobs["run"]["steps"] if "pages" in step.get("uses", "")]
    assert hand_over["with"]["path"] == "build/site"
    # A run can fail after a good page was made. The page goes online, and the run stays red.
    assert "vars.DATA_MONITOR_HOST == 'github-pages'" in hand_over["if"]
    assert "hashFiles('build/site/index.html') != ''" in hand_over["if"]
    assert jobs["run"]["outputs"]["page"] == f"${{{{ steps.{hand_over['id']}.outcome }}}}"
    assert pages["if"] == "${{ !cancelled() && needs.run.outputs.page == 'success' }}"


# ---------- Workflows ----------


def triggers(workflow: dict) -> dict:
    return workflow[True]  # YAML reads the bare word "on" as true


def test_workflows_start_and_reach_only_as_planned():
    ci, monitor, timer = map(yaml.safe_load, (CI, MONITOR, TIMER))
    assert {path.name for path in WORKFLOWS.iterdir()} == {"ci.yml", "monitor.yml", "timer.yml"}

    # pull_request_target would run a stranger's change with this repository's own rights.
    assert triggers(ci).keys() == {"pull_request", "push"}
    assert ci["permissions"] == {"contents": "read"}

    assert triggers(monitor).keys() == {"schedule", "workflow_dispatch"}
    assert monitor["permissions"] == {"contents": "read", "id-token": "write"}
    assert "refs/heads/main" in monitor["jobs"]["run"]["if"]

    assert triggers(timer).keys() == {"workflow_dispatch"}
    assert timer["permissions"] == {}

    jobs = [job for workflow in (ci, monitor, timer) for job in workflow["jobs"].values()]
    own = {job["name"]: job["permissions"] for job in jobs if "permissions" in job}
    assert own == {
        "Put the page on GitHub Pages": {"pages": "write", "id-token": "write"},
        "Set the timer for the next check": {"actions": "write"},
        "Wait, then start the monitor": {"actions": "write"},
        "See if this hour is still to do": {"actions": "read"},
    }
    # The jobs that may start others run fixed commands and nothing from this repository.
    for job in (monitor["jobs"]["next"], timer["jobs"]["start"]):
        assert not [step for step in job["steps"] if "uses" in step]
    assert all(job["timeout-minutes"] for job in jobs)


def test_the_monitor_runs_at_a_sensible_time_and_is_never_cut_short():
    monitor = yaml.safe_load(MONITOR)
    [schedule] = triggers(monitor)["schedule"]
    minutes, *rest = schedule["cron"].split()
    assert rest == ["*"] * 4
    # Two starts at most, after GH Archive's file and away from the start of the hour
    assert len(minutes.split(",")) <= 2
    assert all(10 <= int(minute) <= 50 for minute in minutes.split(","))
    assert monitor["concurrency"]["cancel-in-progress"] is False
    assert monitor["jobs"]["run"]["timeout-minutes"] < 60  # the AWS credentials last an hour


def test_every_run_leads_to_exactly_one_next_run():
    following = yaml.safe_load(MONITOR)["jobs"]["next"]
    assert "needs" not in following  # so a failed run does not end the chain
    assert "gh workflow run timer.yml" in following["steps"][0]["run"]

    timer = yaml.safe_load(TIMER)
    # Two timers would double at every round.
    assert timer["concurrency"] == {"group": "timer", "cancel-in-progress": True}
    [start] = timer["jobs"].values()
    assert start["environment"]["name"] == "timer"
    check, launch = start["steps"]
    # Without the wait, the two workflows would start each other as fast as they can.
    assert '"$waited" -lt 20' in check["run"] and "exit 1" in check["run"]
    assert "gh workflow run monitor.yml" in launch["run"]
    assert "-f only_if_due=true" in launch["run"]


def test_the_spare_start_does_nothing_if_the_hour_is_done():
    """And if that cannot be found out, the monitor runs."""
    jobs = yaml.safe_load(MONITOR)["jobs"]
    condition = jobs["run"]["if"]
    assert jobs["run"]["needs"] == "due"
    assert condition.startswith("!cancelled() && needs.due.outputs.needed != 'no'")
    [step] = jobs["due"]["steps"]
    assert step["run"].index("needed=yes") < step["run"].index("needed=no")


def test_actions_are_pinned_to_a_commit():
    """A tag can be moved to other code later. A commit cannot."""
    used = re.findall(r"uses: (.*)", CI + MONITOR)
    assert used
    pinned = re.compile(r"[\w-]+/[\w-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+")
    assert [line for line in used if not pinned.fullmatch(line)] == []


def test_ci_finds_the_page_tests():
    """Node reports success when its pattern matches no file at all."""
    [pattern] = re.findall(r'node --test "(.*)"', CI)
    assert list(ROOT.glob(pattern))


def test_the_server_sends_the_same_policy_as_the_page():
    """Browsers apply both. A rule loosened in only one of them would work in one place only."""
    [in_page] = re.findall(
        r'http-equiv="Content-Security-Policy" content="(.*?)"', read(SITE_DIR / "index.html")
    )
    # Browsers accept this last rule only as a header.
    assert listed("content_security_policy") == {*in_page.split("; "), "frame-ancestors 'none'"}
