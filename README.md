# Is the Data Lying?

[![CI](https://github.com/DeepRajak/is-the-data-lying/actions/workflows/ci.yml/badge.svg)](https://github.com/DeepRajak/is-the-data-lying/actions/workflows/ci.yml)
[![Monitor](https://github.com/DeepRajak/is-the-data-lying/actions/workflows/monitor.yml/badge.svg)](https://github.com/DeepRajak/is-the-data-lying/actions/workflows/monitor.yml)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-blue.svg)](LICENSE)

**A public archive of GitHub activity still publishes a file every hour, right on time. But in the 48 hours to 31 December 2026, 09:00 UTC, even the fullest file held only 14% of the usual number of events, and 36 of the 48 held no code pushes at all. Would your pipeline have noticed?**

This project checks three well-known open data feeds every hour and says, on one public page, which of them are broken, late or missing data. It also publishes [how much it misses itself](#who-checks-the-checker).

**➜ See it live: [deeprajak.github.io/is-the-data-lying](https://deeprajak.github.io/is-the-data-lying/)**

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/page-dark.png">
  <img src="docs/images/page-light.png" alt="The public page. Its headline reads: Right now, GH Archive is broken. Below it, every feed has a line for the last 48 hours, and what is missing from GH Archive is shaded red.">
</picture>

*The page on 31 December 2026, with live data.*

**Built with** Python, dbt, DuckDB, Amazon S3, Terraform and GitHub Actions.

**Contents:** [What it found](#what-it-found-first) · [Who checks the checker?](#who-checks-the-checker) · [The feeds and checks](#the-feeds-and-the-checks) · [How it works](#how-it-works) · [Decisions](#decisions-worth-asking-me-about) · [Run it yourself](#run-it-yourself) · [Project layout](#project-layout) · [Known limits](#known-limits)

## What it found first

[GH Archive](https://www.gharchive.org/) is a third-party record of public GitHub activity, used in software research. I sampled one hour a week (Wednesdays, 15:00 UTC) from 31 December 2025 to 30 December 2026:

![Columns for one sampled hour a week over a year. They stay near 150,000 events until the end of July, swing wildly until October, and almost vanish after that.](docs/images/archive-year.png)

| Period | Events in the sampled hour | Push events |
|---|---:|---:|
| 31 Dec 2025 to 29 Jul 2026 (31 samples) | 111,549 to 167,850 | 84,201 to 153,552 |
| 5 Aug to 21 Oct 2026 (12 samples) | 898 to 156,367 | 0 to 142,446 |
| 28 Oct to 30 Dec 2026 (10 samples) | 2,638 to 5,805 | 0 |

One hour a week misses what happens in between. When I checked every hour from 29 to 31 December 2026, the files held 2,638 to 20,248 events. 11 of the 48 held more than 6,000, and 12 contained some pushes.

**Did the archive lose the events, or did GitHub get quieter?** I read GitHub's own public event feed for 20 minutes on 31 December 2026, and then looked for the same events in the archive. It had 65 of 3,616 recent events, about 2%. A first run an hour earlier, with a simpler comparison, found 32 of 3,703. So GitHub still publishes far more than the archive keeps.

The missing pushes are a different story. Every push that GitHub's feed showed me was at least 11 hours old by then, and half were older than a day. That may be why the archive has none, but I have not proven it. The numbers are in [reference/gharchive_capture.json](reference/gharchive_capture.json), and `uv run data-monitor reference gharchive-capture` measures them again.

A check that asks "did the file arrive?" passes every time. So this monitor also asks how much arrived, and whether a whole kind of record has vanished. It shows **what** changed. It does not claim to know **why**.

The samples are in [reference/gharchive_history.json](reference/gharchive_history.json), and `uv run data-monitor reference gharchive-history` measures them again.

## Who checks the checker?

A monitor that always says "healthy" looks exactly like one that works. So a [fault test](tests/fault_test.py) takes real healthy hours, breaks them on purpose, and sends them through the real collectors and the real SQL. Every push repeats it.

| What was broken | Called broken | Called suspicious | Missed |
|---|---:|---:|---:|
| 95% of the records are lost | 100% | – | – |
| 80% of the records are lost | 100% | – | – |
| The main kind of record vanishes | 100% | – | – |
| A required field gets another name | 100% | – | – |
| 2% of the records arrive twice | 100% | – | – |
| The data is 3 hours late | 100% | – | – |
| The file is new, but nothing in it is | 100% | – | – |
| The download stops halfway | 100% | – | – |
| An error page arrives instead of data | 100% | – | – |
| The server is down for two hours | 100% | – | – |
| A required field is empty in 2% of the records | 67% | 33% | – |
| The server is down for one check only | – | 100% | – |
| Half of the records are lost | – | 78% | 22% |
| An unknown field appears | – | 33% | 67% |
| 30% of the records are lost | – | 8% | 92% |
| 10% of the records are lost | – | – | 100% |
| Every record is there, but with nonsense in it | – | – | 100% |

It raised **no false alarms in 235 healthy samples** that were not used to set the usual amounts. Two honest limits:

- Small losses look like normal variation, and nonsense in complete records goes unseen.
- The healthy samples were read days or months later, when every late record was in. Live data is harder. On 31 December 2026 the monitor called USGS suspicious at 57% of its usual count, just under the 60% limit, and I cannot tell yet whether that is a quiet day or a fault. I left the limit alone.

[docs/design.md](docs/design.md#testing-the-monitor-itself) says what this test does not prove.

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

One failed check makes the hour **broken**, and a warning makes it **suspicious**. A single failed connection is only suspicious too, because it may be ours. Two broken checked hours in a row are an **incident**. The limits are in [contracts/feeds.yml](contracts/feeds.yml), so anyone can see and question them.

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
2. **Pull.** The results are copied next to dbt: one file per finished month, and the small files of the last days.
3. **Transform.** dbt and DuckDB score the checks, find the incidents and test the result.
4. **Export.** The results become one `status.json`, which must match its [schema](schemas/status.schema.json).
5. **Publish.** The page and its data are uploaded. If any of the monitor's own tests fails, the old page stays up.

GitHub Actions starts this every hour, and each run fills in hours that were missed in the last two days. Terraform describes everything on AWS. On a laptop, a folder takes the place of S3.

The measurements are kept on AWS and GitHub Pages serves the page. The Terraform files can also serve it through CloudFront, with one setting.

## Use the results

- **Hear about it:** the [news feed](https://deeprajak.github.io/is-the-data-lying/feed.xml) has a message when a feed breaks and one when it works again.
- **Ask before you load:** everything on the page is in one [status.json](https://deeprajak.github.io/is-the-data-lying/data/status.json) that a script can read first.
- **Show it:** each feed has a badge, such as `https://deeprajak.github.io/is-the-data-lying/badges/usgs.svg`.

## Decisions worth asking me about

- **Fixed baselines, not a rolling average.** After two months of low volume, a rolling average would call it normal. Baselines are committed files, so changing one takes a visible commit. A new one only applies from that day on, so it never rewrites past verdicts.
- **Measurements, not content.** Only counts, field names, category names and timings are stored. No usernames, titles or comments.
- **Safe to rerun.** One feed and hour always means one file, so a rerun never adds duplicates. A failed recheck never replaces a good result, and an outage stays on record after the feed is back.
- **Check, then publish.** If any test fails, the old page stays up, and it says so once it is out of date.
- **A blind monitor must be loud.** If a check crashes or a feed becomes unknown, the page still goes online, but the run fails and GitHub sends an email.
- **"Unknown" is a real answer.** A feed that has not been checked recently is never shown as healthy. If a server refuses this checker, or the checker itself crashes, the feed is not called broken for it.
- **No stored AWS keys.** GitHub gets short-lived access, only from this repository's main branch, with no permission to delete anything.
- **Small tools on purpose.** About 72 small files a day do not need Spark or Airflow.

## Run it yourself

You need [uv](https://docs.astral.sh/uv/). No AWS account and no API keys.

```
uv sync
uv run data-monitor run
uv run python -m http.server 8000 --directory build/site
```

Then open http://localhost:8000. The first run takes several minutes, because it also fills in the last two days. Later ones are much quicker.
Wikimedia asks automated clients for contact details, so that feed is skipped, and shown as "unknown", until you set `DATA_MONITOR_CONTACT` to a web page about your copy of the project.

Every push is checked on GitHub: the Python and dbt tests, the page's own tests, code style and the Terraform files. [docs/development.md](docs/development.md) shows how to run the same checks here.

## Project layout

| Path | What is in it |
|---|---|
| [contracts/](contracts/feeds.yml) | What each feed should look like, and every limit |
| [src/data_monitor/](src/data_monitor) | The Python pipeline, with one module per feed in `feeds/` |
| [dbt/](dbt) | The SQL models for the checks, statuses and incidents, with their tests |
| [schemas/](schemas) | The two file formats that other parts rely on |
| [reference/](reference) | The committed evidence: usual amounts, a year of GH Archive samples, the comparison with GitHub, the fault test |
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
- Usual amounts do not adjust for time of day, weekday or season, which is why losses of 30% or less mostly pass.
- "Unreachable" means unreachable from this checker. The feed may work for others.
- The limits are judgement calls based on small samples.

## What comes next

Load the damaged half of 2026 from GH Archive event by event, into partitioned Parquet with incremental dbt models, to show exactly which kinds of events disappeared and when.

## How it was built

I built this with Claude Code, an AI coding assistant. The measurements are real, and the commands that produced them are in this repository.

## Licence

[MIT](LICENSE). You may reuse the code if you keep the copyright notice.
