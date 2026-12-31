"""Where observations are kept: a folder on a laptop, an S3 bucket in production."""

import json
import os
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import Protocol
from uuid import uuid4

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from data_monitor.config import MonitorError
from data_monitor.observation import parse_time

MONTHS = "raw/months"
SUFFIXES = (".json", ".json.gz")

# AWS charges for every request. An hourly run needs about 450 reads, 15 lists and 10 writes, and
# up to 150 writes after a long outage. Far more than that is a bug. It must stop, not cost money.
MAX_REQUESTS = {"read": 1_500, "list": 60, "write": 200}


class StorageError(MonitorError):
    """The store could not be reached or refused the request."""


class Storage(Protocol):
    """The three things the monitor needs from a store. Keys use forward slashes."""

    def read(self, key: str) -> bytes | None:
        """The object's content, or None if there is no such object. Raises on any other problem."""

    def write(self, key: str, data: bytes) -> None:
        """Create or replace the file."""

    def list_keys(self, folder: str) -> list[str]:
        """Every .json and .json.gz key under a folder, in order."""


class LocalStorage:
    """Keeps the files in a folder on this machine. Used for development and tests."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def __str__(self) -> str:
        return f"local:{self.root}"

    def read(self, key: str) -> bytes | None:
        """Return the file, or None if it does not exist."""
        try:
            return (self.root / key).read_bytes()
        except FileNotFoundError:
            return None

    def write(self, key: str, data: bytes) -> None:
        """Create or replace the file. It is never left half written."""
        path = self.root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        # Write beside the target, then swap it in, so a crash never leaves half a file behind.
        temporary = path.with_name(f"{path.name}.{uuid4().hex}.tmp")
        try:
            temporary.write_bytes(data)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def list_keys(self, folder: str) -> list[str]:
        """Every .json and .json.gz file below the folder, sorted by key."""
        found = [path.relative_to(self.root) for path in (self.root / folder).rglob("*.json*")]
        return sorted(path.as_posix() for path in found if path.name.endswith(SUFFIXES))


class S3Storage:
    """Keeps the files in an Amazon S3 bucket. Used in production.

    With a prefix, everything lives below that folder, and keys are given and returned without it.
    Unless `capped` is False, it refuses to send more than MAX_REQUESTS.
    """

    def __init__(self, bucket: str, prefix: str = "", client=None, capped: bool = True) -> None:
        self.bucket = bucket
        self.capped = capped
        self.sent: Counter[str] = Counter()
        self.counting = Lock()  # the collector and pull use several threads
        self.prefix = f"{prefix.strip('/')}/" if prefix.strip("/") else ""
        self.client = client or boto3.client(
            "s3",
            config=Config(
                connect_timeout=10,
                read_timeout=30,
                retries={"mode": "standard", "max_attempts": 5},
            ),
        )

    def __str__(self) -> str:
        return f"s3://{self.bucket}/{self.prefix}"

    def read(self, key: str) -> bytes | None:
        """Return the object, or None if it does not exist. Any other problem raises."""
        self._count("read")
        with self._explain_errors(f"read {key}"):
            try:
                response = self.client.get_object(Bucket=self.bucket, Key=self.prefix + key)
            except self.client.exceptions.NoSuchKey:
                # Only this error means "nothing there". A refused request or a missing bucket
                # must raise, or a permissions mistake would look like an empty store.
                return None
            return response["Body"].read()

    def write(self, key: str, data: bytes) -> None:
        """Create or replace the object."""
        self._count("write")
        with self._explain_errors(f"write {key}"):
            self.client.put_object(
                Bucket=self.bucket,
                Key=self.prefix + key,
                Body=data,
                ContentType="application/gzip" if key.endswith(".gz") else "application/json",
            )

    def list_keys(self, folder: str) -> list[str]:
        """Every .json and .json.gz object below the folder, sorted by key."""
        prefix = f"{self.prefix}{folder.rstrip('/')}/"
        with self._explain_errors(f"list {folder}"):
            # S3 returns at most 1,000 keys at a time, so follow every page.
            pages = self.client.get_paginator("list_objects_v2").paginate(
                Bucket=self.bucket, Prefix=prefix
            )
            keys = []
            for page in pages:
                self._count("list")
                keys += [item["Key"] for item in page.get("Contents", [])]
        return sorted(key.removeprefix(self.prefix) for key in keys if key.endswith(SUFFIXES))

    def _count(self, kind: str) -> None:
        with self.counting:
            self.sent[kind] += 1
            too_many = self.capped and self.sent[kind] > MAX_REQUESTS[kind]
        if too_many:
            raise StorageError(
                f"Stopped after {MAX_REQUESTS[kind]:,} {kind} requests to {self}, to keep the AWS "
                "bill small. No normal run needs that many, so look for a bug."
            )

    @contextmanager
    def _explain_errors(self, action: str) -> Iterator[None]:
        try:
            yield
        except (ClientError, BotoCoreError) as error:
            raise StorageError(f"Could not {action} in {self}: {error}") from error


def open_storage(address: str, capped: bool = True) -> Storage:
    """Turn "local:<dir>" or "s3://<bucket>[/prefix]" into a store.

    `capped` limits the number of requests to S3. Only big jobs started by hand should lift it.
    """
    if address.startswith("local:") and address != "local:":
        return LocalStorage(Path(address.removeprefix("local:")))
    if address.startswith("s3://"):
        bucket, _, prefix = address.removeprefix("s3://").partition("/")
        if bucket:
            return S3Storage(bucket, prefix, capped=capped)
    raise MonitorError(
        f"DATA_MONITOR_STORAGE is {address!r}. Use local:<folder> or s3://<bucket>[/<prefix>]."
    )


def observation_key(feed_id: str, hour: datetime) -> str:
    """One file per feed per hour, so checking an hour again replaces it instead of adding to it."""
    return f"raw/feed={feed_id}/date={hour:%Y-%m-%d}/hour={hour:%H}.json"


def month_key(month: str) -> str:
    """The file that repeats all finished days of a month, such as 2026-12."""
    return f"{MONTHS}/{month}.json.gz"


def stored_observation(storage: Storage, key: str) -> dict:
    """What is already stored under this key. Empty if there is nothing usable."""
    try:
        stored = json.loads(storage.read(key) or b"{}")
    except ValueError:
        return {}  # a damaged file should be replaced, not protected
    return stored if isinstance(stored, dict) else {}


def save_observation(storage: Storage, observation: dict) -> bool:
    """Store one observation. Returns False if an earlier good one was kept instead."""
    key = observation_key(observation["feed_id"], parse_time(observation["hour"]))
    failed = observation["fetch_status"] != "ok"
    if failed and stored_observation(storage, key).get("fetch_status") == "ok":
        return False  # failing to look again does not undo what was already measured
    # One line per file: every JSON reader accepts it, including ones that expect a record per line.
    storage.write(key, json.dumps(observation).encode("utf-8") + b"\n")
    return True
