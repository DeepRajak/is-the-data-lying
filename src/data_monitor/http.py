"""HTTP for every feed: timeouts, polite retries, and one kind of error."""

import random
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from time import monotonic, sleep

import httpx

from data_monitor import __version__

MAX_ATTEMPTS = 4
MAX_PAUSE_SECONDS = 30.0
TIMEOUT = httpx.Timeout(connect=10, read=15, write=10, pool=60)


class FeedError(Exception):
    """A feed could not be read. Carries what the observation needs to say about it."""

    def __init__(
        self,
        fetch_status: str,
        message: str,
        *,
        response: httpx.Response | None = None,
        retry: bool = False,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.fetch_status = fetch_status  # missing, unreachable, invalid or refused
        self.http_status = response.status_code if response is not None else None
        self.bytes_read = response.num_bytes_downloaded if response is not None else 0
        self.retry = retry
        self.retry_after = retry_after
        self.attempts = 1


def make_client(
    contact: str | None = None, transport: httpx.BaseTransport | None = None
) -> httpx.Client:
    """One client for the whole run. `transport` lets tests replace the network."""
    # The form Wikimedia asks for: name/version (contact) library/version.
    about = contact or "open data feed checker"
    user_agent = f"data-monitor-bot/{__version__} ({about}) python-httpx/{httpx.__version__}"
    return httpx.Client(
        headers={"User-Agent": user_agent},
        timeout=TIMEOUT,
        follow_redirects=True,
        transport=transport,
    )


def with_retries[T](attempt: Callable[[], T]) -> tuple[T, int]:
    """Run `attempt` until it works. Returns its result and how many tries that took.

    Only failures that may go away by themselves are repeated. The last FeedError is raised.
    """
    for number in range(1, MAX_ATTEMPTS + 1):
        try:
            return attempt(), number
        except httpx.RequestError as error:
            failure = connection_failure(error)
        except FeedError as error:
            failure = error
        failure.attempts = number
        pause = pause_seconds(number, failure.retry_after)
        if not failure.retry or number == MAX_ATTEMPTS or pause > MAX_PAUSE_SECONDS:
            raise failure
        sleep(pause)
    raise AssertionError("unreachable: the loop always returns or raises")


def pause_seconds(attempt: int, retry_after: float | None) -> float:
    """How long to wait before the next try.

    If the server names a time, that is what we wait. Should it be longer than MAX_PAUSE_SECONDS,
    the caller gives up and leaves it to the next run, rather than coming back too soon.
    """
    if retry_after is not None:
        return max(retry_after, 0.0)
    # Double the wait each time. The random part stops many clients returning at the same moment.
    return 2.0 ** (attempt - 1) * random.uniform(0.75, 1.25)


def check_status(response: httpx.Response, retry_server_errors: bool = True) -> None:
    """Raise a FeedError unless the server answered with a success."""
    status = response.status_code
    if response.is_success:
        return
    if status in (404, 410):
        meaning, reason = "missing", "Nothing was found at this address"
    elif status >= 500:
        meaning, reason = "unreachable", "The server reported a problem of its own"
    # The rest is about this checker and says nothing about the feed, so it is never stored.
    elif status == 429:
        meaning, reason = "refused", "The server asked our checker to slow down"
    else:
        meaning, reason = "refused", "The server refused our checker"
    raise FeedError(
        meaning,
        f"{reason} (HTTP {status})",
        response=response,
        retry=status == 429 or (status >= 500 and retry_server_errors),
        retry_after=parse_retry_after(response.headers.get("Retry-After")),
    )


def parse_retry_after(header: str | None) -> float | None:
    """Read a Retry-After header, which holds either a number of seconds or a date."""
    if not header:
        return None
    if header.isdecimal():
        return float(header)
    when = parse_http_date(header)
    return (when - datetime.now(UTC)).total_seconds() if when else None


def parse_http_date(header: str | None) -> datetime | None:
    """Read a date from an HTTP header. None if it is absent, unreadable or has no time zone."""
    try:
        when = parsedate_to_datetime(header)
    except (TypeError, ValueError):
        return None
    return when if when.tzinfo else None


def read_body(response: httpx.Response, give_up_at: float) -> Iterator[bytes]:
    """Yield the body in chunks, until `give_up_at` on the monotonic clock.

    A read timeout only notices silence. The overall limit also catches a server that keeps
    sending a few bytes for ever.
    """
    try:
        for chunk in response.iter_bytes():
            yield chunk
            if monotonic() > give_up_at:
                raise FeedError(
                    "unreachable", "Ran out of time while reading", response=response, retry=True
                )
    except httpx.RequestError as error:
        raise connection_failure(error, response) from error


def connection_failure(
    error: httpx.RequestError, response: httpx.Response | None = None
) -> FeedError:
    """Describe a network problem without its raw text, which can hold local details."""
    if isinstance(error, httpx.TimeoutException):
        message = "The server took too long to answer"
    else:
        message = f"The connection failed ({type(error).__name__})"
    return FeedError("unreachable", message, response=response, retry=True)
