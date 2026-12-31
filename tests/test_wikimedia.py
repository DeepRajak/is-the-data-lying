"""Tests for the Wikimedia collector and the event stream format, against made-up streams."""

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from data_monitor.feeds import wikimedia
from data_monitor.feeds.sse import iter_event_data
from data_monitor.http import MAX_ATTEMPTS, FeedError
from data_monitor.observation import validate_observation

HOUR = datetime(2026, 12, 31, 6, tzinfo=UTC)
NOW = HOUR + timedelta(minutes=20)


def event(name: str, seconds: float, kind: str = "edit", **changes) -> dict:
    """An ordinary event, dated `seconds` after the start of the window."""
    when = HOUR + timedelta(seconds=seconds)
    record = {
        "meta": {"id": name, "domain": "example.org", "dt": when.isoformat()},
        "type": kind,
        "title": "A page",
        "user": "someone",
        "wiki": "examplewiki",
        "timestamp": int(when.timestamp()),
        "bot": False,
        "server_name": "example.org",
    }
    return record | changes


def canary(seconds: float) -> dict:
    """An artificial test event. It has little more than its meta part."""
    when = HOUR + timedelta(seconds=seconds)
    return {"meta": {"id": f"canary {seconds}", "domain": "canary", "dt": when.isoformat()}}


def stream(*events: object) -> bytes:
    body = b":ok\n\n"
    for item in events:
        body += b"event: message\nid: []\ndata: " + json.dumps(item).encode() + b"\n\n"
    return body


# Enough traffic from just after the window to show that the window is complete.
AFTERWARDS = [event(f"after {n}", 60 + n / 10) for n in range(wikimedia.EVENTS_PAST_END)]


@pytest.fixture
def observe(client_for, contracts):
    def run(*bodies, mode: str = "backfill", now: datetime = NOW) -> dict:
        """Observe the hour, with one prepared answer for each connection."""
        queue = list(bodies)
        run.requests = []

        def answer(request):
            run.requests.append(request)
            body = queue.pop(0)
            if isinstance(body, httpx.Response):
                return body
            return httpx.Response(200, content=body)

        client = client_for(answer)
        result = wikimedia.observe(client, contracts["wikimedia"], HOUR, mode, clock=lambda: now)
        validate_observation(result)
        return result

    return run


# --- Which events count ---


def test_counts_events_by_their_own_time_from_start_up_to_but_not_including_the_end(observe):
    result = observe(
        stream(
            event("before", -0.001),
            event("first", 0),
            event("log entry", 30, "log"),
            event("just after the end", 60),
            event("arrived late but in time", 59.999),
            *AFTERWARDS,
        )
    )
    assert result["record_count"] == 3
    assert result["category_counts"] == [
        {"category": "edit", "record_count": 2},
        {"category": "log", "record_count": 1},
    ]
    assert result["delay_seconds"] is None
    assert len(observe.requests) == 1
    assert observe.requests[0].url.params["since"] == "2026-12-31T05:59:55Z"


def test_canary_events_are_neither_counted_nor_checked(observe):
    result = observe(stream(event("real", 1), canary(2), canary(3), *AFTERWARDS))
    assert result["record_count"] == 1
    assert result["records_missing_required"] == 0
    assert result["invalid_record_count"] == 0


def test_canary_events_do_not_show_that_the_window_has_ended(observe):
    ahead = [canary(60 + n / 10) for n in range(wikimedia.EVENTS_PAST_END + 50)]
    assert observe(stream(*ahead, event("real", 1), *AFTERWARDS))["record_count"] == 1


def test_the_idle_data_centre_does_not_end_the_reading_early(observe):
    # Seen in reality: replaying a minute from a week ago began with 5,000 ordinary events from
    # the days after it, before the first event of the minute itself.
    days_ahead = [event(f"idle {n}", 3600 + 60 * n, "log") for n in range(1000)]
    result = observe(stream(*days_ahead, event("one", 1), event("two", 2), *AFTERWARDS))
    assert result["record_count"] == 2


def test_missing_fields_and_repeats_are_found(observe):
    result = observe(
        stream(event("a", 1), event("a", 2), event("b", 3, user=None), event("c", 4, bot=False)),
        # The first answer ends too early, so everything is counted again from the second.
        stream(event("a", 1), event("a", 2), event("b", 3, user=None), *AFTERWARDS),
    )
    assert result["attempts"] == 2
    assert result["record_count"] == 3
    assert result["duplicate_count"] == 1
    assert result["missing_fields"] == [{"field": "user", "missing_count": 1}]


