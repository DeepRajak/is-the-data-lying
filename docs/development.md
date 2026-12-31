# Development

You need [uv](https://docs.astral.sh/uv/). The page's tests also need [Node](https://nodejs.org/) 22.7 or newer, and the AWS files need [Terraform](https://developer.hashicorp.com/terraform/install) 1.17. Run everything from the project folder.

## The commands

`uv run data-monitor run` does all five steps. Each one can also be run alone:

| Command | What it does | What it writes |
|---|---|---|
| `collect` | Checks the feeds and stores the results | `data/raw/` |
| `pull` | Copies all results next to dbt, and keeps the monthly files up to date | `build/raw/`, `build/contracts.json`, `build/baselines.json` |
| `transform` | Builds and tests the tables with dbt | `build/monitor.duckdb` |
| `export` | Writes the page's data file and checks its format | `build/status.json` |
| `publish` | Puts the page together, and uploads it if a bucket is set | `build/site/` |

`data-monitor reference` measures the committed files in `reference/` again. Add `--help` to any command for its options.

## Settings

All of them are optional environment variables.

| Variable | Default | Meaning |
|---|---|---|
| `DATA_MONITOR_STORAGE` | `local:./data` | Where measurements are kept: `local:<folder>` or `s3://<bucket>` |
| `DATA_MONITOR_CONTACT` | none | A web page about your copy, sent to every feed. Wikimedia requires it. |
| `DATA_MONITOR_SITE_BUCKET` | none | The bucket to upload the page to. Without it, nothing is uploaded. |
| `DATA_MONITOR_DISTRIBUTION_ID` | none | The CloudFront distribution to refresh after an upload |

## Tests

GitHub runs these on every push to `main` and every pull request:

```
uv run ruff check .
uv run ruff format --check .
uv run pytest
node --test "tests/site/*.test.mjs"
terraform -chdir=infra fmt -check -recursive
terraform -chdir=infra init -backend=false
terraform -chdir=infra validate
```

Ordinary tests never use the network: `tests/conftest.py` makes any that try fail. A few that call the real feeds are left out unless you ask for them:

```
uv run pytest -m live
```

The slowest test, about a minute, breaks healthy data on purpose and checks that the published [fault test](../reference/fault_test.json) is still true. After a change to a check or a limit, look at what changed and publish the new numbers:

```
uv run python tests/fault_test.py
```

To see the page in every state without waiting for one to happen, run `uv run python tests/site/preview.py`. It uses made-up data and prints its address.

## Common changes

**Change a limit.** Edit [contracts/feeds.yml](../contracts/feeds.yml) and say why in the commit message. Move the old limits to `earlier_checks` in the same file, with the time until which they held, or every past hour is judged again by the new ones. Then repeat the fault test.

**Change a usual amount.** Run `data-monitor reference baselines --feed <id>` and commit the new file. The page explains how each one was measured, and that text comes from the same file. The old amount is kept under `earlier` and still applies to the hours before.

**Fill in hours from more than two days ago.** Run `data-monitor collect --hours <n>`, then `data-monitor pull --rebuild` once, because the monthly files already cover those days.

**Measure again whether GH Archive loses events.** Run `data-monitor reference gharchive-capture` with a GitHub token in `GITHUB_TOKEN`. It has to wait for the archive's next file, so it can take over an hour.

**Add a feed.**

1. Describe it in `contracts/feeds.yml`.
2. Write its module in `src/data_monitor/feeds/`. The file `__init__.py` there lists the parts it must have. Add it to `FEEDS`.
3. Add its id to the `feed_id` list in `schemas/observation.schema.json`.
4. Add a sampling plan to `PLANS` in `src/data_monitor/reference.py`, then measure its baseline.
5. Write tests against made-up answers, as in `tests/test_usgs.py`.

## House rules

- Every module, class and function in `src/` says what it is for, and so does every column of the result tables. The checks above fail otherwise.
- A comment explains why, not what.
- Never commit `terraform.tfvars` or a Terraform state file. Git ignores both.
