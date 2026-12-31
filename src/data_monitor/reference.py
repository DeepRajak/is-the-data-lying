"""Measure what normal looks like. Run by hand now and then; the results are committed.

Baselines are fixed on purpose. A rolling average would slowly accept a decline as the new normal.
Samples are read with the same code as the hourly checks, so both count in the same way.
"""

import json
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from statistics import median
from threading import Event

import httpx

from data_monitor.config import BASELINES_PATH, HISTORY_PATH, MonitorError
from data_monitor.feeds import gharchive, usgs, wikimedia
from data_monitor.http import FeedError
from data_monitor.observation import floor_hour, format_time, utc_now
from data_monitor.storage import LocalStorage

SAMPLES_AT_ONCE = 4
ENOUGH_SAMPLES = 0.75

# Two Wednesdays and two Saturdays, long before the archive collapsed in August 2026.
GHARCHIVE_DATES = [date(2025, 12, 10), date(2025, 12, 13), date(2026, 1, 7), date(2026, 1, 10)]
GHARCHIVE_HOURS = [3, 9, 15, 21]
WIKIMEDIA_DAYS = 7  # the stream can only be replayed for a little longer than this
WIKIMEDIA_HOURS = [0, 6, 12, 18]
USGS_DAYS = 30

# One hour a week for a year: every Wednesday at 15:00 UTC.
HISTORY_START = datetime(2025, 12, 31, 15, tzinfo=UTC)
HISTORY_WEEKS = 53


@dataclass(frozen=True)
class Plan:
    """What to sample for one feed, and how the page explains it."""

    hours: list[datetime]
    measure: Callable[[datetime], dict]
    note: str
    at_once: int = SAMPLES_AT_ONCE


def plan_gharchive(client: httpx.Client, contract: dict, today: date) -> Plan:
    """Four hours a day on four days from before the archive began to shrink."""
    *first_dates, last_date = map(plain_date, GHARCHIVE_DATES)
    return Plan(
        hours=[at(day, hour) for day in GHARCHIVE_DATES for hour in GHARCHIVE_HOURS],
        measure=lambda hour: {"record_count": archive_counts(client, contract, hour)[0]},
        note=(
            "Median number of events in the hourly files for 03:00, 09:00, 15:00 and 21:00 UTC on "
            f"{', '.join(first_dates)} and {last_date}. These are two Wednesdays and two "
            "Saturdays from before the archive began to shrink."
        ),
    )


def plan_wikimedia(client: httpx.Client, contract: dict, today: date) -> Plan:
    """Four first minutes a day over the past days that the stream can still replay."""
    days = days_before(today, WIKIMEDIA_DAYS)

    def measure(hour: datetime) -> dict:
        observation = wikimedia.observe(client, contract, hour, "backfill")
        return {"record_count": observation["record_count"]}

    return Plan(
        hours=[at(day, hour) for day in days for hour in WIKIMEDIA_HOURS],
        measure=measure,
        note=(
            "Median number of events in the first minute after 00:00, 06:00, 12:00 and 18:00 UTC, "
            f"on each of the {len(days)} days from {plain_date(days[0])} to {plain_date(days[-1])}."
        ),
        at_once=wikimedia.AT_ONCE,
    )


def plan_usgs(client: httpx.Client, contract: dict, today: date) -> Plan:
    """One full day of earthquakes for each of the past days."""
    days = days_before(today, USGS_DAYS)

    def measure(hour: datetime) -> dict:
        start, end = usgs.window_for(hour, "backfill", hour)
        return {"record_count": usgs.count_events(client, start, end)}

    return Plan(
        # The 24 hours up to midnight belong to the last hour of the day, as in a backfill.
        hours=[at(day, 23) for day in days],
        measure=measure,
        note=(
            "Median number of earthquakes recorded per full UTC day, over the "
            f"{len(days)} days from {plain_date(days[0])} to {plain_date(days[-1])}."
        ),
    )


PLANS = {"gharchive": plan_gharchive, "wikimedia": plan_wikimedia, "usgs": plan_usgs}


def measure_baselines(
    client: httpx.Client,
    contracts: dict[str, dict],
    feed_ids: Iterable[str] = tuple(PLANS),
    path: Path = BASELINES_PATH,
    clock: Callable[[], datetime] = utc_now,
) -> None:
    """Sample each feed and write its baseline.

    A feed that cannot be sampled well enough gets no new baseline. The others still get theirs,
    and an earlier baseline for the failed feed stays, since it still says when it was measured.
    """
    baselines = {}
    if path.exists():
        earlier = json.loads(path.read_text(encoding="utf-8"))
        baselines = {entry["feed_id"]: entry for entry in earlier["feeds"]}

    problems = []
    for feed_id in feed_ids:
        plan = PLANS[feed_id](client, contracts[feed_id], clock().date())
        try:
            samples = take_samples(feed_id, plan.hours, plan.measure, plan.at_once)
        except MonitorError as error:
            problems.append(str(error))
            continue
        baselines[feed_id] = {
            "feed_id": feed_id,
            "baseline_count": median(sample["record_count"] for sample in samples),
            "note": plan.note + left_out_note(len(plan.hours) - len(samples), len(plan.hours)),
            "sampled_at": format_time(clock()),
            "samples": samples,
            # Past hours stay judged by the amount that was usual at the time.
            "earlier": earlier_baselines(baselines.get(feed_id), clock()),
        }
        in_contract_order = [baselines[known] for known in contracts if known in baselines]
        write_json(path, {"version": 1, "feeds": in_contract_order})
    if without := [feed_id for feed_id in contracts if feed_id not in baselines]:
        problems.append(f"There is still no baseline for {', '.join(without)}.")
    if problems:
        raise MonitorError(" ".join(problems))


