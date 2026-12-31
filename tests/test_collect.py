"""Tests for collecting: which hours are checked, what is stored and what is only logged."""

import gzip
import json
import threading
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from data_monitor.collect import (
    CRASHED,
    KEPT,
    NOT_DUE,
    NOT_STORED,
    REFUSED,
    SKIPPED,
    STORED,
    UNREACHED,
    collect,
    hours_to_check,
)
from data_monitor.feeds import FEEDS, gharchive, usgs, wikimedia
from data_monitor.http import FeedError
from data_monitor.observation import new_observation, validate_observation
from data_monitor.storage import LocalStorage, observation_key, save_observation

NOW = datetime(2026, 12, 31, 9, 40, tzinfo=UTC)


def at(hour: int) -> datetime:
    return datetime(2026, 12, 31, hour, tzinfo=UTC)


@pytest.fixture
def storage(tmp_path) -> LocalStorage:
    return LocalStorage(tmp_path / "data")


@pytest.fixture
def run(storage, contracts):
    def collect_now(client=None, **options):
        return collect(storage, client, contracts, clock=lambda: NOW, **options)

    return collect_now


@pytest.fixture
def feeds(monkeypatch):
    """Replace all three collectors. By default each reports a good result."""

    class Fake:
        def __init__(self) -> None:
            self.checked: list[tuple[str, datetime, str]] = []
            self.problems: dict[str, Exception] = {}

        def observe(self, feed_id, contract, hour, mode, clock):
            self.checked.append((feed_id, hour, mode))
            for key in (feed_id, (feed_id, hour)):
                if key in self.problems:
                    raise self.problems[key]
            window = FEEDS[feed_id].window_for(hour, mode, clock())
            return new_observation(feed_id, hour, window, mode, clock(), record_count=5)

    fake = Fake()
    for feed_id, feed in FEEDS.items():
        monkeypatch.setattr(
            feed,
            "observe",
            lambda client, *details, feed_id=feed_id: fake.observe(feed_id, *details),
        )
    return fake


def stored(storage: LocalStorage, feed_id: str) -> dict[int, dict]:
    keys = storage.list_keys(f"raw/feed={feed_id}")
    observations = [json.loads(storage.read(key)) for key in keys]
    for observation in observations:
        validate_observation(observation)
    return {int(observation["hour"][11:13]): observation for observation in observations}


# --- Which hours are checked, and in which mode ---


def test_only_the_newest_hour_of_each_feed_is_live():
    assert hours_to_check("gharchive", NOW, 3) == [
        (at(8), "live"),  # hour 9 has not ended yet
        (at(7), "backfill"),
        (at(6), "backfill"),
    ]
    assert hours_to_check("wikimedia", NOW, 2) == [
        (at(9), "live"),
        (at(8), "backfill"),
    ]


def test_hours_that_github_never_started_a_run_for_are_filled_in(run, storage, feeds):
    # Its scheduler skips runs when it is busy. Two days back is far enough for a bad weekend.
    outcomes = run()
    assert outcomes == {STORED: 3 * 48}
    for feed_id in FEEDS:
        modes = [mode for checked, _, mode in feeds.checked if checked == feed_id]
        assert modes == ["live", *["backfill"] * 47]


def test_catching_up_does_not_take_for_ever(storage, feeds, contracts):
    now = NOW

    def slow_clock():  # every look at the clock costs a minute
        nonlocal now
        now += timedelta(minutes=1)
        return now

    outcomes = collect(storage, None, contracts, feed_ids=["wikimedia"], clock=slow_clock)
    assert 1 <= outcomes[STORED] < 10
    assert outcomes[STORED] + outcomes[SKIPPED] == 48


def test_feeds_that_cannot_be_reached_are_counted(run, feeds):
    for feed_id in FEEDS:
        feeds.problems[feed_id] = FeedError("unreachable", "No answer")
    assert run(hours=2) == {STORED: 3, SKIPPED: 3, UNREACHED: 3}


def test_hours_already_stored_as_good_are_skipped_and_failed_ones_are_repaired(run, storage, feeds):
    run(feed_ids=["gharchive"], hours=3)
    failed = stored(storage, "gharchive")[7] | {"fetch_status": "missing", "record_count": None}
    storage.write(observation_key("gharchive", at(7)), json.dumps(failed).encode())
    feeds.checked.clear()

    outcomes = run(feed_ids=["gharchive"], hours=4)

    assert sorted(feeds.checked) == [
        ("gharchive", at(5), "backfill"),
        ("gharchive", at(7), "backfill"),
    ]
    assert outcomes == {KEPT: 2, STORED: 2}
    assert stored(storage, "gharchive")[7]["fetch_status"] == "ok"


