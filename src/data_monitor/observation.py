"""What one check of one feed writes down: counts, names and timings, never the content itself."""

import json
from collections import Counter
from datetime import UTC, datetime
from functools import cache

from jsonschema import Draft202012Validator

from data_monitor.config import OBSERVATION_SCHEMA_PATH

# Field and category names come from the feed. A broken feed could invent an endless supply of
# them, so keep a limited number of limited length.
MAX_NAMES = 50
MAX_NAME_LENGTH = 100


def utc_now() -> datetime:
    """The current time in UTC. The default clock everywhere; tests pass their own."""
    return datetime.now(UTC)


def floor_hour(when: datetime) -> datetime:
    """The start of the hour that a time falls in."""
    return when.replace(minute=0, second=0, microsecond=0)


def format_time(when: datetime) -> str:
    """The one time format used in every file: 2026-12-31T06:00:00Z."""
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(text: object) -> datetime | None:
    """Read an ISO time. None if it is not one, or if it does not say its time zone."""
    try:
        when = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return when if when.tzinfo else None


def delay_between(earlier: datetime, later: datetime) -> float:
    """Seconds from one time to the other, but never below zero.

    Clocks differ a little, so something fresh can seem to come from the future.
    """
    return max(0.0, round((later - earlier).total_seconds(), 1))


def parse_json(raw: bytes) -> object | None:
    """Read one JSON document, or None if it is unreadable."""
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):  # RecursionError: absurdly deep nesting
        return None


def get_field(record: object, path: str) -> object | None:
    """Follow a dotted path such as "properties.time". None means the field is absent or null."""
    for name in path.split("."):
        if not isinstance(record, dict):
            return None
        record = record.get(name)
    return record


def clean_name(name: str) -> str:
    """Make a name from a feed safe to store: printable and not too long."""
    if len(name) <= MAX_NAME_LENGTH and name.isprintable():
        return name
    return "".join(c if c.isprintable() else "?" for c in name[:MAX_NAME_LENGTH])


class Tally:
    """Adds up what the checks need, one record at a time, so no feed is ever held in memory."""

    def __init__(self, contract: dict, id_field: str) -> None:
        self.required_fields = contract["required_fields"]
        # No list in the contract means that new fields are not checked.
        self.known_fields = set(contract["known_fields"] or [])
        self.category_field = contract["category_field"]
        self.id_field = id_field

        self.records = 0
        self.unreadable = 0
        self.duplicates = 0
        self.incomplete = 0  # records lacking at least one required field
        self.missing: Counter[str] = Counter()
        self.unexpected: set[str] = set()
        self.categories: Counter[str] = Counter()
        self._seen_ids: set[str | int] = set()

    def add(self, record: object) -> None:
        """Count one record. Anything that is not a JSON object counts as unreadable."""
        if not isinstance(record, dict):
            self.unreadable += 1
            return
        self.records += 1

        record_id = get_field(record, self.id_field)
        if isinstance(record_id, str | int):
            self.duplicates += record_id in self._seen_ids
            self._seen_ids.add(record_id)

        # Only null and absent count as missing. "", 0 and false are real values.
        missing = [name for name in self.required_fields if get_field(record, name) is None]
        self.missing.update(missing)
        self.incomplete += bool(missing)

        if self.known_fields and len(self.unexpected) < MAX_NAMES:
            self.unexpected.update(clean_name(name) for name in record.keys() - self.known_fields)

        category = get_field(record, self.category_field)
        if isinstance(category, str):
            self.categories[clean_name(category)] += 1

    def measurements(self) -> dict:
        """The counts, named as in the observation schema."""
        return {
            "record_count": self.records,
            "invalid_record_count": self.unreadable,
            "duplicate_count": self.duplicates,
            "records_missing_required": self.incomplete,
            "missing_fields": [
                {"field": name, "missing_count": self.missing[name]}
                for name in self.required_fields
                if self.missing[name]
            ],
            "unexpected_fields": sorted(self.unexpected)[:MAX_NAMES],
            "category_counts": [
                {"category": name, "record_count": count}
                for name, count in self.categories.most_common(MAX_NAMES)
            ],
        }


def new_observation(
    feed_id: str,
    hour: datetime,
    window: tuple[datetime, datetime],
    mode: str,
    observed_at: datetime,
    **measured: object,
) -> dict:
    """Fill in every field the schema asks for. Whatever was not measured stays empty."""
    observation = {
        "schema_version": 1,
        "observation_id": f"{feed_id}|{format_time(hour)}",
        "feed_id": feed_id,
        "hour": format_time(hour),
        "window_start": format_time(window[0]),
        "window_end": format_time(window[1]),
        "observed_at": format_time(observed_at),
        "mode": mode,
        "fetch_status": "ok",
        "http_status": None,
        "error": None,
        "attempts": 1,
        "bytes_read": 0,
        "record_count": None,
        "invalid_record_count": None,
        "duplicate_count": None,
        "records_missing_required": None,
        "missing_fields": [],
        "unexpected_fields": [],
        "category_counts": [],
        "source_published_at": None,
        "delay_seconds": None,
        "newest_record_at": None,
    }
    return observation | measured


@cache
def _validator() -> Draft202012Validator:
    return Draft202012Validator(json.loads(OBSERVATION_SCHEMA_PATH.read_text(encoding="utf-8")))


def validate_observation(observation: dict) -> None:
    """Raise if the observation does not match the schema that dbt relies on."""
    _validator().validate(observation)