def earlier_baselines(replaced: dict | None, now: datetime) -> list[dict]:
    """The baselines that held before the new one, oldest first, each with when it ended."""
    if replaced is None:
        return []
    ended = {
        "until": format_time(floor_hour(now)),
        "baseline_count": replaced["baseline_count"],
        "note": replaced["note"],
    }
    return [*replaced.get("earlier", []), ended]


def measure_gharchive_history(
    client: httpx.Client,
    contract: dict,
    path: Path = HISTORY_PATH,
    clock: Callable[[], datetime] = utc_now,
) -> None:
    """Sample one archive hour a week over the past year, to show how the archive shrank."""

    def measure(hour: datetime) -> dict:
        records, pushes = archive_counts(client, contract, hour)
        return {"record_count": records, "push_count": pushes}

    hours = [HISTORY_START + timedelta(weeks=week) for week in range(HISTORY_WEEKS)]
    samples = take_samples("gharchive history", hours, measure)
    write_json(path, {"version": 1, "sampled_at": format_time(clock()), "samples": samples})


def archive_counts(client: httpx.Client, contract: dict, hour: datetime) -> tuple[int, int]:
    """The number of events, and of push events, in one archive file."""
    observation = gharchive.observe(client, contract, hour, "backfill")
    if observation is None:
        raise FeedError("missing", "This hour is not published yet")
    kinds = {kind["category"]: kind["record_count"] for kind in observation["category_counts"]}
    return observation["record_count"], kinds.get("PushEvent", 0)


def take_samples(
    label: str,
    hours: list[datetime],
    measure: Callable[[datetime], dict],
    at_once: int = SAMPLES_AT_ONCE,
) -> list[dict]:
    """Measure every hour and return the results, oldest first.

    Each measurement already retries. One that still fails is left out. Stops with an error as soon
    as too few can remain, because a baseline from a handful of samples would mislead.
    """
    samples = []
    left_out = 0
    stop = Event()

    def measure_one(hour: datetime) -> dict | None:
        if stop.is_set():
            return None  # skips whatever is still waiting in the queue
        try:
            return measure(hour)
        except FeedError as error:
            if error.http_status in (401, 403):
                stop.set()  # we are not welcome, and asking for other hours will not change that
            raise

    with ThreadPoolExecutor(at_once) as pool:
        jobs = {pool.submit(measure_one, hour): format_time(hour) for hour in hours}
        for number, job in enumerate(as_completed(jobs), start=1):
            progress = f"{label} {number}/{len(hours)}  {jobs[job]} "
            try:
                counts = job.result()
            except FeedError as error:
                print(progress, f"left out: {error}")
                left_out += 1
                if stop.is_set() or len(hours) - left_out < ENOUGH_SAMPLES * len(hours):
                    stop.set()
                    raise MonitorError(
                        f"Too few samples for {label}: {left_out} of the first {number} failed. "
                        f"The last problem was: {error}. Nothing was written for it."
                    ) from error
                continue
            if counts is not None:
                print(progress, ", ".join(f"{name} {count:,}" for name, count in counts.items()))
                samples.append({"hour": jobs[job], **counts})
    return sorted(samples, key=lambda sample: sample["hour"])


def left_out_note(left_out: int, planned: int) -> str:
    """A sentence about samples that could not be read. Empty if there were none."""
    if left_out == 0:
        return ""
    were = "was" if left_out == 1 else "were"
    return f" {left_out} of {planned} planned samples could not be read and {were} left out."


def days_before(today: date, count: int) -> list[date]:
    """The last `count` complete days, oldest first."""
    return [today - timedelta(days=age) for age in range(count, 0, -1)]


def at(day: date, hour: int) -> datetime:
    """A date and an hour as one time in UTC."""
    return datetime.combine(day, time(hour), UTC)


def plain_date(day: date) -> str:
    """A date the way the notes write it, such as 31 December 2026."""
    return f"{day.day} {day:%B %Y}"


def write_json(path: Path, content: dict) -> None:
    """Replace a reference file as a whole."""
    data = json.dumps(content, indent=2).encode("utf-8") + b"\n"
    LocalStorage(path.parent).write(path.name, data)  # atomic, so a crash cannot spoil the old one
    print(f"Wrote {path.name}")
