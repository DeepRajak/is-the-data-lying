"""Tests for what one check writes down: counting, names, times and the schema."""

import json
from datetime import UTC, datetime, timedelta, timezone

import pytest
from jsonschema import ValidationError

from data_monitor.observation import (
    MAX_NAMES,
    Tally,
    format_time,
    get_field,
    new_observation,
    parse_json,
    parse_time,
    validate_observation,
)

HOUR = datetime(2026, 12, 31, 6, tzinfo=UTC)
CONTRACT = {
    "required_fields": ["id", "kind", "properties.time"],
    "known_fields": ["id", "kind", "properties"],
    "category_field": "kind",
}


def record(number: object = 1, **changes) -> dict:
    return {"id": number, "kind": "quake", "properties": {"time": 5}} | changes


def tally(*records: object) -> dict:
    counted = Tally(CONTRACT, id_field="id")
    for item in records:
        counted.add(item)
    return counted.measurements()


@pytest.mark.parametrize("value", ["", 0, False, [], {}])
def test_empty_values_are_present(value):
    assert tally(record(kind=value))["records_missing_required"] == 0


@pytest.mark.parametrize(
    "broken",
    [
        record(properties={"time": None}),
        record(properties={}),
        record(properties=None),
        record(properties="not an object"),
        {"id": 1, "kind": "quake"},
    ],
)
def test_absent_and_null_are_missing_at_any_depth(broken):
    result = tally(broken)
    assert result["missing_fields"] == [{"field": "properties.time", "missing_count": 1}]
    assert result["records_missing_required"] == 1


def test_a_record_lacking_two_fields_counts_once_but_names_both():
    result = tally(record(1, kind=None, properties=None), record(2))
    assert result["records_missing_required"] == 1
    assert [gap["field"] for gap in result["missing_fields"]] == ["kind", "properties.time"]


def test_every_repeat_of_an_id_is_a_duplicate_but_missing_ids_are_not():
    result = tally(record(7), record(7), record(7), record(8), record(None), record(None))
    assert result["duplicate_count"] == 2
    assert result["record_count"] == 6  # counted before removing duplicates


def test_unreadable_records_are_counted_apart():
    result = tally(record(1), None, ["a list"], "text", 5)
    assert (result["record_count"], result["invalid_record_count"]) == (1, 4)


def test_values_of_the_wrong_type_do_not_crash_the_count():
    result = tally(record(["a list"]), record({"an": "object"}), record(3, kind=["a list"]))
    assert result["record_count"] == 3
    assert result["duplicate_count"] == 0
    assert result["category_counts"] == [{"category": "quake", "record_count": 2}]


def test_new_top_level_fields_are_reported_unless_the_contract_does_not_check_them():
    assert tally(record(extra=1), record(2, another=1))["unexpected_fields"] == ["another", "extra"]

    unchecked = Tally(CONTRACT | {"known_fields": None}, id_field="id")
    unchecked.add(record(extra=1))
    assert unchecked.measurements()["unexpected_fields"] == []


def test_a_feed_that_invents_names_cannot_bloat_or_break_the_observation():
    odd_name = "bad\ud800name\n" + "x" * 500  # half a character, a line break, and far too long
    records = [record(n, kind=f"kind {n}", **{f"field {n}": 1, odd_name: 1}) for n in range(500)]
    result = tally(*records)
    assert len(result["category_counts"]) == MAX_NAMES
    assert len(result["unexpected_fields"]) == MAX_NAMES
    stored = json.dumps(result, ensure_ascii=False).encode("utf-8")  # raises on half a character
    assert len(stored) < 10_000


@pytest.mark.parametrize("raw", [b"", b"{", b'{"a": "\xff"}', b"[" * 100_000, b"1" * 5000])
def test_unreadable_json_is_none_instead_of_a_crash(raw):
    assert parse_json(raw) is None


def test_a_path_through_something_that_is_not_an_object_finds_nothing():
    assert get_field({"meta": "text"}, "meta.dt") is None
    assert get_field(["a list"], "meta.dt") is None


def test_times_are_written_in_utc_and_read_only_with_a_time_zone():
    india = timezone(timedelta(hours=5, minutes=30))
    assert format_time(datetime(2026, 12, 31, 11, 30, tzinfo=india)) == "2026-12-31T06:00:00Z"
    assert parse_time("2026-12-31T06:00:00.874Z") == HOUR + timedelta(milliseconds=874)
    for unusable in ("2026-12-31T06:00:00", "yesterday", "", None, 1798696800):
        assert parse_time(unusable) is None


def test_a_filled_in_observation_matches_the_schema():
    window = (HOUR, HOUR + timedelta(hours=1))
    good = new_observation("usgs", HOUR, window, "live", HOUR, **tally(record(), None))
    validate_observation(good)
    assert good["observation_id"] == "usgs|2026-12-31T06:00:00Z"

    for mistake in ({"delay_seconds": -1}, {"mode": "sometimes"}, {"surprise": 1}):
        with pytest.raises(ValidationError):
            validate_observation(good | mistake)
