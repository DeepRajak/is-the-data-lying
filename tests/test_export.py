"""The export on its own, using a tiny hand-made database so that each test takes no time.

test_dbt_build.py runs the export on tables that dbt really built.
"""

import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import duckdb
import pytest
from jsonschema import ValidationError

from data_monitor.config import MonitorError
from data_monitor.export import export_status

AS_OF = datetime(2026, 12, 31, 12, 20, tzinfo=UTC)

# Only the columns that the export reads. GH Archive was never checked.
TABLES = """
create table dim_feed_status (
    feed_id varchar,
    feed_order integer,
    feed_name varchar,
    status varchar,
    observation_id varchar,
    last_hour timestamp,
    volume_ratio double,
    description varchar default 'About this feed',
    homepage varchar default 'https://example.org/',
    unit varchar default 'things per hour',
    summary varchar default 'A sentence',
    last_checked_at timestamp,
    valid_until timestamp,
    record_count bigint,
    baseline_count double default 250,
    baseline_note varchar default 'A note',
    judged_at timestamp default timestamp '2026-12-31 12:20:00'
);
insert into dim_feed_status
    (feed_id, feed_order, feed_name, status, observation_id, last_hour, volume_ratio)
values
    ('usgs', 2, 'USGS earthquakes', 'healthy', 'usgs|12', '2026-12-31 12:00:00', 0.96),
    ('gharchive', 1, 'GH Archive', 'unknown', null, null, null);

create table checks (check_name varchar, check_label varchar, check_order integer);
insert into checks values ('schema', 'Expected shape', 7), ('availability', 'Reachable', 1);

create table fct_check_results
    (observation_id varchar, check_name varchar, result varchar, detail varchar);
insert into fct_check_results values
    ('usgs|12', 'schema', 'pass', 'All fine'),
    ('usgs|12', 'availability', 'pass', 'Reached'),
    ('usgs|11', 'availability', 'fail', 'An older result');

create table fct_hour_status
    (observation_id varchar, feed_id varchar, hour timestamp, status varchar);
insert into fct_hour_status values
    ('usgs|12', 'usgs', '2026-12-31 12:00:00', 'healthy'),
    ('usgs|11', 'usgs', '2026-12-31 11:00:00', 'broken'),
    ('usgs|14 days ago', 'usgs', '2026-12-17 13:00:00', 'healthy'),
    ('usgs|too old', 'usgs', '2026-12-17 12:00:00', 'healthy');

create table fct_observations as
select observation_id, 240::bigint as record_count from fct_hour_status;

create table fct_incidents (
    feed_id varchar,
    started_at timestamp,
    ended_at timestamp,
    end_is_known boolean default true,
    hours_broken bigint,
    started_before_history boolean default false,
    failed_checks varchar[] default ['volume']
);
insert into fct_incidents (feed_id, started_at, ended_at, hours_broken) values
    ('usgs', '2026-12-20 01:00:00', '2026-12-20 04:00:00', 3),
    ('usgs', '2026-12-30 01:00:00', null, 2);
"""


@pytest.fixture
def db_path(tmp_path) -> Path:
    path = tmp_path / "monitor.duckdb"
    change(path, TABLES)
    return path


def change(db_path: Path, sql: str) -> None:
    with duckdb.connect(str(db_path)) as db:
        db.execute(sql)


def export(db_path: Path, as_of: datetime = AS_OF, history_path: Path = Path("none.json")) -> dict:
    return export_status(db_path, db_path.with_name("status.json"), as_of, history_path)


def test_returns_what_it_writes(db_path):
    status = export(db_path)
    assert json.loads(db_path.with_name("status.json").read_text(encoding="utf-8")) == status