def test_events_without_a_usable_time_are_unreadable(observe):
    no_time = event("no time", 5, meta={"id": "x", "domain": "example.org"})
    no_meta = event("no meta", 5, meta="text")
    result = observe(stream(event("a", 1), no_time, no_meta, [], *AFTERWARDS))
    assert (result["record_count"], result["invalid_record_count"]) == (1, 3)


# --- When the stream misbehaves ---


def test_a_stream_nobody_can_read_is_invalid_not_unreachable(observe):
    changed_format = [{"when": "2026-12-31", "what": n} for n in range(500)]
    with pytest.raises(FeedError) as caught:
        observe(*[stream(*changed_format)] * MAX_ATTEMPTS)
    assert caught.value.fetch_status == "invalid"


def test_a_stream_that_keeps_closing_early_is_a_failure_not_a_low_count(observe):
    with pytest.raises(FeedError) as caught:
        observe(*[stream(event("one", 1), event("two", 2))] * MAX_ATTEMPTS)
    assert caught.value.fetch_status == "unreachable"
    assert caught.value.attempts == MAX_ATTEMPTS


def test_a_stalled_connection_is_tried_again(observe):
    def stalls():
        yield stream(event("one", 1))
        raise httpx.ReadTimeout("nothing arrived")

    result = observe(stalls(), stream(event("one", 1), *AFTERWARDS))
    assert (result["attempts"], result["record_count"]) == (2, 1)


def test_an_attempt_that_takes_too_long_is_abandoned(observe, monkeypatch):
    monkeypatch.setattr(wikimedia, "ATTEMPT_SECONDS", -1)
    with pytest.raises(FeedError, match="Ran out of time"):
        observe(*[stream(event("one", 1), *AFTERWARDS)] * MAX_ATTEMPTS)


# --- How far behind the stream is ---


@pytest.mark.parametrize("age, delay", [(90, 90), (-0.4, 0)])
def test_a_live_check_measures_the_age_of_the_newest_event(observe, age, delay):
    seconds = (NOW - HOUR).total_seconds() - age
    fresh = [canary(seconds + 50)] + [event(f"new {n}", seconds - n) for n in range(10)]
    result = observe(stream(event("one", 1), *AFTERWARDS), stream(*fresh), mode="live")
    assert result["delay_seconds"] == pytest.approx(delay)
    # A connection without "since" starts at the present.
    assert "since" not in observe.requests[1].url.params


def test_a_stream_that_is_silent_now_is_a_failure_even_if_the_replay_works(observe):
    silent = [stream(canary(1200))] * MAX_ATTEMPTS
    with pytest.raises(FeedError) as caught:
        observe(stream(event("one", 1), *AFTERWARDS), *silent, mode="live")
    assert caught.value.fetch_status == "unreachable"


# --- Wikimedia's rules for automated clients ---


def test_every_connection_is_preceded_by_the_pause_wikimedia_asks_for(observe, waits):
    observe(stream(event("one", 1), *AFTERWARDS), stream(*AFTERWARDS), mode="live")
    assert len(observe.requests) == 2
    assert waits == [1, 1]


def test_a_server_error_is_not_followed_by_another_request(observe):
    with pytest.raises(FeedError) as caught:
        observe(httpx.Response(503), stream(event("one", 1), *AFTERWARDS))
    assert caught.value.http_status == 503
    assert len(observe.requests) == 1


def test_an_hour_is_checked_once_its_first_minute_has_settled():
    assert wikimedia.newest_hour(HOUR + timedelta(seconds=119)) == HOUR - timedelta(hours=1)
    assert wikimedia.newest_hour(HOUR + timedelta(seconds=120)) == HOUR


# --- The server-sent events format ---


def test_event_data_may_span_lines_and_other_lines_are_ignored():
    body = b": a comment\n\nevent: message\nid: 7\ndata: one\ndata:two\n\n\n"
    body += b"retry: 5\n\ndata: three\n\n"
    assert list(iter_event_data([body])) == [b"one\ntwo", b"three"]


@pytest.mark.parametrize("line_end", [b"\n", b"\r\n"])
def test_events_survive_being_cut_into_pieces_anywhere(line_end):
    # U+2028 and U+0085 count as line breaks in text, but not in this format.
    title = "caf\u00e9 \u2028 \u0085".encode()
    body = b"data: " + title + b"\ndata: x\n\ndata: y\n\n"
    body = body.replace(b"\n", line_end)
    for size in range(1, len(body) + 1):
        pieces = [body[start : start + size] for start in range(0, len(body), size)]
        assert list(iter_event_data(pieces)) == [title + b"\nx", b"y"]


def test_an_event_cut_off_by_the_end_of_the_stream_is_dropped():
    assert list(iter_event_data([b"data: whole\n\ndata: ha"])) == [b"whole"]
    assert list(iter_event_data([b"data: whole\n\ndata: not closed\n"])) == [b"whole"]
