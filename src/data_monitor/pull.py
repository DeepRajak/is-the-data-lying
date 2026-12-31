"""Copy recent observations, the contract and the baselines to where dbt reads them."""

import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from data_monitor.config import BASELINES_PATH, CONTRACTS_PATH, MonitorError, load_contracts
from data_monitor.observation import floor_hour
from data_monitor.storage import Storage, observation_key

DEFAULT_DAYS = 14


def pull(
    storage: Storage,
    build_dir: Path,
    now: datetime,
    days: int = DEFAULT_DAYS,
    contracts_path: Path = CONTRACTS_PATH,
    baselines_path: Path = BASELINES_PATH,
) -> int:
    """Rebuild the input folder from scratch. Returns how many observations were copied."""
    contracts = load_contracts(contracts_path)
    unjudged = feeds_without_baseline(contracts, baselines_path)

    # Start empty: an observation that has left the store or the period must not linger here.
    raw_dir = build_dir / "raw"
    if raw_dir.exists():
        shutil.rmtree(raw_dir)

    keys = []
    for feed in contracts["feeds"]:
        keys += recent_keys(storage, feed["id"], now, days)
    if not keys:
        raise MonitorError(
            f"No observations from the last {days} days in {storage}. "
            "Run 'data-monitor collect' first."
        )

    # The files are tiny, so most of the time is spent waiting. Fetch several at once.
    with ThreadPoolExecutor(8) as pool:
        for key, data in zip(keys, pool.map(storage.read, keys), strict=True):
            if data is None:
                raise MonitorError(f"{key} disappeared from {storage} while it was being copied.")
            path = build_dir / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    (build_dir / "contracts.json").write_text(json.dumps(contracts, indent=2), encoding="utf-8")
    shutil.copyfile(baselines_path, build_dir / "baselines.json")
    print(f"Copied {len(keys)} observations from {storage}")
    for feed_id in unjudged:
        print(f"Warning: {feed_id} has no baseline, so its amount of data cannot be judged")
    return len(keys)


def feeds_without_baseline(contracts: dict, baselines_path: Path) -> list[str]:
    """The feeds in the contract whose usual amount has not been measured yet."""
    if not baselines_path.exists():
        raise MonitorError("There are no baselines yet. Run 'data-monitor reference baselines'.")
    baselines = json.loads(baselines_path.read_text(encoding="utf-8"))
    known = {entry["feed_id"] for entry in baselines["feeds"]}
    return [feed["id"] for feed in contracts["feeds"] if feed["id"] not in known]


def recent_keys(storage: Storage, feed_id: str, now: datetime, days: int) -> list[str]:
    """The feed's observations from the last `days` x 24 hours."""
    before_first = floor_hour(now) - timedelta(days=days)
    keys = []
    for day in range(days + 1):  # looking folder by folder keeps this fast as the store grows
        date = before_first + timedelta(days=day)
        keys += storage.list_keys(f"raw/feed={feed_id}/date={date:%Y-%m-%d}")
    # Dates and hours are zero-padded, so comparing keys as text compares them in time.
    return [key for key in keys if key > observation_key(feed_id, before_first)]
