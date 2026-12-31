"""Does GH Archive really lose events, or did GitHub get quieter?

GH Archive copies GitHub's public event feed. So we read that feed ourselves for a while, note every
new event, and then look for the same events in the archive's own files. No baseline is involved.

An event counts as archived if the archive has its id, or one of the same kind by the same account
in the same repository and second. The second rule only helps the archive: it covers the case that
GitHub shows an event under more than one id.

GitHub's feed also shows events that are hours old. The archive has no obvious place for those, so
they are counted apart, as late.

Only totals are written down, never who did what.
"""

import gzip
import json
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median
from time import sleep

import httpx

from data_monitor.config import CAPTURE_PATH, MonitorError
from data_monitor.feeds.gharchive import archive_url
from data_monitor.http import FeedError, check_status, with_retries
from data_monitor.observation import floor_hour, format_time, parse_time, utc_now

EVENTS_URL = "https://api.github.com/events"
PAGES = 3  # GitHub shows the latest 300 events and no more
LATE = timedelta(minutes=15)
PAUSE_SECONDS = 60  # the pace that GitHub asks for

RECENT = timedelta(hours=1)

type Print = tuple[
    str, int | None, int | None, str
]  # kind, account, repository and time of an event
type Seen = dict[str, tuple[Print, datetime]]  # event id -> its fingerprint and when we saw it


def measure_capture(
    client: httpx.Client,
    token: str,
    minutes: int,
    path: Path = CAPTURE_PATH,
    clock: Callable[[], datetime] = utc_now,
    pause: Callable[[float], None] = sleep,
) -> dict:
    """Watch GitHub's feed for some minutes, wait for the archive, and write down what it kept."""
    seen: Seen = {}
    started_at = clock()
    for number in range(minutes):
        if number:
            pause(PAUSE_SECONDS)
        seen = read_events(client, token, clock) | seen
        print(f"Minute {number + 1} of {minutes}: {len(seen):,} different events so far")
    result = compare(client, seen, started_at, clock, pause)
    path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"Wrote {path.name}")
    return result


def read_events(client: httpx.Client, token: str, clock: Callable[[], datetime]) -> Seen:
    """The events that GitHub's public feed shows at this moment."""
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    seen: Seen = {}
    for page in range(1, PAGES + 1):

        def attempt(page: int = page) -> list[dict]:
            response = client.get(
                EVENTS_URL, headers=headers, params={"per_page": 100, "page": page}
            )
            check_status(response)
            return response.json()

        for event in with_retries(attempt)[0]:
            seen[str(event["id"])] = (fingerprint(event), clock())
    return seen


def fingerprint(event: dict) -> Print:
    """What makes an event the same event, whatever its id. GitHub leaves out some of these ids."""
    actor, repo = event.get("actor") or {}, event.get("repo") or {}
    return event["type"], actor.get("id"), repo.get("id"), event["created_at"]


def age(event: tuple[Print, datetime]) -> timedelta:
    """How old an event was when GitHub showed it to us."""
    (_, _, _, created_at), seen_at = event
    return seen_at - parse_time(created_at)


def compare(
    client: httpx.Client,
    seen: Seen,
    started_at: datetime,
    clock: Callable[[], datetime],
    pause: Callable[[float], None],
) -> dict:
    """Look for the noted events in the archive."""
    late = {event_id: event for event_id, event in seen.items() if age(event) > RECENT}
    new = {event_id: event[0] for event_id, event in seen.items() if event_id not in late}
    if not new:
        raise MonitorError("GitHub's feed showed no new events, so there is nothing to compare.")
    # GitHub can publish an event a little late, and the archive then files it under the next hour.
    times = [
        parse_time(event[3]) + extra for event in new.values() for extra in (timedelta(0), LATE)
    ]
    hours = sorted({floor_hour(when) for when in times})
    archived: set[str] = set()
    for hour in hours:
        archived |= archived_ids(client, hour, new, clock, pause)

    published = Counter(event[0] for event in new.values())
    kept = Counter(new[event_id][0] for event_id in archived)
    return {
        "version": 1,
        "watched_from": format_time(started_at),
        "archive_hours": [format_time(hour) for hour in hours],
        "published": len(new),
        "archived": len(archived),
        "kinds": [
            {"kind": kind, "published": count, "archived": kept[kind]}
            for kind, count in published.most_common()
        ],
        "late_kinds": late_kinds(late),
    }


def late_kinds(late: Seen) -> list[dict]:
    """The events that were already old when GitHub showed them, by kind."""
    hours: dict[str, list[float]] = {}
    for event in late.values():
        hours.setdefault(event[0][0], []).append(age(event) / timedelta(hours=1))
    return [
        {
            "kind": kind,
            "events": len(ages),
            "youngest_hours": round(min(ages), 1),
            "median_hours": round(median(ages), 1),
        }
        for kind, ages in sorted(hours.items(), key=lambda item: -len(item[1]))
    ]


def archived_ids(
    client: httpx.Client,
    hour: datetime,
    wanted: dict[str, Print],
    clock: Callable[[], datetime],
    pause: Callable[[float], None],
) -> set[str]:
    """Which of the wanted events are in one archive file. Waits until the file is published."""
    give_up_at = hour + timedelta(hours=3)

    def attempt() -> bytes:
        response = client.get(archive_url(hour), headers={"Accept-Encoding": "identity"})
        check_status(response)
        return response.content

    while True:
        try:
            content = with_retries(attempt)[0]
            break
        except FeedError as error:
            if error.fetch_status != "missing" or clock() > give_up_at:
                raise MonitorError(f"The archive file for {hour:%H}:00 is not there.") from error
            print(f"Waiting for the archive file of {hour:%H}:00 UTC")
            pause(5 * PAUSE_SECONDS)
    lines = gzip.decompress(content).splitlines()
    events = [json.loads(line) for line in lines if line.strip()]
    ids, prints = {str(event["id"]) for event in events}, {fingerprint(event) for event in events}
    return {event_id for event_id, event in wanted.items() if event_id in ids or event in prints}
