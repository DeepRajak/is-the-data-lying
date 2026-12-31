"""Bring every observation, the contract and the baselines to where dbt reads them.

The store holds one small file per feed and hour. That is easy to write and to repair, but after a
year it is 26,000 files, and reading them all every hour would be slow and cost money. So once a day
is a few days old, its observations are also written into one file per month. A run then reads those
few files and the small files of the last days. The small files stay where they are, so the monthly
ones can always be made again with "data-monitor pull --rebuild".
"""

import gzip
import json
import shutil
from collections import defaultdict
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple

from jsonschema import ValidationError

from data_monitor.config import BASELINES_PATH, CONTRACTS_PATH, MonitorError, load_contracts
from data_monitor.observation import parse_time, validate_observation
from data_monitor.storage import MONTHS, Storage, StorageError, month_key, observation_key

# The collector goes back two days to fill in what it missed. After three, a day is final.
SETTLED_AFTER = timedelta(days=3)

type Observations = dict[str, dict]  # by observation_id


class Pulled(NamedTuple):
    """How many observations were copied, and what went wrong without stopping the copy."""

    count: int
    problems: list[str]


def pull(
    storage: Storage,
    build_dir: Path,
    now: datetime,
    rebuild: bool = False,
    contracts_path: Path = CONTRACTS_PATH,
    baselines_path: Path = BASELINES_PATH,
) -> Pulled:
    """Build the input folder from scratch. `rebuild` makes the monthly files again."""
    contracts = load_contracts(contracts_path)
    unjudged = feeds_without_baseline(contracts, baselines_path)

    # Start empty: an observation that has left the store must not linger here.
    raw_dir = build_dir / "raw"
    if raw_dir.exists():
        shutil.rmtree(raw_dir)

    settled = {} if rebuild else read_months(storage)
    feed_ids = [feed["id"] for feed in contracts["feeds"]]
    recent, problems = read_small_files(storage, small_files(storage, feed_ids, settled, now), now)
    if not settled and not recent:
        raise MonitorError(f"No observations in {storage}. Run 'data-monitor collect' first.")

    # A small file is never older than the monthly copy of it, so it wins.
    everything = settled | recent
    write_input(raw_dir, everything)
    (build_dir / "contracts.json").write_text(json.dumps(contracts, indent=2), encoding="utf-8")
    shutil.copyfile(baselines_path, build_dir / "baselines.json")
    print(f"Copied {len(everything)} observations from {storage}")
    for feed_id in unjudged:
        print(f"Warning: {feed_id} has no baseline, so its amount of data cannot be judged")

    try:
        write_months(storage, everything, recent, now)
    except StorageError as error:
        # The page does not need this, so publish it first and complain afterwards.
        problems.append(str(error))
    return Pulled(len(everything), problems)


def feeds_without_baseline(contracts: dict, baselines_path: Path) -> list[str]:
    """The feeds in the contract whose usual amount has not been measured yet."""
    if not baselines_path.exists():
        raise MonitorError("There are no baselines yet. Run 'data-monitor reference baselines'.")
    baselines = json.loads(baselines_path.read_text(encoding="utf-8"))
    known = {entry["feed_id"] for entry in baselines["feeds"]}
    return [feed["id"] for feed in contracts["feeds"] if feed["id"] not in known]


def read_months(storage: Storage) -> Observations:
    """Everything in the monthly files. A damaged one stops the run: --rebuild repairs it."""
    observations = {}
    for key in storage.list_keys(MONTHS):
        try:
            lines = gzip.decompress(storage.read(key) or b"").splitlines()
            found = [json.loads(line) for line in lines]
        except (OSError, EOFError, ValueError) as error:
            raise MonitorError(
                f"{key} cannot be read. Run 'data-monitor pull --rebuild' to make it again."
            ) from error
        observations |= {observation["observation_id"]: observation for observation in found}
    return observations


def small_files(
    storage: Storage, feed_ids: Iterable[str], settled: Observations, now: datetime
) -> list[str]:
    """The files of the days that no monthly file covers yet. All of them if there is none."""
    if not settled:
        return [key for feed_id in feed_ids for key in storage.list_keys(f"raw/feed={feed_id}")]
    day = max(hour_of(observation) for observation in settled.values()).date() + timedelta(days=1)
    keys = []
    while day <= now.date():
        for feed_id in feed_ids:
            keys += storage.list_keys(f"raw/feed={feed_id}/date={day:%Y-%m-%d}")
        day += timedelta(days=1)
    return keys


def read_small_files(
    storage: Storage, keys: list[str], now: datetime
) -> tuple[Observations, list[str]]:
    """Read and check the files. One that makes no sense is left out and reported.

    Without this, a single damaged file would stop dbt, and with it every later hour as well.
    """
    observations, problems = {}, []
    with ThreadPoolExecutor(8) as pool:  # the files are tiny, so nearly all the time is waiting
        for key, data in zip(keys, pool.map(storage.read, keys), strict=True):
            try:
                observation = json.loads(data or b"")
                validate_observation(observation)
                if key != observation_key(observation["feed_id"], hour_of(observation)):
                    raise ValueError("it describes another feed or hour")
                if hour_of(observation) > now + timedelta(hours=1):
                    raise ValueError("it is about the future")
            except (ValueError, ValidationError) as error:
                reason = error.message if isinstance(error, ValidationError) else error
                problems.append(f"{key} was left out, because it cannot be used: {reason}")
                print(f"Warning: {problems[-1]}")
                continue
            observations[observation["observation_id"]] = observation
    return observations, problems


def write_input(raw_dir: Path, observations: Observations) -> None:
    """One file per month for dbt, with one observation per line."""
    raw_dir.mkdir(parents=True)
    for month, found in by_month(observations.values()).items():
        (raw_dir / f"{month}.json").write_bytes(as_lines(found))


def write_months(
    storage: Storage, everything: Observations, recent: Observations, now: datetime
) -> None:
    """Add the days that are now final to the monthly files."""
    final_before = (now - SETTLED_AFTER).replace(hour=0, minute=0, second=0, microsecond=0)
    changed = {
        month_of(observation)
        for observation in recent.values()
        if hour_of(observation) < final_before
    }
    final = [item for item in everything.values() if hour_of(item) < final_before]
    for month, found in by_month(final).items():
        if month in changed:
            # Without a time inside, the same observations always give the same bytes.
            storage.write(month_key(month), gzip.compress(as_lines(found), mtime=0))
            print(f"Added finished days to the file of {month}, now {len(found)} observations")


def by_month(observations: Iterable[dict]) -> dict[str, list[dict]]:
    """Group observations by month, in the order of their ids."""
    months = defaultdict(list)
    for observation in sorted(observations, key=lambda item: item["observation_id"]):
        months[month_of(observation)].append(observation)
    return months


def as_lines(observations: list[dict]) -> bytes:
    """One JSON object per line."""
    return b"".join(json.dumps(item).encode("utf-8") + b"\n" for item in observations)


def hour_of(observation: dict) -> datetime:
    """The hour that an observation is about."""
    return parse_time(observation["hour"])


def month_of(observation: dict) -> str:
    """The month that an observation is about, such as 2026-12."""
    return observation["hour"][:7]
