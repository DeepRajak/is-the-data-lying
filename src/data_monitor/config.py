"""Where things live, what the environment can change, and the data contract."""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml

# The project runs from a checkout (uv installs it in editable mode), so the project folder is
# two levels above this package.
ROOT = Path(__file__).resolve().parents[2]

CONTRACTS_PATH = ROOT / "contracts" / "feeds.yml"
OBSERVATION_SCHEMA_PATH = ROOT / "schemas" / "observation.schema.json"
REFERENCE_DIR = ROOT / "reference"
BASELINES_PATH = REFERENCE_DIR / "baselines.json"
HISTORY_PATH = REFERENCE_DIR / "gharchive_history.json"
CAPTURE_PATH = REFERENCE_DIR / "gharchive_capture.json"
FAULT_TEST_PATH = REFERENCE_DIR / "fault_test.json"
SITE_DIR = ROOT / "site"
BUILD_DIR = ROOT / "build"

# Where the page is. Links inside its news feed and its preview picture need the full address.
PAGE_URL = "https://deeprajak.github.io/is-the-data-lying/"


class MonitorError(Exception):
    """A problem we can explain in a sentence. The command line prints it without a traceback."""


@dataclass(frozen=True)
class Settings:
    """Everything that differs between a laptop and production."""

    storage: str
    contact: str | None
    site_bucket: str | None
    distribution_id: str | None


def load_settings(env: Mapping[str, str] = os.environ) -> Settings:
    """Read the DATA_MONITOR_* environment variables. Every one of them is optional."""
    # GitHub Actions passes an undefined variable as an empty string, so "" must mean "not set".
    contact = env.get("DATA_MONITOR_CONTACT") or None
    if contact and not re.fullmatch(r"https?://[!-~]+", contact):
        # It is sent to every feed in the User-Agent, so refuse anything that is not a plain link.
        raise MonitorError(
            "DATA_MONITOR_CONTACT must be a web address, such as https://example.org/about"
        )
    return Settings(
        storage=env.get("DATA_MONITOR_STORAGE") or "local:./data",
        contact=contact,
        site_bucket=env.get("DATA_MONITOR_SITE_BUCKET") or None,
        distribution_id=env.get("DATA_MONITOR_DISTRIBUTION_ID") or None,
    )


def load_contracts(path: Path = CONTRACTS_PATH) -> dict:
    """The whole contract file, as written."""
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def contracts_by_feed(path: Path = CONTRACTS_PATH) -> dict[str, dict]:
    """Each feed's part of the contract, by feed id."""
    return {feed["id"]: feed for feed in load_contracts(path)["feeds"]}
