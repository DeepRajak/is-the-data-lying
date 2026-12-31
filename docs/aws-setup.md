# Putting the monitor on AWS

This guide takes you from nothing to a public page that updates itself every hour. It assumes
Windows, PowerShell and no AWS experience. Commands start in the project folder unless a step says
otherwise. Words in capitals, such as `OWNER/NAME`, are for you to replace.

Prices and AWS terms were checked on 31 December 2026. Follow the links for the current ones.

## What will be created

| Thing | Purpose |
| --- | --- |
| Data bucket (S3) | Private storage for one small file per feed per hour. Terraform refuses to delete it. |
| Site bucket (S3) | Private storage for the page's own files. |
| CloudFront distribution | Serves the page over HTTPS at an address like `https://d1234abcd.cloudfront.net/`. |
| Sign-in provider and role (IAM) | Let one GitHub repository, on its `main` branch only, use these buckets without a stored key. |
| Budget | Sends an email when the account's monthly cost nears a limit, 5 US dollars by default. |
| Automatic stop (budget action, one policy, one role) | Blocks the hourly job when that limit is reached. |

There is no server. Every hour GitHub Actions starts a machine, which reads the feeds, stores the
results in the data bucket, builds the page and uploads it.

## What it costs

**About 0.25 US dollars a month before tax**, almost all of it for S3 requests. Finished days are kept
in one file per month, so a run only reads those and the small files of the last four days: 3 feeds x
24 hours x 4 days = 288, and 12 more after a year. A month of 30 days has 720 runs.

| Item | Arithmetic | US dollars a month |
| --- | --- | --- |
| Reading files | 300 x 720 = 216,000 requests, at 0.004 per 10,000 | 0.09 |
| Listing folders | (3 feeds x 4 dates + 1) x 720 = 9,360 requests, at 0.005 per 1,000 | 0.05 |
| Writing files | about 10 x 720 = 7,200 requests, at 0.005 per 1,000 | 0.04 |
| Checking what is already stored | 3 feeds x 48 hours x 720 = 103,680 requests, at 0.004 per 10,000 | 0.04 |
| Storage | about 32 MB after a year, at 0.023 per GB | under 0.01 |
| Refreshing the page | 744 a month at most, and the first 1,000 are free | 0 |
| Visitors | 1 TB and 10 million requests a month are free | 0 |
| Budget with an automatic stop | the first two are free | 0 |
| **Total** | | **about 0.22** |

**If something goes wrong.** Four things keep a bug from running up a bill:

- A run stops itself when it sends far more requests than it ever needs (`MAX_REQUESTS` in
  `storage.py`). Even if every run of a month did that, twice an hour, it would cost less than 6 US
  dollars.
- GitHub ends a run after 45 minutes.
- The job may only read, list and write files in one bucket, so it cannot start anything that costs
  money by the hour.
