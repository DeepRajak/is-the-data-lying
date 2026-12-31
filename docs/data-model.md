# Data model

How a raw measurement becomes a line on the public page. The descriptions of single columns live next to the code, in [_marts.yml](../dbt/models/marts/_marts.yml).

```mermaid
flowchart LR
    raw[("observations, one per line")] --> stg_o[stg_observations] --> fct_o[fct_observations]
    yml["contracts.json"] --> stg_c[stg_contracts]
    yml --> stg_l[stg_limits]
    base["baselines.json"] --> stg_b[stg_baselines]
    fct_o --> inputs[int_check_inputs]
    stg_c --> inputs
    stg_l --> inputs
    stg_b --> inputs
    fct_o --> avail[int_check_availability]
    inputs --> six["the 6 other checks"]
    avail --> results[fct_check_results]
    six --> results
    results --> hours[fct_hour_status]
    hours --> incidents[fct_incidents]
    hours --> feeds[dim_feed_status]
```

This is the main path. Small lookups, such as the list of checks in [checks.csv](../dbt/seeds/checks.csv), are left out.

## The layers

| Layer | Stored as | Job |
|---|---|---|
| Staging | views | Read the three inputs, and give every column a name and a type |
| Intermediate | views | Score the seven checks, one model each |
| Marts | tables | The results that the page is built from |

## Limits and usual amounts have periods

`stg_limits` and `stg_baselines` hold one row per feed **and period**, with `valid_from` and `valid_to`. `int_check_inputs` joins each hour to the row of its own time. This is a type 2 slowly changing dimension: changing a limit adds a period and leaves every older verdict alone.

## The result tables

| Table | One row for | Key |
|---|---|---|
| `fct_observations` | each feed and hour: what was measured | `observation_id` |
| `fct_check_results` | each observation and check, always all seven | `check_result_id` |
| `fct_hour_status` | each feed and hour: healthy, suspicious or broken | `observation_id` |
| `fct_incidents` | each run of two or more broken checked hours | `incident_id` |
| `dim_feed_status` | each feed in the contract: its status right now | `feed_id` |

`observation_id` is always `<feed_id>|<hour>`, for example `usgs|2026-12-31T12:00:00Z`.

## How it is tested

- **Unit tests** give each rule made-up rows and compare the outcome, including values exactly at a limit.
- **Column tests** check that keys are unique, required values are there and statuses are ones we know.
- **Whole-table tests** in [dbt/tests/](../dbt/tests) look for what those miss, such as a file that vanished without an error.

Any failure stops the run before anything is published.

## Query it yourself

After `uv run data-monitor run`, the tables are in `build/monitor.duckdb`. Start Python with `uv run python` and paste this to see each feed's average share of its usual amount per day:

```python
import duckdb

tables = duckdb.connect("build/monitor.duckdb", read_only=True)
tables.sql("""
    select feed_id, hour::date as day, round(avg(observed_value), 2) as share_of_usual
    from fct_check_results
    where check_name = 'volume'
    group by all
    order by all
""").fetchall()
```
