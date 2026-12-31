"""End to end: raw files in, `dbt build`, status.json out.

The rules of each check have their own unit tests inside the dbt project, and those run here too.
These tests are about the whole chain, and about bad data stopping it.
"""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest
import yaml

from data_monitor.export import export_status
from fixtures.raw_builder import (
    BASELINES,
    ROOT,
    categories,
    failed_observation,
    observation,
    timestamp,
    write_build_folder,
    write_observation,
)

AS_OF = datetime(2026, 12, 31, 12, 20, tzinfo=UTC)
MARTS_DOCS = ROOT / "dbt" / "models" / "marts" / "_marts.yml"
CHECK_NAMES = [
    "availability",
    "freshness",
    "volume",
    "categories",
    "completeness",
    "duplicates",
    "schema",
]


def hours_ago(hours: int) -> datetime:
    """The start of an hour, counted back from the hour that AS_OF falls in."""
    return AS_OF.replace(minute=0) - timedelta(hours=hours)


def write_three_troubled_feeds(build_dir: Path) -> None:
    """GH Archive runs dry, Wikimedia has recovered, and USGS has just stopped answering."""
    nearly_empty = {
        "record_count": 2_638,
        "category_counts": categories(
            {"PullRequestEvent": 1_500, "CreateEvent": 900, "WatchEvent": 238}
        ),
    }
    too_few = {"record_count": 100, "category_counts": categories({"edit": 98, "log": 2})}

    observations = [observation("gharchive", hours_ago(n)) for n in range(7, 30)]
    # Nobody checked the hour that started 4 hours ago
    observations += [
        observation("gharchive", hours_ago(n), **nearly_empty) for n in (6, 5, 3, 2, 1)
    ]

    # Two broken hours in a row are an incident. The single one 10 hours ago is not.
    broken = (20, 19, 10)
    observations += [observation("wikimedia", hours_ago(n), **too_few) for n in broken]
    observations += [
        observation("wikimedia", hours_ago(n)) for n in range(1, 30) if n not in broken
    ]

    observations += [observation("usgs", hours_ago(n)) for n in (3, 2)]
    observations += [failed_observation("usgs", hours_ago(n)) for n in (1, 0)]
    write_build_folder(build_dir, observations)


def write_three_quiet_feeds(build_dir: Path) -> None:
    """GH Archive was last checked too long ago, Wikimedia never, and USGS has no baseline."""
    write_build_folder(
        build_dir,
        [
            observation("gharchive", hours_ago(8)),
            observation("gharchive", hours_ago(7)),
            observation("usgs", hours_ago(1), mode="backfill", delay_seconds=None),
        ],
        baselines={"gharchive": BASELINES["gharchive"], "wikimedia": BASELINES["wikimedia"]},
    )


def write_a_repeated_key(build_dir: Path) -> None:
    """One observation is stored twice, the second time in the file of another hour."""
    write_build_folder(build_dir, [observation("usgs", hours_ago(1))])
    write_observation(build_dir, observation("usgs", hours_ago(1)), stored_as=hours_ago(2))


def write_an_odd_file(build_dir: Path) -> None:
    """One file has text where a number belongs."""
    write_build_folder(build_dir, [observation("usgs", hours_ago(2))])
    path = write_observation(build_dir, observation("usgs", hours_ago(1)))
    content = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**content, "record_count": "plenty"}), encoding="utf-8")


def write_an_empty_file(build_dir: Path) -> None:
    """One file has nothing in it. DuckDB reads that as "no rows", not as an error."""
    write_build_folder(build_dir, [observation("usgs", hours_ago(2))])
    path = write_observation(build_dir, observation("usgs", hours_ago(1)))
    path.write_text("", encoding="utf-8")


def run_dbt(build_dir: Path, *options: str) -> subprocess.CompletedProcess:
    """The pipeline's own command. Only dbt's working files are kept out of the project folder."""
    variables = {"as_of": timestamp(AS_OF), "build_dir": build_dir.as_posix()}
    command = [sys.executable, "-m", "dbt.cli.main", "build", "--project-dir", "dbt"]
    command += ["--profiles-dir", "dbt", "--vars", json.dumps(variables), *options]
    environment = {
        **os.environ,
        "DATA_MONITOR_DB_PATH": (build_dir / "monitor.duckdb").as_posix(),
        "DBT_TARGET_PATH": str(build_dir / "target"),
        "DBT_LOG_PATH": str(build_dir / "logs"),
    }
    return subprocess.run(
        command, cwd=ROOT, env=environment, capture_output=True, encoding="utf-8", timeout=300
    )