# --- One bad feed must not harm the others ---


def test_a_bug_in_a_collector_is_not_blamed_on_the_feed(run, storage, feeds, capsys):
    feeds.problems["wikimedia"] = KeyError("text copied from the feed")

    outcomes = run(hours=2)

    assert outcomes == {STORED: 4, CRASHED: 2}
    assert stored(storage, "wikimedia") == {}
    assert stored(storage, "gharchive")[8]["fetch_status"] == "ok"
    assert stored(storage, "usgs")[9]["fetch_status"] == "ok"
    # The details are for the log, never for the store.
    assert "text copied from the feed" in capsys.readouterr().err


def test_a_result_that_breaks_the_schema_is_not_stored(run, storage, monkeypatch):
    def observe(client, contract, hour, mode, clock):
        window = (hour, hour + timedelta(hours=1))
        return new_observation("gharchive", hour, window, mode, clock(), record_count="many")

    monkeypatch.setattr(gharchive, "observe", observe)
    assert run(feed_ids=["gharchive"], hours=1) == {CRASHED: 1}
    assert stored(storage, "gharchive") == {}


def test_a_failure_keeps_what_is_known_about_it(run, storage, feeds):
    failure = FeedError("missing", "Nothing was found", response=httpx.Response(404))
    failure.attempts = 1
    feeds.problems["gharchive"] = failure
    run(feed_ids=["gharchive"], hours=1)
    result = stored(storage, "gharchive")[8]
    assert (result["fetch_status"], result["http_status"]) == ("missing", 404)
    assert (result["error"], result["window_end"]) == ("Nothing was found", "2026-12-31T09:00:00Z")


def test_a_failed_live_check_of_usgs_claims_no_time_after_the_check(run, storage, feeds):
    feeds.problems["usgs"] = FeedError("unreachable", "No answer")
    run(feed_ids=["usgs"])
    assert stored(storage, "usgs")[9]["window_end"] == "2026-12-31T09:40:00Z"


@pytest.mark.parametrize("status, checked", [("unreachable", 1), ("missing", 4), ("invalid", 4)])
def test_a_feed_that_cannot_be_reached_is_not_asked_again_in_the_same_run(
    run, feeds, status, checked
):
    feeds.problems[("gharchive", at(8))] = FeedError(status, "A problem")
    run(feed_ids=["gharchive"], hours=4)
    assert len(feeds.checked) == checked


def test_trouble_with_an_older_hour_also_ends_the_checking_of_that_feed(run, storage, feeds):
    feeds.problems[("wikimedia", at(8))] = FeedError("unreachable", "The server has a fault")
    outcomes = run(feed_ids=["wikimedia"], hours=5)
    assert [hour for _, hour, _ in feeds.checked] == [at(9), at(8)]
    assert outcomes == {STORED: 2, SKIPPED: 3}
    assert sorted(stored(storage, "wikimedia")) == [8, 9]  # nothing is claimed about the rest


# --- What the history remembers ---


def test_an_outage_stays_on_record_after_the_feed_is_back(storage, feeds, contracts):
    """Both feeds let us read old hours later, which must not make the outage disappear."""

    def run_at(hour: int) -> None:
        now = datetime(2026, 12, 31, hour, 17, tzinfo=UTC)
        collect(storage, None, contracts, feed_ids=["wikimedia"], clock=lambda: now)

    run_at(5)
    feeds.problems["wikimedia"] = FeedError("unreachable", "No answer")
    for hour in (6, 7, 8):
        run_at(hour)
    feeds.problems.clear()
    run_at(9)

    history = {hour: item["fetch_status"] for hour, item in stored(storage, "wikimedia").items()}
    assert [history[hour] for hour in (5, 6, 7, 8, 9)] == ["ok", *["unreachable"] * 3, "ok"]


def test_an_old_hour_that_failed_only_when_filled_in_later_is_repaired(run, storage, feeds):
    # That failure says something about the moment we looked, not about the hour itself.
    feeds.problems[("gharchive", at(7))] = FeedError("unreachable", "No answer")
    run(feed_ids=["gharchive"], hours=2)
    assert stored(storage, "gharchive")[7]["fetch_status"] == "unreachable"
    feeds.problems.clear()
    run(feed_ids=["gharchive"], hours=2)
    assert stored(storage, "gharchive")[7]["fetch_status"] == "ok"


