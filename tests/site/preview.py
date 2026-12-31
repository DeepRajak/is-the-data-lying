"""Preview the status page with sample data, one folder for each state it has to handle.

Run from the project root:  uv run --no-sync python tests/site/preview.py
Then open http://localhost:8642/ for the sample, or http://localhost:8642/stale/ and so on.

Pages are assembled in build/preview, so sample data never goes near site/. Each one is rebuilt
when it is opened, so a refresh shows the latest edits.
"""

import copy
import json
import re
import shutil
import time
from datetime import UTC, datetime, timedelta
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from data_monitor.subscribe import live_files

ROOT = Path(__file__).resolve().parents[2]
SITE = ROOT / "site"
SAMPLE = ROOT / "tests" / "fixtures" / "status.sample.json"
PREVIEW = ROOT / "build" / "preview"
PORT = 8642

TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def move_times(text: str, shift: timedelta) -> str:
    def moved(match: re.Match) -> str:
        return (datetime.strptime(match[0], FORMAT) + shift).strftime(FORMAT)

    return TIMESTAMP.sub(moved, text)


def fresh_sample() -> dict:
    """The sample moved by whole hours, so it looks like it was made less than an hour ago."""
    text = SAMPLE.read_text(encoding="utf-8")
    made = datetime.strptime(json.loads(text)["generated_at"], FORMAT).replace(tzinfo=UTC)
    hours = (datetime.now(UTC) - made) // timedelta(hours=1)
    return json.loads(move_times(text, timedelta(hours=hours)))


def stale(status: dict) -> dict:
    return json.loads(move_times(json.dumps(status), timedelta(hours=-9)))


def healthy(status: dict) -> dict:
    for feed in status["feeds"]:
        usual = feed["baseline_count"]
        feed |= {"status": "healthy", "summary": "All 7 checks passed", "volume_ratio": 1.0}
        feed["record_count"] = round(usual)
        for check in feed["checks"]:
            check |= {"result": "pass", "detail": "Nothing unusual"}
        for number, hour in enumerate(feed["history"]):
            wobble = 1 + ((number * 7) % 11 - 5) / 40
            hour |= {"status": "healthy", "record_count": round(usual * wobble)}
    status["incidents"] = []
    return status


def never_checked(status: dict) -> dict:
    """The first feed is as a new one arrives. The second also has no usual amount and no checks."""
    first, second, _ = status["feeds"]
    for feed in (first, second):
        feed |= dict.fromkeys(["last_hour", "last_checked_at", "record_count", "volume_ratio"])
        feed |= {
            "status": "unknown",
            "summary": "We have no recent checks of this feed",
            "history": [],
        }
    for check in first["checks"]:
        check |= {"result": "not_measured", "detail": "We have no recent checks of this feed"}
    second |= {
        "checks": [],
        "baseline_count": None,
        "baseline_note": "No usual amount has been set",
    }
    status["incidents"] = []
    return status


def empty(status: dict) -> dict:
    nothing = {"archive_history": [], "archive_capture": None, "fault_test": None}
    return status | {"incidents": []} | nothing


def awkward(status: dict) -> dict:
    """Text that is too long or looks like code, and more incidents than fit in a short list."""
    first, second, third = status["feeds"]
    first["name"] = "<img src=x onerror=\"document.title='hacked'\"> feed"
    first["homepage"] = "https://user:secret@example.com/"
    first["summary"] = "Several things look wrong at once. " * 9 + "missing_field_" * 12
    first["history"][-20]["record_count"] = 2_000_000  # A spike that dwarfs the usual amount.
    second |= {"status": "suspicious", "volume_ratio": 4.21, "record_count": 7_412}
    second["checks"][2] |= {"result": "warn", "detail": "Far more records than usual."}
    third["status"] = "broken"
    ended = status["incidents"][1]
    status["incidents"] += [copy.deepcopy(ended) for _ in range(20)]
    status["incidents"][2] |= {"started_before_history": True, "hours_broken": 1}
    return status


def damaged(status: dict) -> dict:
    del status["feeds"][1]["checks"][0]["label"]
    return status


STATES = {
    "": lambda status: status,
    "stale": stale,
    "healthy": healthy,
    "never-checked": never_checked,
    "empty": empty,
    "awkward": awkward,
    "damaged": damaged,
    "missing": None,  # No status.json at all.
    "loading": lambda status: status,  # Served after a long pause, see do_GET.
}


def assemble(state: str) -> None:
    folder = PREVIEW / state
    data = folder / "data"
    shutil.copytree(SITE, folder, dirs_exist_ok=True)
    data.mkdir(exist_ok=True)
    change = STATES[state]
    if change:
        text = json.dumps(change(fresh_sample()))
        (data / "status.json").write_text(text, encoding="utf-8")
        if state != "damaged":
            for name, content in live_files(json.loads(text)).items():
                (folder / name).parent.mkdir(exist_ok=True)
                (folder / name).write_bytes(content)


class PreviewHandler(SimpleHTTPRequestHandler):
    # Windows can list .js as plain text in its registry, and browsers refuse to run that.
    extensions_map = SimpleHTTPRequestHandler.extensions_map | {
        ".js": "text/javascript",
        ".svg": "image/svg+xml",
    }

    def do_GET(self) -> None:
        state = self.path.strip("/")
        if self.path.endswith("/") and state in STATES:
            assemble(state)
        if self.path == "/loading/data/status.json":
            time.sleep(15)
        super().do_GET()

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


def main() -> None:
    shutil.rmtree(PREVIEW, ignore_errors=True)
    for state in STATES:
        assemble(state)
        print(f"http://localhost:{PORT}/{state}")
    handler = partial(PreviewHandler, directory=str(PREVIEW))
    ThreadingHTTPServer(("127.0.0.1", PORT), handler).serve_forever()


if __name__ == "__main__":
    main()
