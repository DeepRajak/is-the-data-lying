"""USGS earthquakes: everything recorded worldwide over 24 hours."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from time import monotonic

import httpx

from data_monitor.http import FeedError, check_status, read_body, with_retries
from data_monitor.observation import (
    Tally,
    delay_between,
    floor_hour,
    format_time,
    get_field,
    new_observation,
    parse_json,
    utc_now,
)

LIVE_URL = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/all_day.geojson"
CATALOG_URL = "https://earthquake.usgs.gov/fdsnws/event/1"

NEEDS_CONTACT = False
AT_ONCE = 3
WINDOW = timedelta(hours=24)
ATTEMPT_SECONDS = 60


def newest_hour(now: datetime) -> datetime:
    """The current hour, because the live file always shows the present."""
    return floor_hour(now)


def window_for(hour: datetime, mode: str, now: datetime) -> tuple[datetime, datetime]:
    """A live check looks back from now, a backfill from the end of its hour."""
    end = now if mode == "live" else hour + timedelta(hours=1)
    return end - WINDOW, end


def observe(
    client: httpx.Client,
    contract: dict,
    hour: datetime,
    mode: str,
    clock: Callable[[], datetime] = utc_now,
) -> dict:
    """Measure 24 hours of earthquakes: from the live file, or the catalogue for a past hour."""
    window = window_for(hour, mode, clock())
    if mode == "live":
        url, params = LIVE_URL, None
    else:
        url, params = f"{CATALOG_URL}/query", _between(*window)
    (features, generated, response), attempts = with_retries(
        lambda: read_features(client, url, params)
    )
    observed_at = clock()

    timing = {}
    if mode == "live":
        # The file is made again every minute, even if nothing new gets into it. Only the time of
        # the newest earthquake shows that the catalogue behind it still moves.
        times = [_from_milliseconds(get_field(feature, "properties.time")) for feature in features]
        newest = max((when for when in times if when), default=None)
        window = (generated - WINDOW, generated)
        timing = {
            "source_published_at": format_time(generated),
            "delay_seconds": delay_between(generated, observed_at),
            "newest_record_at": format_time(newest) if newest else None,
        }

    tally = Tally(contract, id_field="id")
    for feature in features:
        tally.add(feature)
    return new_observation(
        "usgs",
        hour,
        window,
        mode,
        observed_at,
        http_status=response.status_code,
        attempts=attempts,
        bytes_read=response.num_bytes_downloaded,
        **timing,
        **tally.measurements(),
    )


def count_events(client: httpx.Client, start: datetime, end: datetime) -> int:
    """Ask the catalogue for a count only. Used for the baseline, where no detail is needed."""

    def attempt() -> int:
        params = _between(start, end)
        document, response = _get_json(client, f"{CATALOG_URL}/count", params)
        count = get_field(document, "count")
        if not isinstance(count, int):
            raise FeedError("invalid", "The answer has no count", response=response, retry=True)
        return count

    return with_retries(attempt)[0]


def read_features(
    client: httpx.Client, url: str, params: dict | None
) -> tuple[list, datetime, httpx.Response]:
    """Fetch one GeoJSON document. Returns its earthquakes and the time it was made."""
    document, response = _get_json(client, url, params)
    features = get_field(document, "features")
    generated = _from_milliseconds(get_field(document, "metadata.generated"))
    if not isinstance(features, list) or generated is None:
        raise FeedError(
            "invalid", "The answer is not the expected GeoJSON", response=response, retry=True
        )
    return features, generated, response


def _get_json(client: httpx.Client, url: str, params: dict | None) -> tuple[object, httpx.Response]:
    give_up_at = monotonic() + ATTEMPT_SECONDS
    with client.stream("GET", url, params=params) as response:
        check_status(response)
        return parse_json(b"".join(read_body(response, give_up_at))), response


def _between(start: datetime, end: datetime) -> dict:
    return {"format": "geojson", "starttime": format_time(start), "endtime": format_time(end)}


def _from_milliseconds(value: object) -> datetime | None:
    try:
        return datetime.fromtimestamp(value / 1000, UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        return None
