# Design: Is the Data Lying?

A public page that shows which well-known open data feeds are broken, late or missing data right now. Release 1 covers three feeds and answers one question: **can I trust this feed at the moment?**

## What the real data taught us

These were measured on 31 December 2026, before and while writing the collectors. They shaped the checks.

| Finding | Design decision |
|---|---|
| GH Archive still publishes a file every hour, about 5 minutes after the hour ends. The file just holds far fewer events than a year ago. | "Is the file there?" is not enough. Every feed gets a volume check. |
| In weekly samples, the archive held about 110,000 to 168,000 events an hour until the end of July 2026, and swung wildly from August. Every weekly sample since 28 October is under 6,000, though hours in between have reached about 20,000. | Baselines are **fixed and committed**, never a rolling average. After two months, a rolling average would call the new level normal. |
| Push events were about two thirds of the archive a year ago. No weekly sample since 28 October contains a single one. | A category check fails when an expected kind of record vanishes. |
| Wikimedia's stream can be replayed from a past time (about 9 days were available). | Each hour is measured over an exact window of event time, so it can be rechecked and backfilled. |
| Wikimedia sends artificial "canary" events, and mixes a busy data centre with a nearly idle one whose whole backlog arrives first in a replay. | Canary events are dropped. Only events from the five minutes just after the window count as proof that it has ended, so the idle data centre's later events cannot stop the reader early. |
| Wikimedia refuses automated clients that give no contact details (HTTP 403), as its robot policy says. | A contact link is required for that feed. Without one it is not called at all, and shows as unknown. |
| Wikimedia connections sometimes stall. | Every request has a timeout and retries. A failed check is recorded, not skipped. One failed hour alone is only suspicious. |
| The USGS file is made again every minute, whether or not anything new is in it. In December 2026 the longest pause between two earthquakes was 50 minutes. | The age of the newest earthquake is checked as well, with a first limit of 3 hours. |

## Flow

```
3 public feeds
   | collect    one small JSON "observation" per feed per hour (counts and timings only)
   v
raw store       S3 in production, ./data on a laptop
   | pull       monthly files plus the small files of the last days, next to dbt
   v
dbt + DuckDB    clean -> score 7 checks -> feed status -> incidents, all tested
   | export     only runs if every dbt test passed
   v
status.json     validated against a schema
   | publish
   v
static page     S3 + CloudFront, or GitHub Pages; stays up when the pipeline is down
```

GitHub Actions runs this every hour. Nothing is always on, so there is nothing to patch and very little to pay for.

**Two kinds of failure, two kinds of noise.** If the results themselves cannot be trusted (a dbt test or a schema fails), nothing is published. If the monitor is partly blind (a check crashed, a feed became unknown, no feed could be reached, a stored file is damaged), the page is published because it is still true, and then the run fails so that GitHub sends an email.

## Rules every part follows

1. **Store measurements, not content.** Observations hold counts, field names, category names and timings. No usernames, titles, comments or event bodies are stored.
2. **One key per feed per hour.** `observation_id = <feed_id>|<hour>`. A rerun replaces the same file, so it never creates duplicates.
3. **A failure is data.** If a feed cannot be read, an observation says so. A failed recheck never replaces an earlier `ok` observation, and an hour that was `unreachable` when it was live keeps that result after the feed is back. Otherwise reading old hours later would erase the outage.
4. **Check before publishing.** If dbt or schema validation fails, the old page stays up.
5. **The past stays as it was judged.** Limits and usual amounts have periods. An hour is judged by the ones of its own time, so changing a limit today never rewrites last month.
6. **Admit when we don't know.** If a server refuses this checker (HTTP 401, 403, 429 and the like), or the checker itself crashes, nothing is stored: neither says anything about the feed. A feed without a baseline is not checked at all. If a feed's newest hour is older than its `max_age_hours`, its status is `unknown`, not healthy. If the page itself is old, it says so. The browser applies both limits too, for a page that was left open.
7. **All times are UTC**, written as `YYYY-MM-DDTHH:MM:SSZ`.

## Shared formats

- `contracts/feeds.yml`: expected fields, categories and thresholds. The only place thresholds live.
- `schemas/observation.schema.json`: what collectors write.
- `schemas/status.schema.json`: what the page reads.
- [data-model.md](data-model.md): the tables between the two.
- `reference/baselines.json`: `{"version": 1, "feeds": [{"feed_id", "baseline_count", "note", "sampled_at", "samples": [{"hour", "record_count"}]}]}`. `baseline_count` is the median of the samples.
- `reference/gharchive_history.json`: `{"version": 1, "sampled_at", "samples": [{"hour", "record_count", "push_count"}]}`, one hour a week.

### Raw store layout

`raw/feed=<feed_id>/date=<YYYY-MM-DD>/hour=<HH>.json`, holding one observation object each. `date` and `hour` come from the observation's `hour`.

`raw/months/<YYYY-MM>.json.gz` repeats all observations of the month's finished days, one per line. A day is finished after three days, because `collect` fills in missing hours up to two days back. So a run reads one file per month and about 290 small ones, however long the monitor has been running. The small files are never deleted, and `data-monitor pull --rebuild` makes the monthly files from them again.

### Working folder

