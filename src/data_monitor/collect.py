"""Check the recent hours of every feed and store one observation per feed per hour.

Live or backfill? An hour is "live" when it is the newest one its feed can be checked for at the
moment the run starts. Every older hour is "backfill". The difference matters for the delay: only a
live check can say how far behind the present Wikimedia or USGS is. GH Archive has a delay either
way, because its server reports when each file was published.

A broken feed is a finding, not a crash: it is stored like any other result. Two things are not
findings about the feed, so they are only logged: a server that refuses this checker, and a bug in
the checker itself. The hour then stays empty, and in time the page says "unknown".

The newest hour goes first. As soon as a feed cannot be reached, its remaining hours are left to the
next run instead of knocking on a closed door again and again.

GitHub sometimes starts the hourly run late or not at all. So every run looks back two days and
fills in the hours that are missing.
"""

import traceback
from collections import Counter
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from functools import partial
from threading import Event
from typing import NamedTuple

import httpx

from data_monitor.feeds import FEEDS
from data_monitor.http import FeedError
from data_monitor.observation import new_observation, utc_now, validate_observation
from data_monitor.storage import Storage, observation_key, save_observation, stored_observation

DEFAULT_HOURS = 48
# After a long outage there is a lot to catch up on. The rest waits for the next run.
MAX_TIME_PER_FEED = timedelta(minutes=8)

type Task = tuple[datetime, str]  # the hour to check, and its mode

# What can happen to one feed hour.
STORED = "stored"
KEPT = "already stored"
NOT_DUE = "not due yet"
REFUSED = "refused"
CRASHED = "check crashed"
SKIPPED = "skipped"
NOT_STORED = "not stored"

UNREACHED = "feeds not reached"  # counts whole feeds, not hours


class Result(NamedTuple):
    """What happened to one feed hour, and whether to stop checking that feed."""

    outcome: str
    line: str = ""  # for the log
    stop: bool = False  # leave this feed alone for the rest of the run


def collect(
    storage: Storage,
    client: httpx.Client,
    contracts: dict[str, dict],
    *,
    feed_ids: Iterable[str] = tuple(FEEDS),
    hours: int = DEFAULT_HOURS,
    clock: Callable[[], datetime] = utc_now,
) -> Counter[str]:
    """Check every feed. Returns how many feed hours ended in each outcome, and UNREACHED feeds."""
    outcomes: Counter[str] = Counter()

    def record(result: Result) -> None:
        outcomes[result.outcome] += 1
        if result.line:
            print(result.line)

    started_at = clock()
    unreached = 0
    for feed_id in feed_ids:  # one feed after another, to stay gentle on every service
        handle = stop_after_trouble(
            partial(check_and_store, storage, client, contracts[feed_id], clock),
            clock,
        )
        newest, *older = hours_to_check(feed_id, started_at, hours)
        first = handle(newest)
        record(first)
        unreached += first.stop and first.outcome == STORED
        skipped = 0
        with ThreadPoolExecutor(FEEDS[feed_id].AT_ONCE) as pool:
            # Recording here, not in the threads, keeps the lines whole and in order.
            for result in pool.map(handle, older):
                record(result)
                skipped += result.outcome == SKIPPED
        if skipped:
            print(f"{feed_id:<10} left alone until the next run, with {skipped} more to check")
    print("Summary: " + (", ".join(f"{n} {outcome}" for outcome, n in outcomes.items()) or "none"))
    if unreached:
        outcomes[UNREACHED] = unreached
    return outcomes


def stop_after_trouble(
    handle: Callable[[Task], Result], clock: Callable[[], datetime]
) -> Callable[[Task], Result]:
    """Wrap `handle` so that it does nothing more once a result says to stop, or time is up."""
    stopped = Event()  # shared by the threads that check one feed
    until = clock() + MAX_TIME_PER_FEED

    def guarded(task: Task) -> Result:
        if stopped.is_set() or clock() > until:
            return Result(SKIPPED)
        result = handle(task)
        if result.stop:
            stopped.set()
        return result

    return guarded


def hours_to_check(feed_id: str, now: datetime, hours: int) -> list[Task]:
    """The hours to look at, newest first, each with its mode."""
    newest = FEEDS[feed_id].newest_hour(now)
    return [
        (newest - timedelta(hours=age), "live" if age == 0 else "backfill") for age in range(hours)
    ]


def check_and_store(
    storage: Storage,
    client: httpx.Client,
    contract: dict,
    clock: Callable[[], datetime],
    task: Task,
) -> Result:
    """Check one feed hour, unless what is stored should stay as it is. Never raises."""
    hour, mode = task
    label = f"{contract['id']:<10} {hour:%Y-%m-%d %H}:00 UTC  {mode:<8}"
    try:
        if is_settled(stored_observation(storage, observation_key(contract["id"], hour)), mode):
            return Result(KEPT)
        try:
            observation = check(client, contract, hour, mode, clock)
        except FeedError as error:
            return Result(REFUSED, f"{label} REFUSED, so nothing is stored: {error}", stop=True)
        except Exception:
            # A bug in one collector must not take the other feeds down with it.
            traceback.print_exc()
            return Result(CRASHED, f"{label} THE CHECK CRASHED, so nothing is stored")
        if observation is None:
            return Result(NOT_DUE, f"{label} not published yet")
        saved = save_observation(storage, observation)
        return Result(
            STORED if saved else KEPT,
            f"{label} {describe(observation)}",
            stop=observation["fetch_status"] == "unreachable",
        )
    except Exception as error:
        # Only storage can fail here. Other hours and feeds may still get through, so go on.
        return Result(NOT_STORED, f"{label} NOT STORED: {error}")


def is_settled(stored: dict, mode: str) -> bool:
    """Whether a stored observation should be left alone.

    A good one always is. So is an hour whose feed could not be reached at the time: reading it
    later, once the feed is back, would erase the outage from the history.
    """
    status = stored.get("fetch_status")
    was_down = status == "unreachable" and stored.get("mode") == "live"
    return status == "ok" or (was_down and mode == "backfill")


def check(
    client: httpx.Client,
    contract: dict,
    hour: datetime,
    mode: str,
    clock: Callable[[], datetime],
) -> dict | None:
    """Observe one hour. A failure of the feed becomes an observation that says so.

    None means not due yet. If the server refuses this checker, the FeedError is raised.
    """
    feed = FEEDS[contract["id"]]
    try:
        observation = feed.observe(client, contract, hour, mode, clock)
    except FeedError as failure:
        if failure.fetch_status == "refused":
            raise
        now = clock()
        observation = new_observation(
            contract["id"],
            hour,
            feed.window_for(hour, mode, now),
            mode,
            now,
            fetch_status=failure.fetch_status,
            http_status=failure.http_status,
            error=str(failure),
            attempts=failure.attempts,
            bytes_read=failure.bytes_read,
        )
    if observation is not None:
        validate_observation(observation)
    return observation


def describe(observation: dict) -> str:
    """One readable line for the log."""
    if observation["fetch_status"] != "ok":
        tries = observation["attempts"]
        return f"{observation['fetch_status']}: {observation['error']} (tries: {tries})"
    delay = observation["delay_seconds"]
    timing = "" if delay is None else f", delay {delay:,.0f} s"
    return f"ok: {observation['record_count']:,} records{timing}"
