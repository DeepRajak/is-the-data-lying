"""Tests for the GH Archive collector, against made-up hourly files."""

import gzip
import json
import tracemalloc
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from data_monitor.feeds import gharchive
from data_monitor.http import MAX_ATTEMPTS, FeedError
from data_monitor.observation import validate_observation

HOUR = datetime(2026, 12, 30, 5, tzinfo=UTC)
HOUR_END = HOUR + timedelta(hours=1)
NOW = HOUR_END + timedelta(hours=3)


def event(number: int, kind: str = "PushEvent", **changes) -> bytes:
    record = {
        "id": str(number),
        "type": kind,
        "actor": {"id": 1},
        "repo": {"id": 2},
        "payload": {},
        "public": True,
        "created_at": "2026-12-30T05:00:00Z",
    }
    return json.dumps(record | changes, ensure_ascii=False).encode("utf-8")


GOOD_FILE = gzip.compress(b"\n".join(event(number) for number in range(3)))


@pytest.fixture
def observe(client_for, contracts):
    def run(answer, now: datetime = NOW, mode: str = "live"):
        client = client_for(answer if callable(answer) else lambda request: answer)
        contract = contracts["gharchive"]
        observation = gharchive.observe(client, contract, HOUR, mode, clock=lambda: now)
        if observation:
            validate_observation(observation)
        return observation

    return run


def test_counts_everything_the_checks_need(observe):
    lines = [
        event(1),
        event(1),  # repeated
        event(2, "WatchEvent", org={"id": 3}),
        event(3, "WatchEvent", actor=None, surprise=True),
        b"",  # an empty line is not a record
        b'{"id": "4", "type": ',  # cut off
        b"[]",  # valid JSON, but not an event
        event(5, title="a separator \u2028 inside a value"),
    ]
    # The last line has no line break after it, as in many real files.
    result = observe(httpx.Response(200, content=gzip.compress(b"\n".join(lines))))

    assert result["record_count"] == 5
    assert result["invalid_record_count"] == 2
    assert result["duplicate_count"] == 1
    assert result["records_missing_required"] == 1
    assert result["missing_fields"] == [{"field": "actor", "missing_count": 1}]
    assert result["unexpected_fields"] == ["surprise", "title"]
    assert result["category_counts"] == [
        {"category": "PushEvent", "record_count": 3},
        {"category": "WatchEvent", "record_count": 2},
    ]


def test_reads_a_file_made_of_several_gzip_parts(observe):
    parts = gzip.compress(event(1) + b"\n") + gzip.compress(event(2) + b"\n")
    assert observe(httpx.Response(200, content=parts))["record_count"] == 2


def test_the_hour_in_the_address_is_not_zero_padded(observe):
    asked = []

    def answer(request):
        asked.append(str(request.url))
        return httpx.Response(200, content=GOOD_FILE)

    observe(answer)
    assert asked == ["https://data.gharchive.org/2026-12-30-5.json.gz"]


@pytest.mark.parametrize("mode", ["live", "backfill"])
@pytest.mark.parametrize(
    "last_modified, delay",
    [
        ("Wed, 30 Dec 2026 06:05:03 GMT", 303),
        ("Wed, 30 Dec 2026 05:59:58 GMT", 0),  # clocks differ a little: never negative
        ("nonsense", None),
        (None, None),
    ],
)
def test_the_delay_is_known_in_both_modes(observe, mode, last_modified, delay):
    headers = {"Last-Modified": last_modified} if last_modified else {}
    result = observe(httpx.Response(200, content=GOOD_FILE, headers=headers), mode=mode)
    assert result["delay_seconds"] == delay
    assert (result["source_published_at"] is None) == (delay is None)


def test_a_file_that_is_not_there_yet_is_only_missing_after_the_contracts_limit(observe):
    not_found = httpx.Response(404)
    assert observe(not_found, now=HOUR_END + timedelta(minutes=3)) is None
    assert observe(not_found, now=HOUR_END + timedelta(hours=2)) is None
    with pytest.raises(FeedError) as caught:
        observe(not_found, now=HOUR_END + timedelta(hours=2, seconds=1))
    assert caught.value.fetch_status == "missing"


def test_a_server_fault_soon_after_the_hour_is_not_mistaken_for_not_yet(observe):
    with pytest.raises(FeedError) as caught:
        observe(httpx.Response(503), now=HOUR_END + timedelta(minutes=3))
    assert caught.value.fetch_status == "unreachable"


@pytest.mark.parametrize(
    "content",
    [
        GOOD_FILE[:-6],
        GOOD_FILE[:5],
        GOOD_FILE[:-8] + b"\0\0\0\0" + GOOD_FILE[-4:],
        b"<html>Sorry</html>",
        b"",
    ],
    ids=["cut short", "cut in the header", "wrong checksum", "a web page", "zero bytes"],
)
def test_a_damaged_file_is_invalid_after_retries(observe, content):
    requests = []

    def answer(request):
        requests.append(request)
        return httpx.Response(200, content=content)

    with pytest.raises(FeedError) as caught:
        observe(answer)
    assert (caught.value.fetch_status, caught.value.http_status) == ("invalid", 200)
    assert caught.value.bytes_read == len(content)
    assert len(requests) == caught.value.attempts == MAX_ATTEMPTS


def test_a_second_try_starts_counting_from_zero(observe):
    contents = [GOOD_FILE[:-6], GOOD_FILE]
    result = observe(lambda request: httpx.Response(200, content=contents.pop(0)))
    assert (result["record_count"], result["duplicate_count"]) == (3, 0)
    assert result["attempts"] == 2
    assert result["bytes_read"] == len(GOOD_FILE)


def test_a_compressed_but_empty_file_is_a_valid_count_of_zero(observe):
    assert observe(httpx.Response(200, content=gzip.compress(b"")))["record_count"] == 0


def test_a_big_file_is_never_held_in_memory(observe):
    lines = b"\n".join(event(number, payload="x" * 100_000) for number in range(400))
    assert len(lines) > 40_000_000
    answer = httpx.Response(200, content=gzip.compress(lines, compresslevel=1))
    del lines

    tracemalloc.start()
    try:
        assert observe(answer)["record_count"] == 400
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 5_000_000


def test_the_newest_hour_is_the_last_one_that_has_ended():
    assert gharchive.newest_hour(datetime(2026, 12, 31, 0, 1, tzinfo=UTC)) == datetime(
        2026, 12, 30, 23, tzinfo=UTC
    )