@pytest.fixture(scope="module")
def builds(tmp_path_factory) -> dict[str, SimpleNamespace]:
    """Every build these tests need. They run side by side, because each takes several seconds."""
    # The dbt unit tests do not depend on the data, so running them once is enough.
    only_data_tests = ["--exclude-resource-type", "unit_test"]
    plans = {
        "troubled": (write_three_troubled_feeds, []),
        "quiet": (write_three_quiet_feeds, only_data_tests),
        "repeated key": (write_a_repeated_key, only_data_tests),
        "odd file": (write_an_odd_file, only_data_tests),
        "empty file": (write_an_empty_file, only_data_tests),
    }

    # The real project folder has a space in its name too. The quote and the brackets are there
    # because they mean something in SQL and in file patterns.
    parent = tmp_path_factory.mktemp("a tester's folder [copy]")

    def build(name: str) -> SimpleNamespace:
        write_raw_files, options = plans[name]
        folder = parent / name
        write_raw_files(folder)
        return SimpleNamespace(folder=folder, dbt=run_dbt(folder, *options))

    with ThreadPoolExecutor() as pool:
        return dict(zip(plans, pool.map(build, plans), strict=True))


def export(build: SimpleNamespace) -> dict:
    """Export a build that should have passed. Returns the feeds by id, next to everything else."""
    assert build.dbt.returncode == 0, build.dbt.stdout
    # This also shows that the committed archive history fits the page, because export validates it
    export_status(build.folder / "monitor.duckdb", build.folder / "status.json", AS_OF)
    status = json.loads((build.folder / "status.json").read_text(encoding="utf-8"))
    return {**status, "feeds": {feed["id"]: feed for feed in status["feeds"]}}


@pytest.fixture(scope="module")
def troubled(builds) -> dict:
    return export(builds["troubled"])


@pytest.fixture(scope="module")
def quiet(builds) -> dict:
    return export(builds["quiet"])


def results(feed: dict) -> dict[str, str]:
    return {check["name"]: check["result"] for check in feed["checks"]}


def details(feed: dict) -> dict[str, str]:
    return {check["name"]: check["detail"] for check in feed["checks"]}


def test_every_column_of_the_result_tables_is_described(builds, troubled):
    documented = {
        (model["name"], column["name"])
        for model in yaml.safe_load(MARTS_DOCS.read_text(encoding="utf-8"))["models"]
        for column in model["columns"]
        if column.get("description")
    }
    with duckdb.connect(builds["troubled"].folder / "monitor.duckdb", read_only=True) as tables:
        columns = tables.sql(
            "select table_name, column_name from duckdb_columns() "
            "where table_name like 'fct_%' or table_name like 'dim_%'"
        ).fetchall()
    assert set(columns) == documented


def test_header(troubled):
    assert troubled["generated_at"] == "2026-12-31T12:20:00Z"
    assert troubled["stale_after"] == "2026-12-31T15:20:00Z"
    assert troubled["totals"] == {"healthy": 1, "suspicious": 0, "broken": 2, "unknown": 0}
    assert list(troubled["feeds"]) == ["gharchive", "wikimedia", "usgs"]  # the contract's order


def test_healthy_feed(troubled):
    feed = troubled["feeds"]["wikimedia"]
    assert feed["status"] == "healthy"
    assert feed["summary"] == "All 7 checks passed"
    assert [check["name"] for check in feed["checks"]] == CHECK_NAMES
    assert set(results(feed).values()) == {"pass"}
    assert (feed["record_count"], feed["baseline_count"], feed["volume_ratio"]) == (
        1900,
        2000,
        0.95,
    )


def test_archive_at_two_percent_without_pushes(troubled):
    feed = troubled["feeds"]["gharchive"]
    assert feed["status"] == "broken"
    assert feed["summary"] == (
        "2,638 events, about 2% of the usual 146,000; we warn below 70%. "
        "No PushEvent records at all; they are expected in every hour"
    )
    assert results(feed) == {
        "availability": "pass",  # the file is there and on time, which is why counting matters
        "freshness": "pass",
        "volume": "fail",
        "categories": "fail",
        "completeness": "pass",
        "duplicates": "pass",
        "schema": "pass",
    }
    assert details(feed)["categories"] == (
        "No PushEvent records at all; they are expected in every hour"
    )


