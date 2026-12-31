"""Tests for comparing GitHub's own events with what the archive kept."""

import gzip
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from data_monitor.capture import measure_capture
from data_monitor.config import CAPTURE_PATH, ROOT, MonitorError

START = datetime(2026, 12, 31, 13, 50, tzinfo=UTC)


class World:
    """A pretend GitHub, a pretend archive and a clock that only moves while somebody waits."""

    def __init__(self) -> None:
        self.now = START
        self.archive: dict[int, list[dict]] = {}
        self.feed: list[list[dict]] = []

    def clock(self) -> datetime:
        return self.now

    def pause(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)

    def answer(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.github.com":
            assert request.headers["Authorization"] == "Bearer a token"
            if request.url.params["page"] != "1":
                return httpx.Response(200, json=[])
            return httpx.Response(200, json=self.feed.pop(0))
        assert "Authorization" not in request.headers  # the token is for GitHub only
        hour = int(request.url.path.removesuffix(".json.gz").rsplit("-", 1)[1])
        published = START.replace(minute=5) + timedelta(hours=hour - START.hour + 1)
        if hour not in self.archive or self.now < published:
            return httpx.Response(404)
        lines = [json.dumps(item) for item in self.archive[hour]]
        return httpx.Response(200, content=gzip.compress("\n".join(lines).encode()))


@pytest.fixture
def world() -> World:
    return World()


@pytest.fixture
def measure(world, client_for, tmp_path):
    def run(minutes: int) -> dict:
        path = tmp_path / "capture.json"
        result = measure_capture(
            client_for(world.answer), "a token", minutes, path, world.clock, world.pause
        )
        assert json.loads(path.read_text(encoding="utf-8")) == result
        return result

    return run


def event(
    name: str, kind: str = "PushEvent", when: str = "2026-12-31T13:49:00Z", actor: int | None = None
) -> dict:
    actor = int(name) if actor is None else actor
    return {"id": name, "type": kind, "created_at": when, "actor": {"id": actor}, "repo": {"id": 1}}


def test_counts_each_event_once_and_looks_in_the_next_hour_too(world, measure):
    old = event("4", when="2026-12-31T01:50:00Z")
    world.feed = [[event("1"), event("2"), old], [event("2"), event("3", "WatchEvent")]]
    world.archive = {13: [event("1"), event("99"), old], 14: [event("3", "WatchEvent")]}
    result = measure(minutes=2)
    assert (result["published"], result["archived"]) == (3, 2)
    assert result["kinds"] == [
        {"kind": "PushEvent", "published": 2, "archived": 1},
        {"kind": "WatchEvent", "published": 1, "archived": 1},
    ]
    late = {"kind": "PushEvent", "events": 1, "youngest_hours": 12.0, "median_hours": 12.0}
    assert result["late_kinds"] == [late]
    assert result["archive_hours"] == ["2026-12-31T13:00:00Z", "2026-12-31T14:00:00Z"]


def test_the_same_event_under_another_id_still_counts_as_archived(world, measure):
    world.feed = [[event("1", actor=7), event("2", actor=8)]]
    world.archive = {13: [event("50", actor=7), event("51", actor=9)], 14: []}
    assert measure(minutes=1)["archived"] == 1


def test_an_event_without_a_repository_id_does_not_stop_the_count(world, measure):
    world.feed = [[event("1") | {"repo": {"name": "gone"}}, event("2") | {"actor": None}]]
    world.archive = {13: [event("1")], 14: []}
    result = measure(minutes=1)
    assert (result["published"], result["archived"]) == (2, 1)


def test_an_archive_file_that_never_comes_is_not_counted_as_lost_events(world, measure):
    world.feed = [[event("1")]]
    world.archive = {13: [event("1")]}
    with pytest.raises(MonitorError, match="14:00 is not there"):
        measure(minutes=1)


def test_seeing_nothing_proves_nothing(world, measure):
    world.feed = [[]]
    with pytest.raises(MonitorError, match="nothing to compare"):
        measure(minutes=1)


def test_the_readme_quotes_the_published_measurement():
    result = json.loads(CAPTURE_PATH.read_text(encoding="utf-8"))
    pushes = next(late for late in result["late_kinds"] if late["kind"] == "PushEvent")
    assert "PushEvent" not in {row["kind"] for row in result["kinds"]}
    assert pushes["youngest_hours"] >= 11 and pushes["median_hours"] > 24
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert f"{result['archived']:,} of {result['published']:,} recent events" in readme
