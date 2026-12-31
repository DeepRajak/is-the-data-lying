"""The published fault test must still be true for the monitor as it is now."""

import json

from data_monitor.config import FAULT_TEST_PATH, ROOT
from fault_test import readme_table, run_fault_test

PUBLISHED = json.loads(FAULT_TEST_PATH.read_text(encoding="utf-8"))


def test_the_published_results_are_what_the_monitor_does_today(tmp_path):
    # If this fails after a change to a check or a limit, look at what changed, and then run
    # "uv run python tests/fault_test.py" to publish the new results.
    assert run_fault_test(tmp_path / "build") == PUBLISHED


def test_the_readme_quotes_the_published_results():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert readme_table(PUBLISHED) in readme
    healthy = sum(row["tried"] for row in PUBLISHED["healthy"])
    alarms = sum(row["broken"] + row["suspicious"] for row in PUBLISHED["healthy"])
    assert f"**{alarms or 'no'} false alarms in {healthy} healthy samples**" in readme
