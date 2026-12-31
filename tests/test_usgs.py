"""Tests for the USGS collector, against made-up answers."""

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from data_monitor.feeds import usgs
from data_monitor.http import MAX_ATTEMPTS, FeedError
from data_monitor.observation import validate_observation

HOUR = datetime(2026, 12, 31, 9, tzinfo=UTC)
NOW = datetime(2026, 12, 31, 9, 40, 30, tzinfo=UTC)
GENERATED = datetime(2026, 12, 31, 9, 38, tzinfo=UTC)


def quake(name: str, **changes) -> dict:
    properties = {
        "mag": 1.2,
        "place": "somewhere",
        "time": 1798700000000,
        "updated": 1798700100000,
        "type": "earthquake",
        "status": "automatic",
    }
    feature = {"type": "Feature", "id": name, "geometry": {"type": "Point"}}
    if "geometry" in changes:
        feature["geometry"] = changes.pop("geometry")
    return feature | {"properties": properties | changes}


def document(*features: object, generated: object = GENERATED) -> bytes:
    if isinstance(generated, datetime):
        generated = int(generated.timestamp() * 1000)
    return json.dumps({"metadata": {"generated": generated}, "features": features}).encode()


@pytest.fixture
def observe(client_for, contracts):
    def run(body: bytes, mode: str = "live", hour: datetime = HOUR) -> dict:
        run.requests = []

        def answer(request):
            run.requests.append(request)
            return httpx.Response(200, content=body)

        client = client_for(answer)
        result = usgs.observe(client, contracts["usgs"], hour, mode, clock=lambda: NOW)
        validate_observation(result)
        return result

    return run


def test_a_live_check_covers_the_day_before_the_file_was_made(observe):
    result = observe(document(quake("a"), quake("b", type="quarry blast"), quake("a")))
    assert (result["window_start"], result["window_end"]) == (
        "2026-12-30T09:38:00Z",
        "2026-12-31T09:38:00Z",
    )
    assert result["delay_seconds"] == 150
    assert result["source_published_at"] == "2026-12-31T09:38:00Z"
    assert (result["record_count"], result["duplicate_count"]) == (3, 1)
    assert result["category_counts"] == [
        {"category": "earthquake", "record_count": 2},
        {"category": "quarry blast", "record_count": 1},
    ]
    assert str(observe.requests[0].url) == usgs.LIVE_URL


def test_a_file_that_seems_to_come_from_the_future_has_no_delay(observe):
    result = observe(document(quake("a"), generated=NOW + timedelta(seconds=2)))
    assert result["delay_seconds"] == 0


def test_a_missing_position_counts_but_an_unknown_magnitude_is_normal(observe):
    result = observe(document(quake("a", geometry=None), quake("b", mag=None), quake("c", time=0)))
    assert result["missing_fields"] == [{"field": "geometry", "missing_count": 1}]
    assert result["records_missing_required"] == 1


def test_a_backfill_asks_the_catalogue_for_the_day_up_to_the_end_of_the_hour(observe):
    result = observe(document(quake("a")), mode="backfill", hour=HOUR - timedelta(hours=9))
    query = observe.requests[0].url
    assert query.path == "/fdsnws/event/1/query"
    assert dict(query.params) == {
        "format": "geojson",
        "starttime": "2026-12-30T01:00:00Z",
        "endtime": "2026-12-31T01:00:00Z",
    }
    assert result["window_end"] == "2026-12-31T01:00:00Z"
    # The catalogue answers on the spot, so its timing says nothing about the feed.
    assert result["delay_seconds"] is None
    assert result["source_published_at"] is None


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"<html>Down for maintenance</html>",
        document(quake("a"))[:-20],
        b"[]",
        b'{"metadata": {"generated": 1798710042000}}',
        b'{"metadata": {"generated": 1798710042000}, "features": {"a": 1}}',
        document(quake("a"), generated=None),
        document(quake("a"), generated="soon"),
        document(quake("a"), generated=10**30),
    ],
)
def test_an_answer_that_is_not_the_expected_document_is_invalid(observe, body):
    with pytest.raises(FeedError) as caught:
        observe(body)
    assert caught.value.fetch_status == "invalid"
    assert len(observe.requests) == MAX_ATTEMPTS


def test_one_odd_entry_does_not_spoil_the_rest(observe):
    result = observe(document(quake("a"), None, "text"))
    assert (result["record_count"], result["invalid_record_count"]) == (1, 2)


def test_counting_needs_a_number_from_the_catalogue(client_for):
    counts = [b'{"count": 225, "maxAllowed": 20000}'] + [b'{"error": "busy"}'] * MAX_ATTEMPTS
    client = client_for(lambda request: httpx.Response(200, content=counts.pop(0)))
    assert usgs.count_events(client, HOUR - usgs.WINDOW, HOUR) == 225
    with pytest.raises(FeedError):
        usgs.count_events(client, HOUR - usgs.WINDOW, HOUR)
