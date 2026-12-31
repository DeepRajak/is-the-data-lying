"""Builds a small build folder for tests: raw observations, contracts.json and baselines.json.

Every observation is checked against schemas/observation.schema.json before it is written, so dbt is
only ever tested with files that a collector could really have produced.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]

# What a normal hour looks like. The baselines below are round numbers, so that expected
# percentages can be worked out by hand.
HEALTHY: dict[str, dict[str, Any]] = {
    "gharchive": {
        "window_minutes": 60,
        "record_count": 141_000,
        "delay_seconds": 312,
        "categories": {
            "PushEvent": 90_000,
            "PullRequestEvent": 21_000,
            "CreateEvent": 18_000,
            "WatchEvent": 12_000,
        },
    },
    "wikimedia": {
        "window_minutes": 1,
        "record_count": 1_900,
        "delay_seconds": 2,
        "categories": {"edit": 1_000, "categorize": 700, "log": 200},
    },
    "usgs": {
        "window_minutes": 24 * 60,
        "record_count": 240,
        "delay_seconds": 45,
        "categories": {"earthquake": 236, "quarry blast": 4},
    },
}
BASELINES = {"gharchive": 146_000, "wikimedia": 2_000, "usgs": 250}


def timestamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def categories(counts: dict[str, int]) -> list[dict[str, Any]]:
    return [{"category": name, "record_count": count} for name, count in counts.items()]


def observation(feed_id: str, hour: datetime, **changes: Any) -> dict[str, Any]:
    """One healthy observation. Pass schema fields as keywords to break it in a chosen way."""
    normal = HEALTHY[feed_id]
    window_end = hour + timedelta(minutes=normal["window_minutes"])
    observed_at = max(window_end, hour + timedelta(hours=1)) + timedelta(minutes=10)
    if feed_id == "usgs":  # looks back over the past day instead of at one hour
        window_end = observed_at = hour + timedelta(minutes=10)
    return {
        "schema_version": 1,
        "observation_id": f"{feed_id}|{timestamp(hour)}",
        "feed_id": feed_id,
        "hour": timestamp(hour),
        "window_start": timestamp(window_end - timedelta(minutes=normal["window_minutes"])),
        "window_end": timestamp(window_end),
        "observed_at": timestamp(observed_at),
        "mode": "live",
        "fetch_status": "ok",
        "http_status": 200,
        "error": None,
        "attempts": 1,
        "bytes_read": 1_000_000,
        "record_count": normal["record_count"],
        "invalid_record_count": 0,
        "duplicate_count": 0,
        "records_missing_required": 0,
        "missing_fields": [],
        "unexpected_fields": [],
        "category_counts": categories(normal["categories"]),
        "source_published_at": timestamp(window_end),
        "delay_seconds": normal["delay_seconds"],
        **changes,
    }


def failed_observation(feed_id: str, hour: datetime, **changes: Any) -> dict[str, Any]:
    """What a collector writes when it could not read the feed: a status and no measurements."""
    failure = {
        "fetch_status": "unreachable",
        "http_status": None,
        "error": "The server took too long to answer",
        "attempts": 3,
        "bytes_read": 0,
        "record_count": None,
        "invalid_record_count": None,
        "duplicate_count": None,
        "records_missing_required": None,
        "category_counts": [],
        "source_published_at": None,
        "delay_seconds": None,
    }
    return observation(feed_id, hour, **{**failure, **changes})


def write_observation(
    build_dir: Path, content: dict[str, Any], stored_as: datetime | None = None
) -> Path:
    """Store an observation where a collector would. `stored_as` puts it in another hour's file."""
    schema = json.loads((ROOT / "schemas/observation.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(content)
    hour = stored_as or datetime.strptime(content["hour"], "%Y-%m-%dT%H:%M:%SZ")
    folder = build_dir / "raw" / f"feed={content['feed_id']}" / f"date={hour:%Y-%m-%d}"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"hour={hour:%H}.json"
    path.write_text(json.dumps(content), encoding="utf-8")
    return path


def write_build_folder(
    build_dir: Path, observations: Iterable[dict[str, Any]], baselines: dict[str, float] = BASELINES
) -> None:
    """Everything `data-monitor pull` would leave behind, using the project's real contract."""
    build_dir.mkdir(parents=True, exist_ok=True)
    for content in observations:
        write_observation(build_dir, content)

    contract = yaml.safe_load((ROOT / "contracts/feeds.yml").read_text(encoding="utf-8"))
    (build_dir / "contracts.json").write_text(json.dumps(contract), encoding="utf-8")

    feeds = [
        {
            "feed_id": feed_id,
            "baseline_count": count,
            "note": f"Test baseline for {feed_id}",
            "sampled_at": "2026-12-31T00:00:00Z",
            "samples": [{"hour": "2025-12-31T00:00:00Z", "record_count": count}],
        }
        for feed_id, count in baselines.items()
    ]
    (build_dir / "baselines.json").write_text(
        json.dumps({"version": 1, "feeds": feeds}), encoding="utf-8"
    )
