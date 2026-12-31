"""Tests for the command line: which steps run, in which order, and what stops them."""

import json
import os
import subprocess
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from data_monitor import cli, transform
from data_monitor.config import ROOT, MonitorError, load_settings
from data_monitor.storage import LocalStorage


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch) -> SimpleNamespace:
    """Point every command at a temporary folder and start from a clean environment."""
    for name in ("CONTACT", "SITE_BUCKET", "DISTRIBUTION_ID"):
        monkeypatch.delenv(f"DATA_MONITOR_{name}", raising=False)
    store = tmp_path / "store"
    monkeypatch.setenv("DATA_MONITOR_STORAGE", f"local:{store}")
    monkeypatch.setattr(cli, "BUILD_DIR", tmp_path / "build")
    return SimpleNamespace(store=LocalStorage(store), build=tmp_path / "build")


@pytest.fixture
def internet(monkeypatch, client_for) -> list[str]:
    """Answer every request with a server error, and remember which servers were asked."""
    asked: list[str] = []

    def answer(request):
        asked.append(request.url.host)
        return httpx.Response(503)

    monkeypatch.setattr(cli, "make_client", lambda contact: client_for(answer))
    return asked


# --- Settings ---


def test_an_empty_variable_means_not_set():
    # GitHub Actions passes undefined variables as empty strings.
    names = ("STORAGE", "CONTACT", "SITE_BUCKET", "DISTRIBUTION_ID")
    settings = load_settings({f"DATA_MONITOR_{name}": "" for name in names})
    assert settings == load_settings({})
    assert settings.storage == "local:./data"
    assert settings.contact is None
    assert settings.site_bucket is None


@pytest.mark.parametrize("contact", ["someone@example.org", "example.org", "https://a.org\r\nX: 1"])
def test_only_a_web_address_may_go_into_the_user_agent(contact):
    with pytest.raises(MonitorError, match="DATA_MONITOR_CONTACT"):
        load_settings({"DATA_MONITOR_CONTACT": contact})


# --- collect ---


def test_a_broken_feed_is_a_result_so_the_command_succeeds(internet, workspace):
    assert cli.main(["collect", "--feed", "usgs"]) == 0
    [key] = workspace.store.list_keys("raw")
    assert json.loads(workspace.store.read(key))["fetch_status"] == "unreachable"


def test_storing_nothing_at_all_is_a_failure(internet, monkeypatch, capsys):
    def refuse(*_):
        raise PermissionError("access denied")

    monkeypatch.setattr(LocalStorage, "write", refuse)
    assert cli.main(["collect", "--feed", "usgs"]) == 1
    output = capsys.readouterr()
    assert "NOT STORED: access denied" in output.out
    assert "48 results could not be stored" in output.err


def test_a_crash_in_our_own_code_is_a_failure_and_not_a_quiet_gap(monkeypatch, capsys):
    monkeypatch.setattr(
        cli, "collect", lambda *_, **__: Counter({"stored": 40, "check crashed": 2})
    )
    assert cli.main(["collect", "--feed", "usgs"]) == 1
    assert "2 checks crashed. That is a bug" in capsys.readouterr().err


def test_if_nothing_can_be_reached_our_own_connection_is_the_suspect(internet, baselines, capsys):
    baselines("gharchive", "usgs")
    assert cli.main(["collect", "--hours", "1"]) == 1
    assert "our own connection is the suspect" in capsys.readouterr().err


def test_a_second_run_in_the_same_hour_has_nothing_to_do_and_succeeds(monkeypatch):
    monkeypatch.setattr(cli, "collect", lambda *_, **__: Counter({"already stored": 3}))
    assert cli.main(["collect", "--feed", "usgs"]) == 0


@pytest.fixture
def baselines(monkeypatch, tmp_path):
    """Pretend that exactly these feeds have a baseline."""

    def use(*feed_ids: str) -> None:
        path = tmp_path / "baselines.json"
        path.write_text(json.dumps({"feeds": [{"feed_id": feed_id} for feed_id in feed_ids]}))
        monkeypatch.setattr(cli, "BASELINES_PATH", path)

    return use


def test_a_feed_without_a_baseline_is_not_checked(internet, baselines, capsys):
    # Its amount could not be judged, so a nearly empty feed would be shown as healthy.
    baselines("gharchive")
    assert cli.main(["collect", "--hours", "1"]) == 0
    assert "earthquake.usgs.gov" not in internet
    assert "usgs       NOT CHECKED: its usual amount" in capsys.readouterr().out


def test_wikimedia_is_never_called_without_contact_details(
    internet, baselines, monkeypatch, capsys
):
    baselines("wikimedia", "usgs")
    assert cli.main(["collect", "--hours", "1"]) == 0
    assert "stream.wikimedia.org" not in internet
    assert "wikimedia  NOT CHECKED" in capsys.readouterr().out

    assert cli.main(["collect", "--feed", "wikimedia"]) == 1  # nothing else was asked for
    assert "stream.wikimedia.org" not in internet

    monkeypatch.setenv("DATA_MONITOR_CONTACT", "https://example.org/about-this-monitor")
    assert cli.main(["collect", "--feed", "wikimedia"]) == 0
    assert "stream.wikimedia.org" in internet


@pytest.mark.parametrize(
    "arguments", [[], ["collect", "--hours", "0"], ["collect", "--feed", "x"], ["pull", "--days=3"]]
)
def test_wrong_arguments_are_refused(arguments):
    with pytest.raises(SystemExit) as caught:
        cli.main(arguments)
    assert caught.value.code == 2


# --- reference ---


