"""Who checks the checker? Break healthy data on purpose and see what the monitor notices.

    uv run python tests/fault_test.py

This rebuilds what each server would send for real healthy hours (reference/healthy_samples.json),
damages it in a known way, and lets the real collectors and the real dbt project judge it. Nothing
is skipped or told what to expect. The result goes to reference/fault_test.json, including every
fault that was missed. tests/test_fault_test.py repeats it and fails if the file is no longer true.
"""

import argparse
import gzip
import json
import random
import tempfile
from collections.abc import Callable, Iterator
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from itertools import cycle
from pathlib import Path
from unittest.mock import patch

import duckdb
import httpx

from data_monitor.collect import check
from data_monitor.config import (
    BASELINES_PATH,
    FAULT_TEST_PATH,
    REFERENCE_DIR,
    contracts_by_feed,
    load_contracts,
)
from data_monitor.feeds import wikimedia
from data_monitor.http import make_client
from data_monitor.observation import format_time, parse_time
from data_monitor.transform import run_dbt

SAMPLES_PATH = REFERENCE_DIR / "healthy_samples.json"

FIRST_HOUR = datetime(2026, 1, 1, tzinfo=UTC)
TRIES = 12  # how many healthy hours each fault is tried on
# A GH Archive hour has 150,000 events. A small part of that, against the same part of the baseline,
# gives the same shares and so the same verdicts.
SCALE = {"gharchive": 250, "wikimedia": 1, "usgs": 1}
# The kinds behind "other" in the GH Archive samples, in turn.
OTHER_KINDS = ["PullRequestEvent", "CreateEvent", "WatchEvent", "IssueCommentEvent"]
MAIN_KIND = {"gharchive": "PushEvent", "wikimedia": "edit", "usgs": "earthquake"}
TEXT_FIELD = {"gharchive": "actor", "wikimedia": "user", "usgs": "properties"}


@dataclass
class Served:
    """What the pretend server will send for one hour. A fault changes some of it."""

    feed_id: str
    records: list[dict]
    dice: random.Random
    late_by: timedelta = timedelta(0)  # on top of the usual delay
    newest_age: timedelta = timedelta(minutes=5)  # of the newest earthquake
    keep_bytes: float = 1.0
    answer: Callable[[], httpx.Response] | None = None  # instead of any data


@dataclass(frozen=True)
class Fault:
    """One way to break a feed."""

    name: str
    label: str
    damage: Callable[[Served], None]
    feeds: tuple[str, ...] = ("gharchive", "wikimedia", "usgs")
    hours: int = 1  # how many hours in a row it lasts


# --- The faults ---


def lose(share: float) -> Callable[[Served], None]:
    def damage(served: Served) -> None:
        keep = round(len(served.records) * (1 - share))
        served.records = served.dice.sample(served.records, keep)

    return damage


def lose_main_kind(served: Served) -> None:
    main, key = MAIN_KIND[served.feed_id], "type"
    served.records = [r for r in served.records if (r.get("properties") or r)[key] != main]


def blank_field(share: float) -> Callable[[Served], None]:
    def damage(served: Served) -> None:
        for record in served.dice.sample(served.records, round(len(served.records) * share)):
            record[TEXT_FIELD[served.feed_id]] = None

    return damage


def rename_field(served: Served) -> None:
    for record in served.records:
        record["renamed"] = record.pop(TEXT_FIELD[served.feed_id])


def add_field(served: Served) -> None:
    for record in served.records:
        record["something_new"] = 1


def repeat(share: float) -> Callable[[Served], None]:
    def damage(served: Served) -> None:
        extra = served.dice.sample(served.records, round(len(served.records) * share))
        served.records = served.records + extra

    return damage


def wrong_values(served: Served) -> None:
    """Every record is there and complete, but the content is nonsense."""
    for record in served.records:
        name = TEXT_FIELD[served.feed_id]
        if served.feed_id == "usgs":
            record["properties"]["place"] = "nowhere"
        else:
            record[name] = "nobody"


