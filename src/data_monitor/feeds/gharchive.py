"""GH Archive: one compressed file of public GitHub events for every hour."""

import gzip
import io
import zlib
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from time import monotonic

import httpx

from data_monitor.http import FeedError, check_status, parse_http_date, read_body, with_retries
from data_monitor.observation import (
    Tally,
    delay_between,
    floor_hour,
    format_time,
    new_observation,
    parse_json,
    utc_now,
)

CATCHES_UP = True
NEEDS_CONTACT = False
AT_ONCE = 3
WINDOW = timedelta(hours=1)
ATTEMPT_SECONDS = 300  # a year-old file is about 40 MB


def newest_hour(now: datetime) -> datetime:
    """The last hour that has ended."""
    return floor_hour(now) - WINDOW  # the current hour has not finished yet


def window_for(hour: datetime, mode: str, now: datetime) -> tuple[datetime, datetime]:
    """The whole hour, in both modes."""
    return hour, hour + WINDOW


def archive_url(hour: datetime) -> str:
    """The address of one hour's file."""
    # The hour is not zero-padded: 2026-12-31-6, not 2026-12-31-06.
    return f"https://data.gharchive.org/{hour:%Y-%m-%d}-{hour.hour}.json.gz"


def observe(
    client: httpx.Client,
    contract: dict,
    hour: datetime,
    mode: str,
    clock: Callable[[], datetime] = utc_now,
) -> dict | None:
    """Measure one hourly file. None means that it is not published yet and not late either."""
    window = window_for(hour, mode, clock())
    try:
        (tally, response), attempts = with_retries(lambda: read_archive(client, contract, hour))
    except FeedError as error:
        # The contract says when a late file is a failure. Until then it is just not here yet.
        still_expected = timedelta(seconds=contract["checks"]["freshness_seconds"]["fail"])
        if error.fetch_status == "missing" and clock() <= window[1] + still_expected:
            return None
        raise

    # The server says when the file appeared, so the delay is known even for old hours.
    published = parse_http_date(response.headers.get("Last-Modified"))
    return new_observation(
        "gharchive",
        hour,
        window,
        mode,
        clock(),
        http_status=response.status_code,
        attempts=attempts,
        bytes_read=response.num_bytes_downloaded,
        source_published_at=format_time(published) if published else None,
        delay_seconds=delay_between(window[1], published) if published else None,
        **tally.measurements(),
    )


def read_archive(
    client: httpx.Client, contract: dict, hour: datetime
) -> tuple[Tally, httpx.Response]:
    """Download one file and count its records while it is still arriving."""
    give_up_at = monotonic() + ATTEMPT_SECONDS
    tally = Tally(contract, id_field="id")
    # "identity" asks for the file as stored, with no extra compression on top.
    headers = {"Accept-Encoding": "identity"}
    with client.stream("GET", archive_url(hour), headers=headers) as response:
        check_status(response)
        compressed = io.BufferedReader(_ChunkReader(read_body(response, give_up_at)))
        try:
            # gzip also reads files made of several joined parts, and checks each part's checksum.
            with gzip.open(compressed) as lines:
                for line in lines:
                    if line.strip():
                        tally.add(parse_json(line))
        except (EOFError, gzip.BadGzipFile, zlib.error) as error:
            raise FeedError(
                "invalid", "The file is damaged or cut short", response=response, retry=True
            ) from error
        if response.num_bytes_downloaded == 0:
            # gzip reads an empty file as "no lines" without complaint, but it is not an archive.
            raise FeedError("invalid", "The file is empty", response=response, retry=True)
    return tally, response


class _ChunkReader(io.RawIOBase):
    """Lets gzip read a download as if it were a file, holding only one chunk at a time."""

    def __init__(self, chunks: Iterator[bytes]) -> None:
        self._chunks = chunks
        self._rest = b""

    def readable(self) -> bool:
        return True

    def readinto(self, target) -> int:
        while not self._rest:
            chunk = next(self._chunks, None)
            if chunk is None:
                return 0  # end of file
            self._rest = chunk
        size = min(len(target), len(self._rest))
        target[:size] = self._rest[:size]
        self._rest = self._rest[size:]
        return size
