"""Wikimedia recent changes: a live stream, measured over the first minute of each hour.

The stream can be replayed from a past moment. That is what makes the count exact: ask for events
from just before the minute, then count those whose own time falls inside it.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from time import monotonic, sleep

import httpx

from data_monitor.feeds.sse import iter_event_data
from data_monitor.http import FeedError, check_status, read_body, with_retries
from data_monitor.observation import (
    Tally,
    delay_between,
    floor_hour,
    format_time,
    get_field,
    new_observation,
    parse_json,
    parse_time,
    utc_now,
)

URL = "https://stream.wikimedia.org/v2/stream/recentchange"

# Wikimedia's robot policy (https://w.wiki/4wJS) asks automated clients to say how to reach their
# owner, to open one connection at a time and to leave a second between them. An early version of
# this collector did none of that and was refused: HTTP 403, with a link to the policy.
NEEDS_CONTACT = True
AT_ONCE = 1
SECONDS_BETWEEN = 1

CATCHES_UP = True
WINDOW = timedelta(minutes=1)
LEAD_IN = timedelta(seconds=5)  # start early, because events arrive slightly out of order
SETTLING_TIME = timedelta(minutes=1)  # wait until there are events past the end of the window
ATTEMPT_SECONDS = 25  # connections do stall, so give up and try again

# The window is complete once this many events from the minutes just after it have arrived.
EVENTS_PAST_END = 300
JUST_AFTER = timedelta(minutes=5)

LIVE_EVENTS = 10  # how many fresh events to look at when measuring the delay
LIVE_SECONDS = 15


def newest_hour(now: datetime) -> datetime:
    """The last hour whose first minute is over and has settled."""
    return floor_hour(now - WINDOW - SETTLING_TIME)


def window_for(hour: datetime, mode: str, now: datetime) -> tuple[datetime, datetime]:
    """The first minute of the hour, in both modes."""
    return hour, hour + WINDOW


def observe(
    client: httpx.Client,
    contract: dict,
    hour: datetime,
    mode: str,
    clock: Callable[[], datetime] = utc_now,
) -> dict:
    """Count the events of one minute and, in a live check, measure how late the stream is."""
    window = window_for(hour, mode, clock())
    (tally, response), attempts = with_retries(lambda: read_window(client, contract, *window))
    # A replay says nothing about how far behind the stream is now, so only a live check asks.
    delay = measure_delay(client, clock) if mode == "live" else None
    return new_observation(
        "wikimedia",
        hour,
        window,
        mode,
        clock(),
        http_status=response.status_code,
        attempts=attempts,
        bytes_read=response.num_bytes_downloaded,
        delay_seconds=delay,
        **tally.measurements(),
    )


def read_window(
    client: httpx.Client, contract: dict, start: datetime, end: datetime
) -> tuple[Tally, httpx.Response]:
    """Replay the stream from just before `start` and count the events in [start, end).

    Knowing when to stop is the hard part. Two data centres feed this stream. One carries nearly
    all the traffic. The other is almost idle, and everything it has sent since `start` can arrive
    first: replaying a minute from last week begins with thousands of events from the days after
    it. Those do not show that the busy one is past our window. Events from the few minutes just
    after the window do, because the idle data centre never has 300 of them.
    """
    give_up_at = monotonic() + ATTEMPT_SECONDS
    tally = Tally(contract, id_field="meta.id")
    past_end = 0
    since = {"since": format_time(start - LEAD_IN)}
    with _connect(client, since) as response:
        for event, when in _real_events(read_body(response, give_up_at)):
            if when is None:
                tally.unreadable += 1  # without a time it cannot be placed in or out of the window
                if tally.unreadable >= EVENTS_PAST_END and not (tally.records or past_end):
                    message = "None of the events could be read"
                    raise FeedError("invalid", message, response=response, retry=True)
            elif start <= when < end:
                tally.add(event)
            elif end <= when < end + JUST_AFTER:
                past_end += 1
                if past_end >= EVENTS_PAST_END:
                    return tally, response
    raise FeedError(
        "unreachable", "The stream closed before the minute was over", response=response, retry=True
    )


def measure_delay(client: httpx.Client, clock: Callable[[], datetime]) -> float:
    """How old the newest event is when we connect live.

    Raises if no events arrive. The replay reads the past, so this is the only sign that the stream
    has stopped since, and a stream that is silent now must not be shown as healthy.
    """

    def newest_event_age() -> float:
        give_up_at = monotonic() + LIVE_SECONDS
        times: list[datetime] = []
        with _connect(client) as response:
            for _, when in _real_events(read_body(response, give_up_at)):
                if when is not None:
                    times.append(when)
                if len(times) == LIVE_EVENTS:
                    return delay_between(max(times), clock())
        raise FeedError("unreachable", "The live stream closed early", retry=True)

    return with_retries(newest_event_age)[0]


@contextmanager
def _connect(client: httpx.Client, params: dict | None = None) -> Iterator[httpx.Response]:
    """Open the stream the way the robot policy asks."""
    sleep(SECONDS_BETWEEN)
    headers = {"Accept": "text/event-stream"}
    with client.stream("GET", URL, params=params, headers=headers) as response:
        # After a server error the policy wants 15 minutes of silence, so leave it to the next run.
        check_status(response, retry_server_errors=False)
        yield response


def _real_events(chunks: Iterator[bytes]) -> Iterator[tuple[object, datetime | None]]:
    """Yield each event with its own time, leaving out Wikimedia's artificial test events.

    Test events ("canaries") lack ordinary fields such as type, and they keep coming when real
    traffic has stopped. They must be dropped before anything is counted or checked.
    """
    for data in iter_event_data(chunks):
        event = parse_json(data)
        if get_field(event, "meta.domain") != "canary":
            yield event, parse_time(get_field(event, "meta.dt"))