def late(served: Served) -> None:
    served.late_by = timedelta(hours=3)


def freeze(served: Served) -> None:
    served.newest_age = timedelta(hours=8)


def cut_short(served: Served) -> None:
    served.keep_bytes = 0.5


def replace_answer(status: int, text: str) -> Callable[[Served], None]:
    def damage(served: Served) -> None:
        served.answer = lambda: httpx.Response(status, content=text.encode())

    return damage


FAULTS = [
    Fault("lose-95", "95% of the records are lost", lose(0.95)),
    Fault("lose-80", "80% of the records are lost", lose(0.80)),
    Fault("lose-50", "Half of the records are lost", lose(0.50)),
    Fault("lose-30", "30% of the records are lost", lose(0.30)),
    Fault("lose-10", "10% of the records are lost", lose(0.10)),
    Fault("main-kind", "The main kind of record vanishes", lose_main_kind),
    Fault("rename", "A required field gets another name", rename_field),
    Fault("blank", "A required field is empty in 2% of the records", blank_field(0.02)),
    Fault("new-field", "An unknown field appears", add_field),
    Fault("repeat", "2% of the records arrive twice", repeat(0.02)),
    Fault("wrong", "Every record is there, but with nonsense in it", wrong_values),
    Fault("late", "The data is 3 hours late", late),
    Fault("frozen", "The file is new, but nothing in it is", freeze, feeds=("usgs",)),
    Fault("cut", "The download stops halfway", cut_short, hours=2),
    Fault(
        "html",
        "An error page arrives instead of data",
        replace_answer(200, "<h1>Sorry</h1>"),
        hours=2,
    ),
    Fault("down", "The server is down for two hours", replace_answer(503, ""), hours=2),
    Fault("hiccup", "The server is down for one check only", replace_answer(503, "")),
]


# --- The pretend servers ---


def healthy_records(feed_id: str, kinds: dict[str, int], hour: datetime) -> list[dict]:
    """Made-up records in the real shape, with the real number of each kind."""
    records = []
    others = cycle(OTHER_KINDS)
    for kind, count in kinds.items():
        for _ in range(round(count / SCALE[feed_id])):
            name = next(others) if kind == "other" else kind
            records.append(RECORD[feed_id](str(len(records)), name, hour))
    return records


def github_event(name: str, kind: str, hour: datetime) -> dict:
    return {
        "id": name,
        "type": kind,
        "actor": {"id": 1},
        "repo": {"id": 1},
        "payload": {},
        "public": True,
        "created_at": format_time(hour),
    }


def wiki_event(name: str, kind: str, hour: datetime) -> dict:
    return {
        "meta": {"id": name, "domain": "example.org", "dt": format_time(hour)},
        "type": kind,
        "title": "A page",
        "user": "someone",
        "wiki": "examplewiki",
        "timestamp": int(hour.timestamp()),
        "bot": False,
        "server_name": "example.org",
    }


def quake(name: str, kind: str, hour: datetime) -> dict:
    when = int((hour - timedelta(hours=12)).timestamp() * 1000)
    details = {"time": when, "updated": when, "place": "here", "type": kind, "status": "automatic"}
    return {"id": name, "geometry": {"type": "Point"}, "properties": details}


RECORD = {"gharchive": github_event, "wikimedia": wiki_event, "usgs": quake}


