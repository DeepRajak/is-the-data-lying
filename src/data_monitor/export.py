"""Turn the dbt tables into status.json, the one file that the public page reads."""

import json
import os
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
from jsonschema import Draft202012Validator

from data_monitor.config import (
    CAPTURE_PATH,
    FAULT_TEST_PATH,
    HISTORY_PATH,
    ROOT,
    MonitorError,
)
from data_monitor.observation import format_time

STATUS_SCHEMA_PATH = ROOT / "schemas" / "status.schema.json"

HISTORY_DAYS = 14
# The job runs every hour, so the page only calls itself late after a few runs have been missed.
STALE_AFTER = timedelta(hours=3)
# "transform" and "export" can be run as two commands, but not hours apart: a feed that was healthy
# when the tables were built may be too old to judge by now.
MAX_TABLE_AGE = timedelta(hours=1)

STATUSES = ["healthy", "suspicious", "broken", "unknown"]


def export_status(
    db_path: Path,
    status_path: Path,
    as_of: datetime,
    history_path: Path = HISTORY_PATH,
    capture_path: Path = CAPTURE_PATH,
    fault_test_path: Path = FAULT_TEST_PATH,
) -> dict:
    """Write status.json and return its content. If it is not valid, raise and write nothing."""
    if not db_path.exists():
        raise MonitorError(f"There is no {db_path.name} yet. Run 'data-monitor transform' first.")

    with duckdb.connect(str(db_path), read_only=True) as db:
        refuse_old_tables(db, as_of)
        feeds = read_feeds(db, as_of)
        incidents = read_incidents(db)

    status = {
        "schema_version": 1,
        "generated_at": format_time(as_of),
        "stale_after": format_time(as_of + STALE_AFTER),
        "history_days": HISTORY_DAYS,
        "totals": {name: sum(feed["status"] == name for feed in feeds) for name in STATUSES},
        "feeds": feeds,
        "incidents": incidents,
        "archive_history": read_archive_history(history_path),
        "archive_capture": read_capture(capture_path),
        "fault_test": read_fault_test(fault_test_path),
    }

    schema = json.loads(STATUS_SCHEMA_PATH.read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(status)
    # NaN is a number to Python and to the schema, but a browser cannot read it, so refuse it.
    write_atomically(status_path, json.dumps(status, ensure_ascii=False, allow_nan=False))
    return status


def refuse_old_tables(db: duckdb.DuckDBPyConnection, as_of: datetime) -> None:
    """The tables outlive a failed run. Never publish an old judgement with a new time on it."""
    [judged_at] = db.execute("select max(judged_at) from dim_feed_status").fetchone()
    if judged_at and abs(as_of - judged_at.replace(tzinfo=UTC)) > MAX_TABLE_AGE:
        raise MonitorError(
            f"The tables were built for {judged_at:%Y-%m-%d %H:%M} UTC, which is not this run. "
            "Run 'data-monitor transform' again."
        )


def read_feeds(db: duckdb.DuckDBPyConnection, as_of: datetime) -> list[dict]:
    """Every feed in the contract, in the contract's order, with its checks and history."""
    feeds = query(
        db,
        """
        select feed_id as id, feed_name as name, description, homepage, unit, status, summary,
            last_hour, last_checked_at, valid_until,
            record_count, baseline_count, baseline_note, volume_ratio
        from dim_feed_status
        order by feed_order
        """,
    )
    # A feed that was never checked has no results, but the page still gets all seven checks.
    checks = query(
        db,
        """
        select feeds.feed_id, checks.check_name as name, checks.check_label as label,
            coalesce(results.result, 'not_measured') as result,
            coalesce(results.detail, 'We have no recent checks of this feed') as detail
        from dim_feed_status as feeds
        cross join checks
        left join fct_check_results as results
            on feeds.observation_id = results.observation_id
            and checks.check_name = results.check_name
        order by checks.check_order
        """,
    )
    first_hour = as_of.astimezone(UTC).replace(tzinfo=None) - timedelta(days=HISTORY_DAYS)
    history = query(
        db,
        """
        select hours.feed_id, hours.hour, hours.status, observations.record_count
        from fct_hour_status as hours
        join fct_observations as observations using (observation_id)
        where hours.hour >= ?
        order by hours.hour
        """,
        [first_hour],
    )

    checks_of, history_of = group_by_feed(checks), group_by_feed(history)
    for feed in feeds:
        feed["checks"] = checks_of[feed["id"]]
        feed["history"] = history_of[feed["id"]]
    return feeds


def read_incidents(db: duckdb.DuckDBPyConnection) -> list[dict]:
    """Newest first."""
    return query(
        db,
        """
        select incidents.feed_id, feeds.feed_name, incidents.started_at, incidents.ended_at,
            incidents.end_is_known, incidents.started_before_history,
            incidents.hours_broken, incidents.failed_checks
        from fct_incidents as incidents
        join dim_feed_status as feeds using (feed_id)
        order by incidents.started_at desc, feeds.feed_order
        """,
    )


def read_archive_history(path: Path) -> list[dict]:
    """The committed year of weekly GH Archive samples, oldest first."""
    if not path.exists():
        # The page can still say which feeds to trust without this chart, so carry on, but say so.
        print(f"There is no {path.name}, so the page will have no GH Archive history.")
        return []
    samples = json.loads(path.read_text(encoding="utf-8"))["samples"]
    return sorted(samples, key=lambda sample: sample["hour"])


def read_capture(path: Path) -> dict | None:
    """How many of GitHub's own events reached the archive. None if that was never measured."""
    if not path.exists():
        return None
    capture = json.loads(path.read_text(encoding="utf-8"))
    return {key: capture[key] for key in ("watched_from", "published", "archived")}


def read_fault_test(path: Path) -> dict | None:
    """What the monitor noticed when healthy data was broken on purpose, over all feeds together."""
    if not path.exists():
        return None

    def total(feeds: list[dict]) -> dict:
        names = ("tried", "broken", "suspicious", "healthy")
        return {name: sum(feed[name] for feed in feeds) for name in names}

    test = json.loads(path.read_text(encoding="utf-8"))
    return {
        "healthy": total(test["healthy"]),
        "faults": [{"label": fault["label"], **total(fault["feeds"])} for fault in test["faults"]],
    }


def query(db: duckdb.DuckDBPyConnection, sql: str, parameters: list | None = None) -> list[dict]:
    """Run a query and return one dictionary per row, with every time as text."""
    result = db.execute(sql, parameters or [])
    names = [column[0] for column in result.description]
    return [
        {name: time_as_text(value) for name, value in zip(names, row, strict=True)}
        for row in result.fetchall()
    ]


def time_as_text(value: object) -> object:
    """Format a time the way status.json wants it. Any other value is returned as it is."""
    # DuckDB returns our UTC times without a time zone, which Python would take for local time.
    return format_time(value.replace(tzinfo=UTC)) if isinstance(value, datetime) else value


def group_by_feed(rows: list[dict]) -> dict[str, list[dict]]:
    """Split rows by their feed_id, which is removed from each row."""
    groups = defaultdict(list)
    for row in rows:
        groups[row.pop("feed_id")].append(row)
    return groups


def write_atomically(path: Path, text: str) -> None:
    """Write beside the target, then swap. A reader sees the old file or the new one, never half."""
    path.parent.mkdir(parents=True, exist_ok=True)
    unfinished = path.with_name(f"{path.name}.tmp")
    unfinished.write_text(text, encoding="utf-8", newline="\n")
    os.replace(unfinished, path)