`build/` is disposable. `data-monitor pull` recreates `build/raw/<YYYY-MM>.json` (one observation per line), `build/contracts.json` (the YAML as JSON), `build/baselines.json`. dbt writes `build/monitor.duckdb`. Export writes `build/status.json`. Publish assembles `build/site/`.

## What each feed measures

| Feed | Logical `hour` | Window | Count | `delay_seconds` |
|---|---|---|---|---|
| `gharchive` | the archive file's hour | that hour | valid records in the file | `Last-Modified` minus the window's end |
| `wikimedia` | the hour being sampled | first 60 seconds of the hour, by `meta.dt` | non-canary events | live only: now minus the newest event's `meta.dt` on a fresh connection |
| `usgs` | the hour of the check | the 24 hours to the feed's `generated` time | features in `all_day.geojson` | live only: now minus `metadata.generated` |

- **gharchive** URL: `https://data.gharchive.org/YYYY-MM-DD-H.json.gz` (hour not zero-padded). A 404 before the contract's failure limit for lateness (2 hours after the hour's end) means "not due yet" and writes nothing. After that it is `missing`.
- **wikimedia** URL: `https://stream.wikimedia.org/v2/stream/recentchange?since=<window start minus 5 s>`, server-sent events. Stop after 300 non-canary events from the five minutes just after the window, or at a deadline. One connection at a time, with a pause between requests, as the robot policy asks. If the deadline comes first, the window is incomplete: treat it as a failed attempt. A live connection that stays silent makes the hour `unreachable`, even if the replay worked.
- **usgs** live URL: `https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/all_day.geojson`. Backfill uses `https://earthquake.usgs.gov/fdsnws/event/1/query?format=geojson&starttime=&endtime=` for the 24 hours up to the end of the hour, and has no delay.

`collect` looks at the last 48 hours and skips any already stored as `ok`, so missed runs repair themselves. Once a feed cannot be reached or refuses, or after 8 minutes, its remaining hours are left to the next run.

## The seven checks

| Name | Label | Passes when |
|---|---|---|
| `availability` | Reachable | `fetch_status` is `ok` |
| `freshness` | On time | `delay_seconds` is within limits, and for USGS also the age of the newest earthquake |
| `volume` | Normal amount | count / baseline is between the low and high limits |
| `categories` | All kinds present | every expected category appears at least once |
| `completeness` | Fields filled in | share of records missing a required field is low |
| `duplicates` | No repeats | share of repeated ids is low |
| `schema` | Expected shape | no required field is missing from every record (`fail`), no unknown field appeared (`warn`), no unreadable records (`warn`) |

Results are `pass`, `warn`, `fail` or `not_measured`. If a fetch failed, only `availability` is scored and the rest are `not_measured`.

Limits: a value **at** a limit does not trip it. `volume` uses `count / baseline < low` and `> high`; the others use `>`.

**Hour status:** any `fail` gives `broken`, except that a single `unreachable` hour between reachable ones is only `suspicious`; otherwise any `warn` gives `suspicious`; otherwise `healthy`.
**Feed status:** the status of its newest stored hour, or `unknown` if there is none or it is older than `max_age_hours` (from the end of that hour to the run time).
**Incident:** two or more checked hours in a row with status `broken`. It ends at the first later hour that is not broken. A gap in checking up to `max_age_hours` neither starts nor ends one. After a longer gap the old incident is closed with "end not known", and later trouble is a new one.

## Testing the monitor itself

`tests/fault_test.py` rebuilds what each server would send for real healthy hours, damages it in 17 known ways, and sends it through the real collectors and the real dbt project. The results, misses included, are in `reference/fault_test.json`, on the page and in the README. A test repeats all of it on every push and fails if the published numbers are no longer true.

What the test does not prove: the records are made up in the real shape, with only their number and kinds taken from real hours. The healthy samples were not used for the usual amounts, but the lower volume limits for Wikimedia and USGS were chosen after looking at them, so their share of false alarms is a little flattering. All healthy samples were read well after the fact, while the hourly run reads USGS live, and networks can add earthquakes later. Two live counts from 31 December were read again: 0 of 219 had been added after 4 hours, and 3 of 202 after about 1.5 hours. Slower additions, over days, were not measured. The USGS count also slid through December, from about 360 a day to about 230, so a `suspicious` there may be a quiet spell and not a fault.

## Why these tools

- **DuckDB instead of Athena or Spark.** The monitor stores about 72 tiny files a day. The heavy part, reading up to 170,000 events for one archive hour, is streamed by Python and never held in memory.
- **GitHub Actions instead of Airflow.** One hourly job with no dependencies between runs does not need a scheduler to look after.
- **A static page.** It loads fast, costs almost nothing and survives a pipeline failure.

## Known limits

- Wikimedia is judged on one minute per hour. A problem in the other 59 can be missed.
- A loss of 30% or less mostly passes as normal variation, and wrong content in complete records is not noticed at all. The fault test measures both.
- Volume limits are judgement calls, based on small samples. They are listed in the contract so they can be argued with.
- Baselines do not adjust for time of day, weekday or season.
- "Unreachable" means unreachable from our checker. The feed may work for others.
- The monitor shows **what** changed. It does not claim to know **why**.