- When the account's cost for the month reaches the budget, AWS blocks the job until the next month.
  See [When the spending limit is reached](#when-the-spending-limit-is-reached).

These are the prices for `us-east-1`. In the other regions this guide mentions, the same arithmetic
gives much the same. Sources: [S3 prices](https://aws.amazon.com/s3/pricing/),
[CloudFront prices](https://aws.amazon.com/cloudfront/pricing/pay-as-you-go/),
[refreshing files](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/PayingForInvalidation.html),
[budgets](https://aws.amazon.com/aws-cost-management/aws-budgets/pricing/).

**Free plan.** New AWS customers get 100 US dollars in credits and can choose a free plan. That
plan ends after six months, or earlier if the credits run out. After that you need the paid plan to
keep the page online: on the free plan, [AWS closes the account and deletes its content 90 days
later](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html).

**GitHub.** Standard Actions runners are free for public repositories. Private ones get a limited
free amount each month, which an hourly job can use up.

## Before you start

You need:

- An AWS account.
- This project in a **public** GitHub repository, on a branch called `main`. The next section shows
  how. The hourly job does nothing until step 5, so you can push first.
- Three programs. Install them, then open a new PowerShell window:

```powershell
winget install --id Amazon.AWSCLI --exact
winget install --id Hashicorp.Terraform --exact
winget install --id astral-sh.uv --exact

aws --version         # must be 2.32.0 or newer
terraform version     # must be 1.17 or newer, but below 2.0
```

## Put the project on GitHub

Skip this if the repository exists already.

1. Everything in a commit is public, including your email address. On GitHub open **Settings** >
   **Emails**, turn on **Keep my email addresses private** and **Block command line pushes that
   expose my email**, and copy the `noreply` address shown there.
2. Create an empty **public** repository. Leave **Issues** switched on: the feeds get the
   repository's address as the way to reach you.
3. In `site/index.html`, check that the `source-url` line holds the address of your repository. The
   page links to it.
4. In the project folder:

```powershell
git init -b main
git config user.name "YOUR-GITHUB-NAME"
git config user.email "YOUR-NOREPLY-ADDRESS"
git add -n .          # only lists what would be published: read it
git add .
git commit -m "Release 1"
git remote add origin https://github.com/OWNER/NAME.git
git push -u origin main
```

## Step 1: Sign in safely

The aim is a sign-in that expires by itself. **Never create access keys for this project**, and
above all none for the root user. A leaked key works until someone notices.

AWS has [two ways to sign up](https://docs.aws.amazon.com/accounts/latest/reference/sign-up-for-aws.html),
and they differ here.

**You sign in with Google, GitHub, Apple, Amazon or an AWS Builder ID** (AWS calls this "new"):

1. Open [AWS Settings](https://settings.aws.com) and turn on multi-factor authentication (MFA).
2. Choose your project, then **Overview** > **Additional Info**, and write down its **Region**.
   Your buckets can only be created there. Use it wherever this guide says `us-east-1`.

**You sign in as a root user with an email address** (AWS calls this "advanced"):

1. Sign in as root and
   [turn on MFA](https://docs.aws.amazon.com/IAM/latest/UserGuide/enable-mfa-for-root.html).
2. In the IAM console, create a user with console access. Attach the policy `AdministratorAccess`,
   because Terraform has to create roles and policies.
3. Sign out, sign in as that user and turn on MFA for it too. Leave the root user alone from now on.

Then, for both kinds of account:

```powershell
# Opens the browser. The session lasts up to 12 hours.
aws login --profile signin

# A second profile that asks the first one for fresh credentials whenever a program needs them.
# The Python code here cannot read an "aws login" session directly, but it can use this.
aws configure set credential_process "aws configure export-credentials --profile signin --format process" --profile data-monitor
aws configure set region us-east-1 --profile data-monitor

# Use that profile in this window, and check who you are.
$env:AWS_PROFILE = "data-monitor"
aws sts get-caller-identity
```

The last command shows your account number. If the `Arn` ends in `:root`, stop and sign in as the
other user. In every new window, set `$env:AWS_PROFILE` again. When the session has expired, run
`aws login --profile signin` again. `aws logout --profile signin` ends it early.

If you already use IAM Identity Center, use `aws configure sso --profile data-monitor` and
`aws sso login --profile data-monitor` instead. Setting it up only for this project is not worth
it: it needs an AWS Organization, and creating one ends the free plan on an "advanced" account.

## Step 2: Look up two GitHub numbers

GitHub gives every owner and repository a number that is never reused. The AWS role checks them, so
nobody can get in by registering an old name of yours.

```powershell
$repo = Invoke-RestMethod https://api.github.com/repos/OWNER/NAME
$repo.full_name    # github_repository, with the right capitals
$repo.owner.id     # github_owner_id
$repo.id           # github_repository_id
```

This works for public repositories. For a private one, install the GitHub command line
(`winget install --id GitHub.cli --exact`), run `gh auth login`, and replace the first line with
`$repo = gh api repos/OWNER/NAME | ConvertFrom-Json`.

## Step 3: Fill in your values

```powershell
cd infra
Copy-Item terraform.tfvars.example terraform.tfvars
notepad terraform.tfvars
```

Replace the four values that say `REPLACE`. If your region is not `us-east-1`, also remove the `#`
in front of `aws_region` and change it.

An account can hold only one sign-in provider for GitHub. Check whether yours already has one:

```powershell
aws iam list-open-id-connect-providers
```

If the list contains `token.actions.githubusercontent.com`, set `create_github_oidc_provider` to
`false`. Do not change it later: Terraform would then remove or duplicate the provider.

**If AWS will not give you CloudFront yet.** Some new accounts must be verified first, which can take
days. Add `use_cloudfront = false` to `terraform.tfvars`, and GitHub Pages serves the page for free
in the meantime. The measurements are still kept on AWS. Then, on GitHub, open **Settings** >
**Pages** and set **Source** to **GitHub Actions**. To move to CloudFront later, change the value to
`true`, then repeat steps 4 to 6.

## Step 4: Create everything

Still in `infra`:

```powershell
terraform init
terraform plan
terraform apply
```

`init` downloads the AWS provider. `plan` only shows what would happen: it should say that nothing
will be changed or destroyed. `apply` shows it again and waits for you to type `yes`. CloudFront
takes several minutes.

`init` also creates `.terraform.lock.hcl`, which records the exact provider version. Commit that
file. Do not commit `terraform.tfvars` or the state file. Git already ignores both.

## Step 5: Tell GitHub where things are

```powershell
terraform output github_actions_variables
```

On GitHub, open the repository's **Settings** > **Secrets and variables** > **Actions** >
**Variables** tab. Add all of them with **New repository variable**, without the quotation marks:

| Variable | What it is |
| --- | --- |
| `AWS_REGION` | Region of the buckets |
| `AWS_ROLE_ARN` | The role GitHub may use. Without it the hourly job is skipped. |
| `DATA_MONITOR_STORAGE` | Where measurements are kept, as `s3://...` |
| `DATA_MONITOR_HOST` | Who serves the page: `aws` or `github-pages` |
| `DATA_MONITOR_SITE_BUCKET` | Bucket of the page. Not used with GitHub Pages. |
| `DATA_MONITOR_DISTRIBUTION_ID` | The CloudFront distribution. Not used with GitHub Pages. |
| `DATA_MONITOR_CONTACT` | The repository's address, which contains your GitHub name. It is sent to the feeds, because [Wikimedia requires automated clients to give a contact](https://foundation.wikimedia.org/wiki/Policy:Wikimedia_Foundation_User-Agent_Policy). |

None of them is a secret, so they are variables and not secrets. They do contain your AWS account
number, which appears in the logs of a public repository. It gives nobody access.

With the GitHub command line you can set them all at once:

```powershell
$values = terraform output -json github_actions_variables | ConvertFrom-Json
foreach ($item in $values.PSObject.Properties) {
    gh variable set $item.Name --body $item.Value --repo OWNER/NAME
}
```

Then give the timer its waiting time. Every run sets a timer that starts the next one, and GitHub
does the waiting. Open **Settings** > **Environments** > **New environment**, call it `timer`, tick
**Wait timer** and enter `30` minutes. Or with the command line:

```powershell
gh api --method PUT repos/OWNER/NAME/environments/timer -F wait_timer=30
```

This is free for public repositories. Without it the timer stops with a message.

## Step 6: First run

Go back to the project folder. The usual amount of data for each feed is already committed. To
measure Wikimedia's again, which is optional and takes a few minutes, run this and commit the
result:

```powershell
cd ..
uv sync --locked
$env:DATA_MONITOR_CONTACT = "https://github.com/OWNER/NAME"
uv run data-monitor reference baselines --feed wikimedia
git add reference/baselines.json
git commit -m "Measure the Wikimedia baseline"
git push
```

The first run also fills in the last 48 hours, as far as it gets in eight minutes per feed. The next
runs do the rest.

Then on GitHub open **Actions** > **Monitor** > **Run workflow**. Until the first run has finished,
the page's address only shows an "AccessDenied" message. After that it runs every hour by itself.

## Check that it worked

1. The run on the **Actions** tab is green.
2. The page opens. `terraform output site_url`, run in `infra`, prints its address.
3. The data file has the right headers. Write `curl.exe`, because plain `curl` is something else in
   Windows PowerShell:

   ```powershell
   curl.exe -I https://YOUR-PAGE.cloudfront.net/data/status.json
   ```

   Look for `200`, `cache-control: public, max-age=60` and `strict-transport-security`.
4. Measurements are stored:

   ```powershell
   aws s3 ls s3://YOUR-DATA-BUCKET/raw/ --recursive --summarize
   ```

5. The README is up to date. Replace the address after **See it live** with that of your page, then
   commit and push.

Look again a few hours later to see that runs also start on their own.

## What to expect from the schedule

Two things start the monitor, so that it does not depend on one of them:

- **The timer.** Every run starts the workflow **Timer**, which waits 30 minutes and then starts the
  next run. There is only ever one timer.
- **GitHub's schedule**, at minutes 17 and 47. [GitHub does not promise to keep
  it](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule):
  runs can start late, and at busy times some are dropped. It is the way back if the timer ever breaks.

Whatever starts it, the monitor ends at once if this hour already has its page, so it works about once
an hour. On the **Actions** tab, most short Monitor runs are such starts.

- Hours that were missed are filled in by the next run, up to 48 hours back.
- In a public repository, scheduled workflows are switched off after 60 days without activity in the
  repository. The job `next` switches the schedule on again in every run, which is meant to prevent
  that. If it ever fails to, enable the workflow on the **Actions** tab.
- If nothing runs any more, start **Monitor** once by hand. That also sets a new timer.
- A red run does not mean that the page is wrong. It also turns red when the page is fine but the
  monitor could not see a feed any more, so that somebody looks. The log says which it was.

If runs stop for more than three hours, the page stays online and says that the monitor is late. If
a run fails, GitHub can
[email you](https://docs.github.com/en/actions/concepts/workflows-and-actions/notifications-for-workflow-runs).

## When the spending limit is reached

AWS Budgets attaches the policy `data-monitor-stop` to the job's role and sends an email. From then on
AWS refuses everything the job asks for, so runs turn red and the page says that the monitor is late.
Nothing is deleted.

- **It is not instant.** AWS updates its cost figures [up to three times a
  day](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-managing-costs.html), so
  the cost can end a little above the limit.
- **It blocks this job, not the account.** Storage goes on costing its cent or less a month. Anything
  else you run in the account counts towards the limit but is not stopped.
- **It ends by itself.** AWS [takes such a policy off
  again](https://aws.amazon.com/blogs/aws-cloud-financial-management/get-started-with-aws-budgets-actions/)
  when the next month starts.
- **To end it earlier**, find the cause first. Then open **Billing and Cost Management** >
  **Budgets** > `data-monitor-monthly`, and undo the action in its history. AWS then does not check
  the limit again that month, unless you also choose **Reset**.

## Pause it

On GitHub open **Actions** > **Monitor** > the **...** menu > **Disable workflow**. The timer then ends
by itself. To go on, choose **Enable workflow** and then **Run workflow**. While it is paused, the page stays online and storage costs less than a
cent a month.

## Remove everything

This deletes the measurement history for good. Hours that the feeds no longer offer cannot be
measured again.

1. Disable the workflow, as described above.
2. If you want to keep the history, copy it. Run this in the project folder. Git ignores `data`:

   ```powershell
   aws s3 sync s3://YOUR-DATA-BUCKET data/backup
   ```

3. In `infra/data.tf`, lift the guard. Change the first resource to:

   ```hcl
   resource "aws_s3_bucket" "data" {
     bucket        = local.data_bucket_name
     force_destroy = true

     lifecycle {
       prevent_destroy = false
     }
   }
   ```

4. In `infra`, run `terraform apply` first. Without it, `force_destroy` has no effect and AWS
   refuses to delete a bucket that still has files. Then:

   ```powershell
   terraform destroy
   ```

   Read the list before you type `yes`. If other projects in this account use GitHub's sign-in
   provider and Terraform created it here, they lose access too. In that case, run
   `terraform state rm "aws_iam_openid_connect_provider.github[0]"` after the apply and right before
   the destroy. Terraform then forgets the provider and leaves it in place.
5. Delete the six variables on GitHub.
6. Undo the change in `infra/data.tf`, so that the guard is there next time.
7. If you created an administrator user in step 1 and need it for nothing else, sign in as root and
   delete it. Terraform does not know about that user. `aws logout --profile signin` ends the
   session on your computer.

## Where Terraform keeps its notes

Terraform records what it created in `infra/terraform.tfstate`, on your computer. That is fine for
one person, and it means one thing less to set up.

- **Never commit it.** It contains your account number and email address, and state files can hold
  secrets in general. Git ignores it here.
- **Keep a private backup.** Losing it deletes nothing on AWS, but Terraform then no longer knows
  what it owns, and you would have to import or remove everything by hand.
- **With two or more people**, move it to an
  [S3 backend with `use_lockfile = true`](https://developer.hashicorp.com/terraform/language/backend/s3),
  so that two people cannot change things at the same moment.

Do not save plans with `terraform plan -out`. Those files hold the same details, and Git does not
ignore them.

## If something goes wrong

| What you see | What to do |
| --- | --- |
| The Monitor run is skipped | `AWS_ROLE_ARN` is missing, or the run was started on a branch other than `main`. |
| "The environment 'timer' has no waiting time" | Give it one (step 5). |
| "The repository variable ... is missing" | Add that variable (step 5). |
| "Not authorized to perform sts:AssumeRoleWithWebIdentity" | The name, capitals or numbers from step 2 do not match, or the repository was renamed. Correct `terraform.tfvars` and apply again. A repository created before 15 July 2026 must first switch on [immutable subject claims](https://docs.github.com/en/actions/reference/security/oidc#immutable-subject-claims). |
| "Your account must be verified before you can add ... CloudFront resources" | This happens on some new AWS accounts. Open a case with AWS Support, include the full message, and apply again once they have answered. Until then you can use GitHub Pages (step 3). |
| "EntityAlreadyExists" for the GitHub provider | Set `create_github_oidc_provider` to `false` (step 3). |
| "AccessDenied" while creating a bucket | On a "new" account, `aws_region` must be your project's region (step 1). |
| "AccessDenied ... with an explicit deny" in a Monitor run | The spending limit was reached. See [above](#when-the-spending-limit-is-reached). |
| "ExpiredToken" or "session has expired" | Run `aws login --profile signin` again. |
| Terraform finds no credentials | Set `$env:AWS_PROFILE = "data-monitor"` in this window. |
| "There are no baselines yet" | Commit `reference/baselines.json`. |
| Wikimedia is shown as unknown | The log of the run says why: no contact, no baseline yet (step 6), or Wikimedia refused the request. |
| A change to the page is not visible | Wait five minutes. Browsers and CloudFront keep copies that long. |

## Known limits

- GitHub Pages does not let a project choose its own headers. The page brings its main security
  rules along itself, but the rule that no other site may show it in a frame only works on CloudFront.
- The budget's stop reacts hours late, because AWS's cost figures lag behind. Forecast
  alerts need [about five weeks of history](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-best-practices.html).
- With the free `cloudfront.net` address, CloudFront still accepts old TLS versions. Requiring TLS
  1.2 needs your own domain and certificate.
- A file removed from `site/` stays in the site bucket, because the hourly job may not delete.
