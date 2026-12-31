"""Tests that a local folder and S3 behave the same. S3 is imitated in memory by moto."""

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import boto3
import pytest
from botocore.stub import Stubber
from moto import mock_aws

from data_monitor.config import MonitorError
from data_monitor.storage import (
    MAX_REQUESTS,
    LocalStorage,
    S3Storage,
    StorageError,
    observation_key,
    open_storage,
    save_observation,
    stored_observation,
)

KEY = "raw/feed=usgs/date=2026-12-31/hour=06.json"


def observation(fetch_status: str, note: str = "") -> dict:
    return {
        "feed_id": "usgs",
        "hour": "2026-12-31T06:00:00Z",
        "fetch_status": fetch_status,
        "error": note,
    }


@pytest.fixture
def s3(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        client = boto3.client("s3")
        client.create_bucket(Bucket="test-bucket")
        yield client


@pytest.fixture(params=["local", "s3"])
def storage(request, tmp_path):
    """Both stores must behave the same, so the shared tests run against each."""
    if request.param == "local":
        return LocalStorage(tmp_path / "folder with a space")
    return S3Storage("test-bucket", "some/prefix", client=request.getfixturevalue("s3"))


# --- What both stores promise ---


def test_reads_back_what_was_written_and_replaces_it(storage):
    assert storage.read(KEY) is None
    storage.write(KEY, b"first")
    storage.write(KEY, b"second")
    assert storage.read(KEY) == b"second"


def test_lists_only_the_given_folder_with_keys_that_can_be_read_back(storage):
    storage.write("raw/feed=usgs/date=2026-12-31/hour=07.json", b"{}")
    storage.write(KEY, b"{}")
    storage.write("raw/feed=usgs/date=2026-12-30/hour=06.json", b"{}")
    # Shares the start of its name with the folder we ask for, but is not inside it.
    storage.write("raw/feed=usgs/date=2026-12-31-old/hour=06.json", b"{}")

    keys = storage.list_keys("raw/feed=usgs/date=2026-12-31")

    assert keys == [KEY, "raw/feed=usgs/date=2026-12-31/hour=07.json"]
    assert storage.read(keys[0]) == b"{}"
    assert storage.list_keys("raw/feed=nothing") == []


@pytest.mark.parametrize("failure", ["missing", "unreachable", "invalid"])
def test_a_failed_recheck_never_replaces_a_good_observation(storage, failure):
    assert save_observation(storage, observation("ok")) is True
    assert save_observation(storage, observation(failure)) is False
    assert stored_observation(storage, KEY)["fetch_status"] == "ok"


@pytest.mark.parametrize("newer", ["ok", "missing"])
def test_a_failure_is_replaced_by_any_newer_result(storage, newer):
    save_observation(storage, observation("unreachable", "old"))
    assert save_observation(storage, observation(newer, "new")) is True
    assert json.loads(storage.read(KEY))["error"] == "new"


def test_a_damaged_file_does_not_block_its_own_repair(storage):
    storage.write(KEY, b'{"fetch_status": "o')
    assert save_observation(storage, observation("missing")) is True
    assert stored_observation(storage, KEY)["fetch_status"] == "missing"


# --- Local folder ---


def test_an_interrupted_write_keeps_the_old_file_and_leaves_no_litter(tmp_path, monkeypatch):
    storage = LocalStorage(tmp_path)
    storage.write(KEY, b"old")

    def crash(*_):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", crash)
    with pytest.raises(OSError, match="disk full"):
        storage.write(KEY, b"new")
    assert storage.read(KEY) == b"old"
    assert [path.name for path in (tmp_path / KEY).parent.iterdir()] == ["hour=06.json"]


# --- S3 ---


def test_s3_objects_are_stored_under_the_prefix(s3):
    S3Storage("test-bucket", "/some/prefix/", client=s3).write(KEY, b"{}")
    stored = s3.list_objects_v2(Bucket="test-bucket")["Contents"]
    assert [item["Key"] for item in stored] == [f"some/prefix/{KEY}"]


def test_s3_listing_follows_every_page(s3):
    # S3 returns at most 1,000 keys per answer. Two weeks of observations is more than that.
    storage = S3Storage("test-bucket", client=s3, capped=False)
    for number in range(1005):
        storage.write(f"raw/{number:04}.json", b"{}")
    assert len(storage.list_keys("raw")) == 1005


@pytest.mark.parametrize("code, status", [("AccessDenied", 403), ("NoSuchBucket", 404)])
def test_an_s3_problem_is_never_read_as_nothing_there(code, status):
    client = boto3.client(
        "s3", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test"
    )
    storage = S3Storage("test-bucket", client=client)
    with Stubber(client) as stub:
        stub.add_client_error("get_object", code, http_status_code=status)
        with pytest.raises(StorageError, match=code):
            storage.read(KEY)

        # Not knowing whether a good result exists, a failed one must not be written. Any attempt
        # to write would raise a different error here, because no answer is prepared for it.
        stub.add_client_error("get_object", code, http_status_code=status)
        with pytest.raises(StorageError, match=code):
            save_observation(storage, observation("missing"))


def test_an_s3_listing_error_is_not_an_empty_list(s3):
    with pytest.raises(StorageError, match="NoSuchBucket"):
        S3Storage("no-such-bucket", client=s3).list_keys("raw")


@pytest.mark.parametrize(
    "kind, request_once",
    [
        ("read", lambda storage: storage.read(KEY)),
        ("write", lambda storage: storage.write(KEY, b"{}")),
        ("list", lambda storage: storage.list_keys("raw")),
    ],
)
def test_a_runaway_loop_is_stopped_before_it_costs_much(s3, monkeypatch, kind, request_once):
    monkeypatch.setitem(MAX_REQUESTS, kind, 3)
    capped = S3Storage("test-bucket", client=s3)
    for _ in range(3):
        request_once(capped)
    with pytest.raises(StorageError, match="Stopped after 3"):
        request_once(capped)

    by_hand = S3Storage("test-bucket", client=s3, capped=False)
    for _ in range(5):
        request_once(by_hand)


def test_even_a_month_of_runaway_runs_stays_cheap():
    """At us-east-1 prices, with two runs an hour. A run opens one store to collect, one to pull."""
    price = {"read": 0.0000004, "list": 0.000005, "write": 0.000005}
    worst_run = 2 * sum(MAX_REQUESTS[kind] * price[kind] for kind in price)
    assert worst_run * 2 * 24 * 31 < 6


# --- Addresses and keys ---


def test_opens_the_store_an_address_describes(s3):
    local = open_storage("local:C:/some folder/data")
    assert isinstance(local, LocalStorage)
    assert local.root == Path("C:/some folder/data")

    bucket = open_storage("s3://test-bucket/a/b")
    assert isinstance(bucket, S3Storage)
    assert (bucket.bucket, bucket.prefix) == ("test-bucket", "a/b/")
    assert open_storage("s3://test-bucket").prefix == ""


@pytest.mark.parametrize("address", ["", "local:", "s3://", "data", "gs://bucket"])
def test_refuses_an_address_it_does_not_understand(address):
    with pytest.raises(MonitorError, match="DATA_MONITOR_STORAGE"):
        open_storage(address)


def test_keys_are_zero_padded():
    assert observation_key("usgs", datetime(2026, 1, 2, 3, tzinfo=UTC)) == (
        "raw/feed=usgs/date=2026-01-02/hour=03.json"
    )