def serve(served: Served, hour: datetime, now: datetime) -> Callable:
    """Answer requests the way the real server of this feed does."""

    def gharchive(_: httpx.Request) -> httpx.Response:
        body = gzip.compress(b"".join(json.dumps(r).encode() + b"\n" for r in served.records), 1)
        published = hour + timedelta(hours=1, minutes=5) + served.late_by
        headers = {"Last-Modified": format_datetime(published, usegmt=True)}
        return httpx.Response(200, content=cut(body), headers=headers)

    def wikimedia_stream(request: httpx.Request) -> httpx.Response:
        if "since" in request.url.params:
            after = hour + timedelta(seconds=61)
            events = [
                wiki_event(f"after {n}", "edit", after) for n in range(wikimedia.EVENTS_PAST_END)
            ]
            events = served.records + events
        else:
            newest = now - timedelta(seconds=2) - served.late_by
            events = [wiki_event(f"live {n}", "edit", newest) for n in range(wikimedia.LIVE_EVENTS)]
        body = b"".join(
            b"event: message\ndata: " + json.dumps(e).encode() + b"\n\n" for e in events
        )
        return httpx.Response(200, content=cut(body))

    def usgs(_: httpx.Request) -> httpx.Response:
        made = now - timedelta(minutes=1) - served.late_by
        if served.records and served.records[0].get("properties"):
            newest = made - served.newest_age
            served.records[0]["properties"]["time"] = int(newest.timestamp() * 1000)
        metadata = {"generated": int(made.timestamp() * 1000)}
        body = json.dumps({"metadata": metadata, "features": served.records}).encode()
        return httpx.Response(200, content=cut(body))

    def cut(body: bytes) -> Iterator[bytes]:
        body = body[: int(len(body) * served.keep_bytes)]
        # In pieces, as from a real connection. httpx counts no bytes for a ready-made answer.
        return (body[start : start + 16_384] for start in range(0, len(body), 16_384))

    by_feed = {"gharchive": gharchive, "wikimedia": wikimedia_stream, "usgs": usgs}
    return lambda request: served.answer() if served.answer else by_feed[served.feed_id](request)


# --- The test itself ---


@dataclass
class Track:
    """The hours of one feed, filled one after another with test cases."""

    feed_id: str
    contract: dict
    next_hour: datetime = FIRST_HOUR
    observations: list[dict] = field(default_factory=list)
    cases: dict[str, list[str]] = field(default_factory=dict)  # case -> the ids of its last hours

    def __post_init__(self) -> None:
        # One client for all cases, because making one takes far longer than using it.
        self.answer: Callable = lambda _: httpx.Response(500)
        self.client = make_client(
            transport=httpx.MockTransport(lambda request: self.answer(request))
        )

    def observe(self, case: str, kinds: dict, fault: Fault | None, number: int) -> None:
        """Run the real collector for one case, and note which hour holds its verdict."""
        for _ in range(fault.hours if fault else 1):
            hour = self.next_hour
            self.next_hour += timedelta(hours=1)
            # GH Archive is read after its hour is over, and a late file only once it is there.
            now = hour + timedelta(hours=5 if self.feed_id == "gharchive" else 0, minutes=17)
            served = Served(
                self.feed_id,
                healthy_records(self.feed_id, kinds, hour),
                random.Random(f"{self.feed_id} {case} {number}"),
            )
            if fault:
                fault.damage(served)
            self.answer = serve(served, hour, now)
            observation = check(self.client, self.contract, hour, "live", lambda now=now: now)
            self.observations.append(observation)
        self.cases.setdefault(case, []).append(observation["observation_id"])

    def add_good_hour(self) -> None:
        """Repeat the first healthy hour, so that one case never confirms the next."""
        hour = format_time(self.next_hour)
        self.next_hour += timedelta(hours=1)
        again = {"hour": hour, "observation_id": f"{self.feed_id}|{hour}"}
        self.observations.append(self.observations[0] | again)