def test_unreachable_feed(troubled):
    feed = troubled["feeds"]["usgs"]
    assert feed["status"] == "broken"
    assert feed["summary"] == "Could not be reached from our checker after 3 attempts"
    assert results(feed) == {name: "not_measured" for name in CHECK_NAMES} | {
        "availability": "fail"
    }
    assert feed["record_count"] is None
    assert feed["volume_ratio"] is None


def test_incidents(troubled):
    assert troubled["incidents"] == [
        {
            "feed_id": "usgs",
            "feed_name": "USGS earthquakes",
            "started_at": "2026-12-31T11:00:00Z",
            "ended_at": None,
            "end_is_known": True,
            "started_before_history": False,
            "hours_broken": 2,
            "failed_checks": ["availability"],
        },
        {
            "feed_id": "gharchive",
            "feed_name": "GH Archive",
            "started_at": "2026-12-31T06:00:00Z",
            "ended_at": None,
            "end_is_known": True,
            "started_before_history": False,
            "hours_broken": 5,  # the unchecked hour in the middle is not counted
            "failed_checks": ["volume", "categories"],
        },
        {
            "feed_id": "wikimedia",
            "feed_name": "Wikimedia recent changes",
            "started_at": "2026-12-30T16:00:00Z",
            "ended_at": "2026-12-30T18:00:00Z",
            "end_is_known": True,
            "started_before_history": False,
            "hours_broken": 2,
            "failed_checks": ["volume", "categories"],
        },
    ]


def test_hours_come_from_the_files_not_from_the_folder_names(troubled):
    """The folders are named hour=09 and so on. The page must get the full time from the file."""
    feed = troubled["feeds"]["usgs"]
    assert feed["last_hour"] == "2026-12-31T12:00:00Z"
    assert feed["history"] == [
        {"hour": "2026-12-31T09:00:00Z", "status": "healthy", "record_count": 240},
        {"hour": "2026-12-31T10:00:00Z", "status": "healthy", "record_count": 240},
        {"hour": "2026-12-31T11:00:00Z", "status": "broken", "record_count": None},
        {"hour": "2026-12-31T12:00:00Z", "status": "broken", "record_count": None},
    ]


def test_feed_checked_too_long_ago_is_unknown_even_if_it_was_healthy(quiet):
    feed = quiet["feeds"]["gharchive"]
    assert [hour["status"] for hour in feed["history"]] == ["healthy", "healthy"]
    assert feed["status"] == "unknown"
    assert feed["summary"] == (
        "The last hour we checked ended 6 hours 20 minutes ago, "
        "so we cannot say how this feed is now"
    )
    assert feed["last_hour"] == "2026-12-31T05:00:00Z"
    assert feed["valid_until"] == "2026-12-31T11:00:00Z"  # five hours after that hour ended


def test_feed_never_checked_is_still_listed_as_unknown(quiet):
    feed = quiet["feeds"]["wikimedia"]
    assert feed["status"] == "unknown"
    assert feed["summary"] == "We have no recent checks of this feed, so we cannot say how it is"
    assert results(feed) == {name: "not_measured" for name in CHECK_NAMES}
    assert (feed["last_hour"], feed["last_checked_at"], feed["history"]) == (None, None, [])


def test_check_that_could_not_be_measured_is_not_called_passed(quiet):
    feed = quiet["feeds"]["usgs"]
    assert feed["status"] == "healthy"
    assert feed["summary"] == "5 of 7 checks passed; 2 could not be measured"
    assert results(feed)["freshness"] == "not_measured"  # a past hour has no delay
    assert results(feed)["volume"] == "not_measured"  # there is no baseline
    assert feed["volume_ratio"] is None


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("repeated key", "unique_fct_observations_observation_id"),
        ("odd file", '"plenty"'),
        ("empty file", "assert_every_file_was_read"),
    ],
)
def test_bad_data_fails_the_build(builds, name, reason):
    """The pipeline stops at a failed build, so the last good page stays up."""
    build = builds[name]
    assert build.dbt.returncode == 1
    assert reason in build.dbt.stdout
    # What the page is made from was never built, so not even a careless export could publish it
    with duckdb.connect(str(build.folder / "monitor.duckdb"), read_only=True) as db:
        tables = {row[0] for row in db.execute("select table_name from duckdb_tables()").fetchall()}
    assert "dim_feed_status" not in tables
