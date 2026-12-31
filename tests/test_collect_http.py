"""Timeouts and retries, which every collector relies on."""

from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from time import monotonic

import httpx
import pytest

from data_monitor.http import (
    MAX_ATTEMPTS,
    FeedError,
    check_status,
    make_client,
    read_body,
    with_retries,
)

URL = "https://example.org/feed"


def fetch(client: httpx.Client) -> tuple[bytes, int]:
    def attempt() -> bytes:
        with client.stream("GET", URL) as response:
            check_status(response)
            return b"".join(read_body(response, give_up_at=monotonic() + 60))

    return with_retries(attempt)


def answers(*items):
    """Give one prepared answer per request. An exception is raised instead of returned."""
    queue = list(items)

    def answer(request):
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    answer.left = queue
    return answer


@pytest.mark.parametrize(
    "problem",
    [
        httpx.ConnectTimeout("slow"),
        httpx.ReadTimeout("slow"),
        httpx.ConnectError("refused"),
        httpx.RemoteProtocolError("cut off"),
        httpx.Response(429),
        httpx.Response(500),
        httpx.Response(503),
    ],
    ids=lambda problem: getattr(problem, "status_code", type(problem).__name__),
)
def test_problems_that_may_pass_are_tried_again(client_for, waits, problem):
    result = fetch(client_for(answers(problem, httpx.Response(200, content=b"data"))))
    assert result == (b"data", 2)
    assert len(waits) == 1


@pytest.mark.parametrize("status, meaning", [(403, "refused"), (404, "missing")])
def test_other_refusals_are_final(client_for, waits, status, meaning):
    answer = answers(httpx.Response(status), httpx.Response(200))
    with pytest.raises(FeedError) as caught:
        fetch(client_for(answer))
    assert (caught.value.fetch_status, caught.value.http_status) == (meaning, status)
    assert caught.value.attempts == 1
    assert len(answer.left) == 1  # the second answer was never asked for
    assert waits == []


def test_being_asked_to_slow_down_for_good_is_a_refusal_and_not_a_fault_of_the_feed(client_for):
    with pytest.raises(FeedError) as caught:
        fetch(client_for(lambda request: httpx.Response(429)))
    assert (caught.value.fetch_status, caught.value.attempts) == ("refused", MAX_ATTEMPTS)


def test_gives_up_after_a_few_tries_with_growing_pauses(client_for, waits):
    with pytest.raises(FeedError) as caught:
        fetch(client_for(lambda request: httpx.Response(503)))
    assert caught.value.attempts == MAX_ATTEMPTS
    assert (caught.value.fetch_status, caught.value.http_status) == ("unreachable", 503)
    assert len(waits) == MAX_ATTEMPTS - 1
    assert waits == sorted(waits)
    assert 0 < waits[0] < 2 < waits[-1] < 10


def test_waits_as_long_as_the_server_asks(client_for, waits):
    soon = format_datetime(datetime.now(UTC) + timedelta(seconds=20), usegmt=True)
    fetch(
        client_for(
            answers(
                httpx.Response(429, headers={"Retry-After": "7"}),
                httpx.Response(503, headers={"Retry-After": soon}),
                httpx.Response(429, headers={"Retry-After": "not a time"}),
                httpx.Response(200),
            )
        )
    )
    assert waits[0] == 7
    assert 15 < waits[1] <= 20
    assert 0 < waits[2] < 10  # falls back to our own pause


def test_never_returns_earlier_than_asked(client_for, waits):
    # An hour is too long to wait inside a run. Trying again sooner would ignore the request.
    answer = answers(httpx.Response(429, headers={"Retry-After": "3600"}), httpx.Response(200))
    with pytest.raises(FeedError) as caught:
        fetch(client_for(answer))
    assert caught.value.http_status == 429
    assert waits == []


def test_a_download_that_trickles_for_ever_is_abandoned(client_for):
    def trickle():
        while True:
            yield b"x"

    client = client_for(lambda request: httpx.Response(200, content=trickle()))
    with (
        client.stream("GET", URL) as response,
        pytest.raises(FeedError, match="Ran out of time") as caught,
    ):
        for _ in read_body(response, give_up_at=monotonic() - 1):
            pass
    assert caught.value.retry
    assert caught.value.bytes_read == 1


def test_a_connection_lost_halfway_reports_what_did_arrive(client_for):
    def broken():
        yield b"half"
        raise httpx.ReadError("lost, at an address nobody else should see")

    with pytest.raises(FeedError) as caught:
        fetch(client_for(lambda request: httpx.Response(200, content=broken())))
    assert (caught.value.fetch_status, caught.value.bytes_read) == ("unreachable", 4)
    assert "address" not in str(caught.value)


def test_user_agent_names_the_program_and_the_contact_page_only_if_there_is_one():
    with make_client("https://example.org/about") as client:
        assert "(https://example.org/about)" in client.headers["User-Agent"]
    with make_client() as client:
        assert client.headers["User-Agent"].startswith("data-monitor-bot/")
        assert "http" not in client.headers["User-Agent"].replace("python-httpx", "")