@pytest.mark.parametrize(
    ("damage", "error"),
    [
        ("update dim_feed_status set homepage = 'http://example.org/'", ValidationError),
        ("update dim_feed_status set status = 'fine'", ValidationError),
        ("update dim_feed_status set summary = null", ValidationError),
        ("delete from dim_feed_status", ValidationError),
        # A browser cannot read NaN, although the schema accepts it as a number
        ("update dim_feed_status set volume_ratio = 'nan'", ValueError),
    ],
)
def test_invalid_status_is_never_written(db_path, damage, error):
    status_path = db_path.with_name("status.json")
    status_path.write_text("the last good page", encoding="utf-8")
    change(db_path, damage)
    with pytest.raises(error):
        export(db_path)
    assert status_path.read_text(encoding="utf-8") == "the last good page"
    assert sorted(path.name for path in db_path.parent.iterdir()) == [db_path.name, "status.json"]


def test_crash_while_writing_leaves_the_last_good_page(db_path, monkeypatch):
    status_path = db_path.with_name("status.json")
    status_path.write_text("the last good page", encoding="utf-8")

    def fill_the_disk(path: Path, text: str, **_) -> None:
        path.write_bytes(text[:100].encode())
        raise OSError("No space left on device")

    monkeypatch.setattr(Path, "write_text", fill_the_disk)
    with pytest.raises(OSError, match="No space left"):
        export(db_path)
    assert status_path.read_bytes() == b"the last good page"


def test_tables_from_an_earlier_run_are_refused(db_path):
    """After a failed dbt run the old tables are still there. They must not look like news."""
    export(db_path, as_of=AS_OF + timedelta(minutes=5))  # "transform" and "export" run by hand
    with pytest.raises(MonitorError, match="built for 2026-12-31 12:20 UTC"):
        export(db_path, as_of=AS_OF + timedelta(hours=2))


def test_missing_database_is_explained(tmp_path):
    with pytest.raises(MonitorError, match="transform"):
        export(tmp_path / "monitor.duckdb")


def test_times_are_utc_whatever_time_zone_they_come_in(db_path):
    in_india = AS_OF.astimezone(timezone(timedelta(hours=5, minutes=30)))
    status = export(db_path, as_of=in_india)
    assert status["generated_at"] == "2026-12-31T12:20:00Z"
    assert status["stale_after"] == "2026-12-31T15:20:00Z"
    assert status["feeds"][1]["last_hour"] == "2026-12-31T12:00:00Z"
    assert len(status["feeds"][1]["history"]) == 3


def test_history_covers_14_days_oldest_first(db_path):
    history = export(db_path)["feeds"][1]["history"]
    assert [hour["hour"] for hour in history] == [
        "2026-12-17T13:00:00Z",
        "2026-12-31T11:00:00Z",
        "2026-12-31T12:00:00Z",
    ]


def test_checks_are_those_of_the_newest_hour_in_order(db_path):
    never_checked, checked = export(db_path)["feeds"]
    assert checked["checks"] == [
        {"name": "availability", "label": "Reachable", "result": "pass", "detail": "Reached"},
        {"name": "schema", "label": "Expected shape", "result": "pass", "detail": "All fine"},
    ]
    assert [check["name"] for check in never_checked["checks"]] == ["availability", "schema"]
    assert {check["result"] for check in never_checked["checks"]} == {"not_measured"}


def test_incidents_are_newest_first(db_path):
    assert [
        (incident["started_at"], incident["ended_at"]) for incident in export(db_path)["incidents"]
    ] == [
        ("2026-12-30T01:00:00Z", None),
        ("2026-12-20T01:00:00Z", "2026-12-20T04:00:00Z"),
    ]


def test_archive_history_is_sorted_and_optional(db_path, tmp_path):
    older = {"hour": "2026-01-01T00:00:00Z", "record_count": 150_000, "push_count": 90_000}
    newer = {"hour": "2026-12-24T00:00:00Z", "record_count": 3_000, "push_count": 0}
    path = tmp_path / "history.json"
    path.write_text(json.dumps({"version": 1, "samples": [newer, older]}), encoding="utf-8")
    assert export(db_path, history_path=path)["archive_history"] == [older, newer]
    assert export(db_path, history_path=tmp_path / "absent.json")["archive_history"] == []
