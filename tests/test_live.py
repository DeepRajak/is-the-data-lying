"""Checks against the real feeds. Not part of an ordinary run. Start them with:

uv run pytest -m live
"""

import os
from datetime import UTC, datetime, timedelta

import pytest

from data_monitor.feeds import gharchive, usgs, wikimedia
from data_monitor.http import make_client
from data_monitor.observation import floor_hour, utc_now, validate_observation

pytestmark = pytest.mark.live


@pytest.fixture
def client():
    with make_client(os.environ.get("DATA_MONITOR_CONTACT")) as client:
        yield client


@pytest.mark.parametrize(
    "hour, records, pushes",
    [
        (datetime(2026, 12, 30, 15, tzinfo=UTC), 2_638, 0),
        (datetime(2025, 12, 29, 3, tzinfo=UTC), 140_994, 93_554),  # about 35 MB
    ],
)
def test_gharchive_files_give_the_counts_measured_before(client, contracts, hour, records, pushes):
    result = gharchive.observe(client, contracts["gharchive"], hour, "backfill")
    validate_observation(result)
    kinds = {kind["category"]: kind["record_count"] for kind in result["category_counts"]}
    assert (result["record_count"], kinds.get("PushEvent", 0)) == (records, pushes)
    assert result["invalid_record_count"] == 0


def test_usgs_live_feed_is_readable_and_recent(client, contracts):
    result = usgs.observe(client, contracts["usgs"], floor_hour(utc_now()), "live")
    validate_observation(result)
    assert result["record_count"] > 20
    assert result["delay_seconds"] < 3600
    assert "earthquake" in {kind["category"] for kind in result["category_counts"]}


def test_usgs_catalogue_and_count_agree(client, contracts):
    hour = floor_hour(utc_now()) - timedelta(hours=48)
    start, end = usgs.window_for(hour, "backfill", hour)
    result = usgs.observe(client, contracts["usgs"], hour, "backfill")
    # The catalogue is still being edited, so allow for a small change between the two requests.
    assert abs(result["record_count"] - usgs.count_events(client, start, end)) <= 2


@pytest.mark.skipif(
    not os.environ.get("DATA_MONITOR_CONTACT"),
    reason="Wikimedia asks automated clients for contact details: set DATA_MONITOR_CONTACT",
)
def test_wikimedia_replays_give_the_same_count_every_time(client, contracts):
    hour = floor_hour(utc_now()) - timedelta(hours=24)
    first = wikimedia.observe(client, contracts["wikimedia"], hour, "live")
    second = wikimedia.observe(client, contracts["wikimedia"], hour, "backfill")
    validate_observation(first)
    assert first["record_count"] == second["record_count"] > 100
    assert first["duplicate_count"] == 0
    assert first["delay_seconds"] < 120