# --- Trouble with storage ---


class BrokenStorage(LocalStorage):
    def __init__(self, root, broken: str) -> None:
        super().__init__(root)
        self.broken = broken

    def read(self, key: str) -> bytes | None:
        if self.broken in key:
            raise PermissionError("access denied")
        return super().read(key)


def test_a_refused_store_is_reported_and_other_feeds_are_still_saved(tmp_path, contracts, feeds):
    storage = BrokenStorage(tmp_path, broken="feed=gharchive")
    outcomes = collect(storage, None, contracts, hours=2, clock=lambda: NOW)
    assert outcomes == {NOT_STORED: 2, STORED: 4}
    assert not any(feed_id == "gharchive" for feed_id, *_ in feeds.checked)


# --- How hard the feeds are used ---


@pytest.mark.parametrize("feed_id, limit", [("gharchive", 3), ("wikimedia", 1)])
def test_no_feed_gets_more_connections_than_it_allows(run, monkeypatch, feed_id, limit):
    lock = threading.Lock()
    active = most = 0

    def observe(client, contract, hour, mode, clock):
        nonlocal active, most
        with lock:
            active += 1
            most = max(most, active)
        time.sleep(0.02)
        with lock:
            active -= 1
        window = (hour, hour + timedelta(hours=1))
        return new_observation(feed_id, hour, window, mode, clock())

    monkeypatch.setattr(FEEDS[feed_id], "observe", observe)
    run(feed_ids=[feed_id], hours=10)
    assert most == limit


# --- The real collectors together, against a pretend internet ---


def pretend_internet(request: httpx.Request) -> httpx.Response:
    if request.url.host == "data.gharchive.org":
        if request.url.path == "/2026-12-31-8.json.gz":
            return httpx.Response(404)
        line = b'{"id": "1", "type": "PushEvent"}'
        published = {"Last-Modified": "Thu, 31 Dec 2026 08:05:00 GMT"}
        return httpx.Response(200, content=gzip.compress(line), headers=published)
    if request.url.host == "earthquake.usgs.gov":
        body = {"metadata": {"generated": 1798709940000}, "features": [{"id": "a"}]}
        return httpx.Response(200, json=body)
    return httpx.Response(403)


def test_every_kind_of_outcome_in_one_run(run, storage, client_for, capsys):
    outcomes = run(client_for(pretend_internet), hours=2)

    assert outcomes == {NOT_DUE: 1, STORED: 3, REFUSED: 1, SKIPPED: 1}
    assert list(stored(storage, "gharchive")) == [7]  # hour 8 is only 40 minutes late, so not yet
    assert stored(storage, "wikimedia") == {}  # a refusal says nothing about the feed
    assert stored(storage, "usgs")[9]["record_count"] == 1

    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        "gharchive  2026-12-31 08:00 UTC  live     not published yet",
        "gharchive  2026-12-31 07:00 UTC  backfill ok: 1 records, delay 300 s",
        "wikimedia  2026-12-31 09:00 UTC  live     REFUSED, so nothing is stored: "
        "The server refused our checker (HTTP 403)",
        "wikimedia  left alone until the next run, with 1 more to check",
        "usgs       2026-12-31 09:00 UTC  live     ok: 1 records, delay 60 s",
        "usgs       2026-12-31 08:00 UTC  backfill ok: 1 records",
        "Summary: 1 not due yet, 3 stored, 1 refused, 1 skipped",
    ]


def test_a_failed_recheck_leaves_the_good_result_alone(run, storage, feeds, contracts):
    # Two runs can overlap: a good result may appear while this one is still failing.
    good = new_observation("usgs", at(9), usgs.window_for(at(9), "live", NOW), "live", NOW)

    def fail_after_the_other_run_succeeded(*_):
        save_observation(storage, good)
        raise FeedError("unreachable", "No answer")

    feeds.observe = fail_after_the_other_run_succeeded
    assert run(feed_ids=["usgs"], hours=1) == {KEPT: 1}
    assert stored(storage, "usgs")[9]["fetch_status"] == "ok"


def test_the_feeds_and_the_contract_name_the_same_feeds(contracts):
    assert set(FEEDS) == set(contracts)
    assert {gharchive, wikimedia, usgs} == set(FEEDS.values())
