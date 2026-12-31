"""The commands that measure the committed reference data."""

import gzip
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from data_monitor.config import MonitorError
from data_monitor.feeds import wikimedia
from data_monitor.http import FeedError
from data_monitor.reference import (
    PLANS,
    measure_baselines,
    measure_gharchive_history,
    take_samples,
)

NOW = datetime(2026, 12, 31, 10, tzinfo=UTC)
HOURS = [NOW + timedelta(hours=number) for number in range(8)]


def archive_file(events: int, pushes: int) -> httpx.Response:
    kinds = ["PushEvent"] * pushes + ["WatchEvent"] * (events - pushes)
    lines = [json.dumps({"id": n, "type": kind}).encode() for n, kind in enumerate(kinds)]
    return httpx.Response(200, content=gzip.compress(b"\n".join(lines)))


@pytest.fixture
def path(tmp_path):
    return tmp_path / "reference" / "baselines.json"


def entries(path) -> dict[str, dict]:
    content = json.loads(path.read_text(encoding="utf-8"))
    assert content["version"] == 1
    return {entry["feed_id"]: entry for entry in content["feeds"]}


# --- What is sampled ---


def test_the_planned_samples(contracts):
    plans = {feed_id: PLANS[feed_id](None, contracts[feed_id], NOW.date()) for feed_id in PLANS}

    assert len(plans["gharchive"].hours) == 16
    assert {f"{hour:%A}" for hour in plans["gharchive"].hours} == {"Wednesday", "Saturday"}

    assert len(plans["wikimedia"].hours) == 28
    assert plans["wikimedia"].hours[0] == datetime(2026, 12, 24, 0, tzinfo=UTC)
    assert plans["wikimedia"].hours[-1] == datetime(2026, 12, 30, 18, tzinfo=UTC)
    assert plans["wikimedia"].at_once == 1
    assert "on each of the 7 days from 24 December 2026 to 30 December 2026." in (
        plans["wikimedia"].note
    )

    assert len(plans["usgs"].hours) == 30
    assert "over the 30 days from 1 December 2026 to 30 December 2026." in plans["usgs"].note


def test_a_usgs_sample_covers_one_whole_day(client_for, contracts, path):
    asked = []

    def answer(request):
        asked.append((request.url.params["starttime"], request.url.params["endtime"]))
        return httpx.Response(200, json={"count": len(asked)})

    only_usgs = {"usgs": contracts["usgs"]}
    measure_baselines(client_for(answer), only_usgs, ["usgs"], path, clock=lambda: NOW)

    assert ("2026-12-30T00:00:00Z", "2026-12-31T00:00:00Z") in asked
    assert len(set(asked)) == 30
    entry = entries(path)["usgs"]
    assert entry["baseline_count"] == 15.5  # the median of 1 to 30
    assert entry["samples"][-1]["hour"] == "2026-12-30T23:00:00Z"
    assert entry["sampled_at"] == "2026-12-31T10:00:00Z"


def test_the_archive_history_is_one_wednesday_hour_a_week(client_for, contracts, path):
    def answer(request):
        after_the_change = request.url.path >= "/2026-06"
        return archive_file(3, pushes=0) if after_the_change else archive_file(9, pushes=6)

    client = client_for(answer)
    measure_gharchive_history(client, contracts["gharchive"], path, clock=lambda: NOW)

    samples = json.loads(path.read_text(encoding="utf-8"))["samples"]
    assert len(samples) == 53
    assert samples[0] == {"hour": "2025-12-31T15:00:00Z", "record_count": 9, "push_count": 6}
    assert samples[-1] == {"hour": "2026-12-30T15:00:00Z", "record_count": 3, "push_count": 0}
    times = [datetime.fromisoformat(sample["hour"]) for sample in samples]
    assert times == sorted(times)
    assert {f"{when:%A %H}" for when in times} == {"Wednesday 15"}


def test_an_incomplete_file_is_reported_even_if_every_sample_worked(client_for, contracts, path):
    client = client_for(lambda request: httpx.Response(200, json={"count": 200}))
    with pytest.raises(MonitorError, match="no baseline for gharchive, wikimedia"):
        measure_baselines(client, contracts, ["usgs"], path, clock=lambda: NOW)
    assert entries(path)["usgs"]["baseline_count"] == 200


# --- When samples fail ---


def failing_at(*bad: int):
    def measure(hour: datetime) -> dict:
        if HOURS.index(hour) in bad:
            raise FeedError("unreachable", "No answer")
        return {"record_count": 10}

    return measure


def test_a_quarter_may_fail_but_not_more():
    samples = take_samples("feed", HOURS, failing_at(1, 2))
    assert [sample["hour"][11:13] for sample in samples] == ["10", "13", "14", "15", "16", "17"]
    with pytest.raises(MonitorError, match="Too few samples for feed"):
        take_samples("feed", HOURS, failing_at(1, 2, 3))


def test_a_left_out_sample_is_mentioned_in_the_note(client_for, contracts, path):
    def answer(request):
        is_bad_day = request.url.params["starttime"].startswith("2026-12-05")
        return httpx.Response(400) if is_bad_day else httpx.Response(200, json={"count": 200})

    only_usgs = {"usgs": contracts["usgs"]}
    measure_baselines(client_for(answer), only_usgs, ["usgs"], path, clock=lambda: NOW)
    entry = entries(path)["usgs"]
    assert len(entry["samples"]) == 29
    assert entry["note"].endswith("1 of 30 planned samples could not be read and was left out.")


def test_a_refusal_ends_the_sampling_at_once(contracts, client_for, path):
    requests = []

    def answer(request):
        requests.append(request)
        return httpx.Response(403)

    with pytest.raises(MonitorError, match="wikimedia.*HTTP 403"):
        measure_baselines(client_for(answer), contracts, ["wikimedia"], path, clock=lambda: NOW)
    assert len(requests) == 1  # the other 27 were never sent
    assert not path.exists()


def test_one_failing_feed_keeps_its_old_baseline_and_the_others_are_renewed(
    client_for, contracts, path, monkeypatch
):
    old = {"feed_id": "wikimedia", "baseline_count": 1, "note": "older", "samples": []}
    path.parent.mkdir()
    path.write_text(json.dumps({"version": 1, "feeds": [old]}), encoding="utf-8")

    def fail(*_, **__):
        raise FeedError("unreachable", "No answer")

    monkeypatch.setattr(wikimedia, "observe", fail)

    def answer(request):
        if request.url.host == "data.gharchive.org":
            return archive_file(4, pushes=1)
        return httpx.Response(200, json={"count": 200})

    with pytest.raises(MonitorError, match="wikimedia"):
        measure_baselines(client_for(answer), contracts, path=path, clock=lambda: NOW)

    renewed = entries(path)
    assert list(renewed) == ["gharchive", "wikimedia", "usgs"]  # the order of the contract
    assert renewed["wikimedia"] == old
    assert renewed["gharchive"]["baseline_count"] == 4
    assert renewed["usgs"]["baseline_count"] == 200
