# Is the Data Lying?

[![CI](https://github.com/DeepRajak/is-the-data-lying/actions/workflows/ci.yml/badge.svg)](https://github.com/DeepRajak/is-the-data-lying/actions/workflows/ci.yml)
[![Monitor](https://github.com/DeepRajak/is-the-data-lying/actions/workflows/monitor.yml/badge.svg)](https://github.com/DeepRajak/is-the-data-lying/actions/workflows/monitor.yml)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-blue.svg)](LICENSE)

**A public archive of GitHub activity still publishes a file every hour, right on time. But in the 48 hours to 31 December 2026, 09:00 UTC, even the fullest file held only 14% of the usual number of events, and 36 of the 48 held no code pushes at all. Would your pipeline have noticed?**

This project watches well-known open data feeds and shows, on one public page, which of them can be trusted right now.

> **Status:** release 1. All three feeds are checked, and it runs on a laptop today. The public page is waiting for AWS to verify a new account.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/page-dark.png">
  <img src="docs/images/page-light.png" alt="The public page. Its headline reads: Right now, 1 of 3 feeds is broken. Below it, GH Archive is marked Broken, with 3,404 events against a usual 146,028.">
</picture>

*The page on 31 December 2026, built from live data on a laptop.*

**Built with** Python, dbt, DuckDB, Amazon S3, Terraform and GitHub Actions.

**Contents:** [What it found](#what-it-found-first) · [The feeds and checks](#the-feeds-and-the-checks) · [How it works](#how-it-works) · [Decisions](#decisions-worth-asking-me-about) · [Run it yourself](#run-it-yourself) · [Project layout](#project-layout) · [Known limits](#known-limits)

## What it found first

[GH Archive](https://www.gharchive.org/) is a third-party archive that many tutorials and pipelines use. I sampled one hour a week (Wednesdays, 15:00 UTC) from 31 December 2025 to 30 December 2026:

![Columns for one sampled hour a week over a year. They stay near 150,000 events until the end of July, swing wildly until October, and almost vanish after that.](docs/images/archive-year.png)

| Period | Events in the sampled hour | Push events |
|---|---:|---:|
| 31 Dec 2025 to 29 Jul 2026 (31 samples) | 111,549 to 167,850 | 84,201 to 153,552 |
| 5 Aug to 21 Oct 2026 (12 samples) | 898 to 156,367 | 0 to 142,446 |
| 28 Oct to 30 Dec 2026 (10 samples) | 2,638 to 5,805 | 0 |

One hour a week misses what happens in between. When I checked every hour from 29 to 31 December 2026 (`collect --backfill --hours 48`), the files held 2,638 to 20,248 events. 11 of the 48 held more than 6,000, and 12 contained some pushes.

A check that asks "did the file arrive?" passes every time. So this monitor also asks how much arrived, and whether a whole kind of record has vanished. It shows **what** changed. It does not claim to know **why**.

The samples are in [reference/gharchive_history.json](reference/gharchive_history.json), and `uv run data-monitor reference gharchive-history` measures them again.

## The feeds and the checks

| Feed | What is measured each hour |
|---|---|
| [GH Archive](https://www.gharchive.org/) | The whole hourly file |
| [Wikimedia recent changes](https://stream.wikimedia.org/) | The first minute of the hour, replayed from the live stream |
| [USGS earthquakes](https://earthquake.usgs.gov/earthquakes/feed/) | The past 24 hours of earthquakes |

Every hour of every feed gets the same seven checks:

| Check | The question it asks |
|---|---|
| Reachable | Could the feed be read at all? |
| On time | How far behind is the data? |
| Normal amount | How does the count compare with the usual amount? |
| All kinds present | Has a whole kind of record vanished? |
| Fields filled in | Are required fields empty? |
| No repeats | Does the same record appear twice? |
| Expected shape | Have fields disappeared, or new ones appeared? |

One failed check makes the hour **broken**, and a warning makes it **suspicious**. Two broken hours in a row are an **incident**. The limits are in [contracts/feeds.yml](contracts/feeds.yml), so anyone can see and question them.

![The seven checks for GH Archive. It is reachable, on time and well formed, but two checks fail: Normal amount and All kinds present.](docs/images/checks.png)

*Five of the seven checks pass. A monitor that only had those five would call this feed healthy.*

## How it works

```mermaid
flowchart LR
    feeds["3 public feeds"] -->|collect| raw[("Raw store<br/>Amazon S3")]
    raw -->|pull| dbt["dbt + DuckDB<br/>7 checks, incidents, tests"]
    dbt -->|"export, only if<br/>every test passed"| status["status.json"]
    status -->|publish| page["Public page"]
```

1. **Collect.** Python reads each feed and stores one small JSON file of counts and timings per feed per hour.
2. **Pull.** The last 14 days of those files are copied next to dbt.
3. **Transform.** dbt and DuckDB score the checks, find the incidents and test the result.
4. **Export.** The results become one `status.json`, which must match its [schema](schemas/status.schema.json).
5. **Publish.** The page and its data are uploaded. If any earlier step fails, the old page stays up.

GitHub Actions runs this every hour, and Terraform describes everything on AWS. On a laptop, a folder takes the place of S3.

The page is meant to be served from S3 through CloudFront. AWS has to verify a new account before it may use CloudFront, so for now GitHub Pages serves it. One Terraform setting, `use_cloudfront`, switches between the two.

## Decisions worth asking me about

- **Fixed baselines, not a rolling average.** After two months of low volume, a rolling average would call it normal. Baselines are committed files, so changing one takes a visible commit.
- **Measurements, not content.** Only counts, field names, category names and timings are stored. No usernames, titles or comments.
- **Safe to rerun.** One feed and hour always means one file, so a rerun never adds duplicates. A failed recheck never replaces a good result, and an outage stays on record after the feed is back.
- **Check, then publish.** If any test fails, the old page stays up, and it says so once it is out of date.
- **"Unknown" is a real answer.** A feed that has not been checked recently is never shown as healthy. If a server refuses this checker, or the checker itself crashes, the feed is not called broken for it.
- **No stored AWS keys.** GitHub gets short-lived access, only from this repository's main branch, with no permission to delete anything.
- **Small tools on purpose.** About 72 small files a day do not need Spark or Airflow. They come in when replaying months of archive files makes them useful.

## Run it yourself

You need [uv](https://docs.astral.sh/uv/). No AWS account and no API keys.

```
uv sync
uv run data-monitor run
uv run python -m http.server 8000 --directory build/site
```

Then open http://localhost:8000. It works on a phone as well:

<img src="docs/images/phone.png" width="280" alt="The top of the page on a phone, with the same headline and the GH Archive result.">

Wikimedia asks automated clients for contact details, so that feed is skipped, and shown as "unknown", until you set `DATA_MONITOR_CONTACT` to a web page about your copy of the project.

Every push is checked on GitHub: the Python and dbt tests, the page's own tests, code style and the Terraform files. [docs/development.md](docs/development.md) shows how to run the same checks here.

## Project layout

| Path | What is in it |
|---|---|
| [contracts/](contracts/feeds.yml) | What each feed should look like, and every limit |
| [src/data_monitor/](src/data_monitor) | The Python pipeline, with one module per feed in `feeds/` |
| [dbt/](dbt) | The SQL models for the checks, statuses and incidents, with their tests |
| [schemas/](schemas) | The two file formats that other parts rely on |
| [reference/](reference) | The committed usual amounts, and a year of GH Archive samples |
| [site/](site) | The public page: plain HTML, CSS and JavaScript, with nothing to build |
| [infra/](infra) | Terraform for everything on AWS |
| [tests/](tests) | Tests for all of the above |
| [.github/workflows/](.github/workflows) | The checks on every push, and the hourly run |

| Guide | Read it to |
|---|---|
| [docs/design.md](docs/design.md) | See the reasons behind each rule, and exactly how each feed is measured |
| [docs/data-model.md](docs/data-model.md) | Find your way around the tables, or query them yourself |
| [docs/development.md](docs/development.md) | Run the tests, change a limit or add a feed |
| [docs/aws-setup.md](docs/aws-setup.md) | Put your own copy online, with costs worked out |

## Known limits

- Wikimedia is judged on one minute per hour, so a problem in the other 59 can be missed.
- For USGS, "on time" is the age of the file, not of the newest earthquake. If new earthquakes stopped arriving, only the falling 24-hour count would show it, which can take half a day.
- After an outage, the hours in which a feed could not be reached keep that result. Their counts are not filled in later.
- Baselines do not adjust for time of day, weekday or season.
- "Unreachable" means unreachable from this checker. The feed may work for others.
- The limits are judgement calls based on small samples.

## What comes next

1. Replay months of archive files with Spark, and store them as Iceberg tables.
2. Inject faults on purpose and publish how many the monitor catches, including misses.
3. Test how often an AI analyst gives confident wrong answers about this data.

## How it was built

I built this with Claude Code, an AI coding assistant. The measurements are real, and the commands that produced them are in this repository.

## Licence

[MIT](LICENSE). You may reuse the code if you keep the copyright notice.
