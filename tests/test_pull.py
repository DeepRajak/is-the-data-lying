"""Tests for copying recent observations next to dbt."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from data_monitor.config import MonitorError
from data_monitor.pull import pull
from data_monitor.storage import LocalStorage, observation_key

NOW = datetime(2026, 12, 31, 9, 40, tzinfo=UTC)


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


def add(store: LocalStorage, feed_id: str, hours_ago: int, content: bytes = b"{}") -> str:
    key = observation_key(feed_id, NOW - timedelta(hours=hours_ago))
    store.write(key, content)
    return key


def copied(build) -> list[str]:
    return LocalStorage(build).list_keys("raw")


def test_copies_exactly_the_last_days_of_every_feed(store, build, baselines):
    newest = add(store, "usgs", 0, b'{"n": 1}')
    oldest = add(store, "gharchive", 14 * 24 - 1)
    add(store, "gharchive", 14 * 24)  # one hour too old

    assert pull(store, build, NOW, days=14, baselines_path=baselines) == 2

    assert copied(build) == sorted([newest, oldest])
    assert (build / newest).read_bytes() == b'{"n": 1}'


def test_leftovers_go_but_the_rest_of_the_build_folder_stays(store, build, baselines):
    add(store, "usgs", 0)
    add(LocalStorage(build), "usgs", 5)  # from an earlier pull, no longer in the store
    (build / "monitor.duckdb").write_bytes(b"tables")

    pull(store, build, NOW, baselines_path=baselines)

    assert copied(build) == [observation_key("usgs", NOW)]
    assert (build / "monitor.duckdb").read_bytes() == b"tables"


def test_writes_the_contract_and_the_baselines_for_dbt(store, build, baselines):
    add(store, "usgs", 0)
    pull(store, build, NOW, baselines_path=baselines)
    contracts = json.loads((build / "contracts.json").read_text(encoding="utf-8"))
    assert [feed["id"] for feed in contracts["feeds"]] == ["gharchive", "wikimedia", "usgs"]
    assert contracts["feeds"][0]["checks"]["volume_ratio_low"] == {"warn": 0.7, "fail": 0.4}
    assert (build / "baselines.json").read_bytes() == baselines.read_bytes()


def test_a_feed_without_a_baseline_is_pointed_out(store, build, baselines, capsys):
    add(store, "usgs", 0)
    pull(store, build, NOW, baselines_path=baselines)
    output = capsys.readouterr().out
    assert "wikimedia has no baseline" in output
    assert "usgs has no baseline" not in output


def test_an_empty_store_is_an_error_that_says_what_to_do(store, build, baselines):
    add(store, "usgs", 24 * 30)
    with pytest.raises(MonitorError, match="No observations.*data-monitor collect"):
        pull(store, build, NOW, baselines_path=baselines)
    assert copied(build) == []


def test_missing_baselines_are_an_error_that_says_what_to_do(store, build, tmp_path):
    add(store, "usgs", 0)
    with pytest.raises(MonitorError, match="data-monitor reference baselines"):
        pull(store, build, NOW, baselines_path=tmp_path / "nothing here.json")