def test_one_baseline_can_be_measured_without_touching_the_others(monkeypatch):
    measured = []
    monkeypatch.setattr(cli, "measure_baselines", lambda *arguments: measured.append(arguments[2]))
    assert cli.main(["reference", "baselines", "--feed", "usgs"]) == 0
    assert cli.main(["reference", "baselines"]) == 0
    assert measured == [["usgs"], ["gharchive", "usgs"]]  # no contact is set, so no wikimedia


# --- transform ---


def test_dbt_gets_the_time_the_folder_and_the_database(monkeypatch, tmp_path):
    calls = []

    def run(command, **options):
        calls.append((command, options))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", run)
    build = tmp_path / "a build folder"
    transform.run_dbt(build, datetime(2026, 12, 31, 9, 40, 59, 5000, tzinfo=UTC))

    [(command, options)] = calls
    assert Path(command[0]).parent == Path(sys.executable).parent
    assert command[1:7] == ["build", "--project-dir", "dbt", "--profiles-dir", "dbt", "--vars"]
    variables = json.loads(command[7])
    assert variables == {"as_of": "2026-12-31T09:40:59Z", "build_dir": build.as_posix()}
    assert Path(variables["build_dir"]).is_absolute()
    assert options["cwd"] == ROOT
    assert options["env"]["DATA_MONITOR_DB_PATH"] == (build / "monitor.duckdb").as_posix()
    assert options["env"].items() >= {"PATH": os.environ["PATH"]}.items()


def test_a_failing_dbt_run_is_an_error(monkeypatch, tmp_path):
    monkeypatch.setattr(subprocess, "run", lambda *_, **__: SimpleNamespace(returncode=1))
    with pytest.raises(MonitorError, match="exit code 1"):
        transform.run_dbt(tmp_path, datetime(2026, 12, 31, tzinfo=UTC))


def test_a_missing_dbt_is_an_error_that_says_what_to_do(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python"))
    with pytest.raises(MonitorError, match="uv sync"):
        transform.run_dbt(tmp_path, datetime(2026, 12, 31, tzinfo=UTC))


# --- run ---


@pytest.fixture
def steps(monkeypatch) -> SimpleNamespace:
    """Replace all five steps. Each notes that it ran, and fails if told to."""
    log = SimpleNamespace(ran=[], as_of=[], published=None, failing=None, left_out=[], feeds=[])

    def note(name: str) -> None:
        log.ran.append(name)
        if log.failing == name:
            raise MonitorError(f"{name} went wrong")

    def collect(*_, **__):
        note("collect")
        return Counter({"stored": 1})

    def pull(*_, **__):
        note("pull")
        return SimpleNamespace(count=1, problems=log.left_out)

    def run_dbt(build_dir, as_of):
        note("transform")
        log.as_of.append(as_of)

    def export_status(db_path: Path, status_path: Path, as_of: datetime, history_path=None):
        note("export")
        log.as_of.append(as_of)
        status_path.parent.mkdir(exist_ok=True)
        status_path.write_text(json.dumps({"feeds": log.feeds}), encoding="utf-8")

    def publish_site(status_path, site_dir, out_dir, site_bucket, distribution_id):
        note("publish")
        log.published = (status_path, out_dir, site_bucket, distribution_id)

    monkeypatch.setattr(cli, "collect", collect)
    monkeypatch.setattr(cli, "pull", pull)
    monkeypatch.setattr(cli, "run_dbt", run_dbt)
    # These two modules are only imported when needed, so stand-ins can take their place.
    export, publish = "data_monitor.export", "data_monitor.publish"
    monkeypatch.setitem(sys.modules, export, SimpleNamespace(export_status=export_status))
    monkeypatch.setitem(sys.modules, publish, SimpleNamespace(publish_site=publish_site))
    return log


ALL_STEPS = ["collect", "pull", "transform", "export", "publish"]


def test_run_does_all_steps_in_order(steps, workspace, monkeypatch):
    monkeypatch.setenv("DATA_MONITOR_SITE_BUCKET", "site-bucket")
    monkeypatch.setenv("DATA_MONITOR_DISTRIBUTION_ID", "E123")
    assert cli.main(["run"]) == 0
    assert steps.ran == ALL_STEPS
    assert steps.as_of[0] == steps.as_of[1]  # the page and the tables describe the same moment
    build = workspace.build
    assert steps.published == (build / "status.json", build / "site", "site-bucket", "E123")


@pytest.mark.parametrize("position, failing", list(enumerate(ALL_STEPS, start=1)))
def test_run_stops_at_the_first_failure_so_nothing_bad_is_published(
    steps, capsys, position, failing
):
    steps.failing = failing
    assert cli.main(["run"]) == 1
    assert steps.ran == ALL_STEPS[:position]
    assert capsys.readouterr().err == f"Error: {failing} went wrong\n"


def test_run_publishes_first_and_then_complains_about_its_own_problems(steps, capsys):
    """The page is still true, but somebody has to hear that the monitor is partly blind."""
    steps.left_out = ["raw/a.json was left out, because it cannot be used: nonsense"]
    steps.feeds = [
        {"name": "A", "status": "broken", "summary": "Half of it is gone"},
        {"name": "B", "status": "unknown", "summary": "The last hour we checked ended 9 hours ago"},
    ]
    assert cli.main(["run"]) == 1
    assert steps.ran == ALL_STEPS
    assert capsys.readouterr().err == (
        "Error: This run needs attention.\n"
        "- raw/a.json was left out, because it cannot be used: nonsense\n"
        "- B is unknown: The last hour we checked ended 9 hours ago.\n"
    )
