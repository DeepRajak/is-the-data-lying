"""Tests for bringing the observations to dbt, and for the monthly files that keep that fast."""

import gzip
import json
from datetime import UTC, datetime, timedelta

import pytest

from data_monitor.config import MonitorError
from data_monitor.pull import pull
from data_monitor.storage import LocalStorage, StorageError, month_key, observation_key
from fixtures.raw_builder import observation

NOW = datetime(2026, 12, 31, 9, 40, tzinfo=UTC)
FIRST_OPEN_DAY = datetime(2026, 12, 28, tzinfo=UTC)  # the last days can still be repaired


@pytest.fixture
def store(tmp_path) -> LocalStorage:
    return LocalStorage(tmp_path / "store")


@pytest.fixture
def build(tmp_path):
    return tmp_path / "a build folder"


@pytest.fixture
def baselines(tmp_path):
    path = tmp_path / "baselines.json"
    path.write_text('{"version": 1, "feeds": [{"feed_id": "usgs"}]}', encoding="utf-8")
    return path


@pytest.fixture
def run(store, build, baselines):
    return lambda now=NOW, **options: pull(store, build, now, baselines_path=baselines, **options)


def add(store: LocalStorage, feed_id: str, hour: datetime, **changes) -> str:
    """Store one observation where the collector would. Returns its id."""
    content = observation(feed_id, hour.replace(minute=0), **changes)
    store.write(observation_key(feed_id, hour), json.dumps(content).encode())
    return content["observation_id"]


def copied(build) -> dict[str, dict]:
    lines = [line for path in (build / "raw").glob("*.json") for line in path.open()]
    found = {item["observation_id"]: item for item in map(json.loads, lines)}
    assert len(found) == len(lines), "an observation was copied twice"
    return found


def in_month(store: LocalStorage, month: str) -> list[str]:
    data = store.read(month_key(month))
    lines = gzip.decompress(data).splitlines() if data else []
    return [json.loads(line)["observation_id"] for line in lines]


def test_everything_ever_measured_is_copied(store, build, run):
    ids = {
        add(store, "usgs", NOW),
        add(store, "gharchive", NOW - timedelta(days=40)),
        add(store, "usgs", NOW - timedelta(days=400)),
    }
    assert run() == (3, [])
    assert set(copied(build)) == ids


def test_only_finished_days_go_into_the_monthly_files(store, run):
    november = add(store, "usgs", datetime(2026, 11, 30, 23, tzinfo=UTC))
    last_final = add(store, "usgs", FIRST_OPEN_DAY - timedelta(hours=1))
    add(store, "usgs", FIRST_OPEN_DAY)
    run()
    assert in_month(store, "2026-11") == [november]
    assert in_month(store, "2026-12") == [last_final]


def test_later_runs_read_the_monthly_files_and_only_the_last_days(store, build, run, monkeypatch):
    old = add(store, "usgs", NOW - timedelta(days=40))
    settled = add(store, "usgs", FIRST_OPEN_DAY - timedelta(hours=1))
    recent = add(store, "usgs", NOW)
    run()

    read = []
    real_read = LocalStorage.read
    monkeypatch.setattr(
        LocalStorage, "read", lambda self, key: read.append(key) or real_read(self, key)
    )
    assert run().count == 3
    assert sorted(read) == sorted(
        [month_key("2026-11"), month_key("2026-12"), observation_key("usgs", NOW)]
    )
    assert set(copied(build)) == {old, settled, recent}


def test_a_new_day_joins_the_month_without_losing_the_others(store, run):
    first = add(store, "usgs", FIRST_OPEN_DAY - timedelta(hours=1))
    second = add(store, "wikimedia", FIRST_OPEN_DAY)
    run()
    before = store.read(month_key("2026-12"))
    run()
    assert store.read(month_key("2026-12")) == before  # nothing new, so nothing to write
    run(NOW + timedelta(days=1))
    assert in_month(store, "2026-12") == [first, second]


def test_rebuild_starts_again_from_the_small_files(store, build, run):
    add(store, "usgs", FIRST_OPEN_DAY - timedelta(hours=1))
    run()
    # Filled in much later, for a day that the monthly file already covers
    add(store, "usgs", FIRST_OPEN_DAY - timedelta(hours=2), record_count=7)
    assert run().count == 1
    assert run(rebuild=True).count == 2
    assert run().count == 2


def test_a_damaged_monthly_file_says_how_to_repair_it(store, run):
    add(store, "usgs", FIRST_OPEN_DAY - timedelta(hours=1))
    run()
    store.write(month_key("2026-12"), store.read(month_key("2026-12"))[:-9])
    with pytest.raises(MonitorError, match="pull --rebuild"):
        run()
    assert run(rebuild=True).count == 1
    assert run().count == 1


def test_one_damaged_small_file_does_not_stop_everything(store, build, run):
    good = add(store, "usgs", NOW)
    for hours_ago, content in enumerate([b"", b"{", b"[]", b'{"feed_id": "usgs"}'], start=1):
        store.write(observation_key("usgs", NOW - timedelta(hours=hours_ago)), content)
    misplaced = observation("usgs", NOW.replace(minute=0))
    store.write(observation_key("usgs", NOW - timedelta(hours=5)), json.dumps(misplaced).encode())
    add(store, "usgs", NOW + timedelta(hours=3))

    count, problems = run()

    assert (count, set(copied(build))) == (1, {good})
    assert len(problems) == 6
    assert "hour=04.json was left out" in problems[0]
    assert "another feed or hour" in problems[0]
    assert "about the future" in problems[-1]


def test_a_store_that_refuses_the_monthly_file_does_not_stop_the_run(
    store, build, run, monkeypatch
):
    add(store, "usgs", FIRST_OPEN_DAY - timedelta(hours=1))

    def refuse(*_):
        raise StorageError("access denied")

    monkeypatch.setattr(LocalStorage, "write", refuse)
    assert run() == (1, ["access denied"])


def test_leftovers_go_but_the_rest_of_the_build_folder_stays(store, build, run):
    kept = add(store, "usgs", NOW)
    add(LocalStorage(build), "usgs", NOW - timedelta(hours=5))  # no longer in the store
    (build / "monitor.duckdb").write_bytes(b"tables")
    run()
    assert set(copied(build)) == {kept}
    assert LocalStorage(build).list_keys("raw") == ["raw/2026-12.json"]
    assert (build / "monitor.duckdb").read_bytes() == b"tables"


def test_writes_the_contract_and_the_baselines_for_dbt(store, build, run, baselines, capsys):
    add(store, "usgs", NOW)
    run()
    contracts = json.loads((build / "contracts.json").read_text(encoding="utf-8"))
    assert [feed["id"] for feed in contracts["feeds"]] == ["gharchive", "wikimedia", "usgs"]
    assert contracts["feeds"][0]["checks"]["volume_ratio_low"] == {"warn": 0.7, "fail": 0.4}
    assert (build / "baselines.json").read_bytes() == baselines.read_bytes()
    output = capsys.readouterr().out
    assert "wikimedia has no baseline" in output
    assert "usgs has no baseline" not in output


def test_an_empty_store_is_an_error_that_says_what_to_do(run):
    with pytest.raises(MonitorError, match="No observations.*data-monitor collect"):
        run()


def test_missing_baselines_are_an_error_that_says_what_to_do(store, build, tmp_path):
    add(store, "usgs", NOW)
    with pytest.raises(MonitorError, match="data-monitor reference baselines"):
        pull(store, build, NOW, baselines_path=tmp_path / "nothing here.json")