def spread(samples: list, count: int) -> list:
    """At most `count` samples, evenly spread over all of them."""
    count = min(count, len(samples))
    return [samples[index * len(samples) // count] for index in range(count)]


def run_fault_test(build_dir: Path) -> dict:
    """Run every case and count the verdicts."""
    with ProcessPoolExecutor() as pool:  # the feeds have nothing to do with each other
        results = dict(
            zip(contracts_by_feed(), pool.map(try_one_feed, contracts_by_feed()), strict=True)
        )
    verdicts = judge(
        build_dir, [item for observations, _ in results.values() for item in observations]
    )

    def count(case: str) -> list[dict]:
        rows = []
        for feed_id, (_, cases) in results.items():
            if case in cases:
                found = [verdicts[observation_id] for observation_id in cases[case]]
                rows.append(
                    {
                        "feed_id": feed_id,
                        "tried": len(found),
                        **{name: found.count(name) for name in ("broken", "suspicious", "healthy")},
                    }
                )
        return rows

    return {
        "version": 1,
        "healthy": count("healthy"),
        "faults": [
            {"name": fault.name, "label": fault.label, "feeds": count(fault.name)}
            for fault in FAULTS
        ],
    }


def try_one_feed(feed_id: str) -> tuple[list[dict], dict[str, list[str]]]:
    """Run the collector for every case of one feed. Returns the observations and the cases."""
    samples = {
        feed["feed_id"]: [sample["kinds"] for sample in feed["samples"]]
        for feed in json.loads(SAMPLES_PATH.read_text(encoding="utf-8"))["feeds"]
    }
    track = Track(feed_id, contracts_by_feed()[feed_id])
    # The collectors wait between tries. The pretend servers do not need that.
    with patch("data_monitor.http.sleep"), patch("data_monitor.feeds.wikimedia.sleep"):
        for number, kinds in enumerate(samples[feed_id]):
            track.observe("healthy", kinds, None, number)
        for fault in FAULTS:
            if feed_id in fault.feeds:
                for number, kinds in enumerate(spread(samples[feed_id], TRIES)):
                    track.observe(fault.name, kinds, fault, number)
                    track.add_good_hour()
    return track.observations, track.cases


def judge(build_dir: Path, observations: list[dict]) -> dict[str, str]:
    """Let the real dbt project judge every hour. Returns the status by observation id."""
    raw = build_dir / "raw"
    raw.mkdir(parents=True)
    lines = [json.dumps(item) for item in observations]
    (raw / "cases.json").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (build_dir / "contracts.json").write_text(json.dumps(load_contracts()), encoding="utf-8")
    baselines = json.loads(BASELINES_PATH.read_text(encoding="utf-8"))
    for feed in baselines["feeds"]:
        feed["baseline_count"] /= SCALE[feed["feed_id"]]
    (build_dir / "baselines.json").write_text(json.dumps(baselines), encoding="utf-8")

    newest = max(parse_time(item["hour"]) for item in observations)
    run_dbt(build_dir, as_of=newest + timedelta(hours=6))
    with duckdb.connect(str(build_dir / "monitor.duckdb"), read_only=True) as db:
        return dict(db.execute("select observation_id, status from fct_hour_status").fetchall())


def readme_table(result: dict) -> str:
    """The result as the table in README.md, all feeds together, best caught first."""

    def share(feeds: list[dict], verdict: str) -> float:
        return sum(row[verdict] for row in feeds) / sum(row["tried"] for row in feeds)

    lines = [
        "| What was broken | Called broken | Called suspicious | Missed |",
        "|---|---:|---:|---:|",
    ]

    def order(fault: dict) -> tuple[float, float]:
        return share(fault["feeds"], "healthy"), -share(fault["feeds"], "broken")

    for fault in sorted(result["faults"], key=order):
        shares = [share(fault["feeds"], verdict) for verdict in ("broken", "suspicious", "healthy")]
        cells = [f"{value:.0%}" if value else "–" for value in shares]
        lines.append(f"| {fault['label']} | {' | '.join(cells)} |")
    return "\n".join(lines)


def main() -> None:
    """Run the test, print a table and write the result."""
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args()
    with tempfile.TemporaryDirectory() as folder:
        result = run_fault_test(Path(folder) / "build")
    for case in [
        {"label": "HEALTHY (nothing should be found)", "feeds": result["healthy"]},
        *result["faults"],
    ]:
        found = "  ".join(
            f"{row['feed_id']} {row['broken']}+{row['suspicious']} of {row['tried']}"
            for row in case["feeds"]
        )
        print(f"{case['label']:<50} {found}")
    print("\nFor README.md:\n")
    print(readme_table(result))
    FAULT_TEST_PATH.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
