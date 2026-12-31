"""The data-monitor command."""

import argparse
import sys
from collections.abc import Iterable
from datetime import datetime

from data_monitor.collect import DEFAULT_HOURS, NOT_STORED, STORED, collect
from data_monitor.config import (
    BASELINES_PATH,
    BUILD_DIR,
    SITE_DIR,
    MonitorError,
    Settings,
    contracts_by_feed,
    load_contracts,
    load_settings,
)
from data_monitor.feeds import FEEDS
from data_monitor.http import make_client
from data_monitor.observation import utc_now
from data_monitor.pull import DEFAULT_DAYS, feeds_without_baseline, pull
from data_monitor.reference import measure_baselines, measure_gharchive_history
from data_monitor.storage import open_storage
from data_monitor.transform import run_dbt


def main(argv: list[str] | None = None) -> int:
    """Run one command. Returns the exit code: 0 for success, 1 for an error we can explain."""
    args = build_parser().parse_args(argv)
    # Show every line as it happens, also when the output goes to a log file.
    sys.stdout.reconfigure(line_buffering=True)
    try:
        run_command(args, load_settings())
    except MonitorError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Describe every command and its options."""
    parser = argparse.ArgumentParser(
        prog="data-monitor", description="Check public data feeds and publish what was found."
    )
    commands = parser.add_subparsers(dest="command", required=True)

    command = commands.add_parser("collect", help="check the feeds and store the results")
    command.add_argument("--feed", choices=FEEDS, help="check only this feed")
    command.add_argument(
        "--hours", type=positive_int, default=DEFAULT_HOURS, help="how many recent hours to check"
    )
    command.add_argument(
        "--backfill", action="store_true", help="fill in past hours for every feed, also USGS"
    )

    command = commands.add_parser("pull", help="copy recent results to the build folder")
    command.add_argument("--days", type=positive_int, default=DEFAULT_DAYS)

    commands.add_parser("transform", help="build and test the tables with dbt")
    commands.add_parser("export", help="write and validate status.json")
    commands.add_parser("publish", help="assemble the page, and upload it if a bucket is set")
    commands.add_parser("run", help="all five steps in order, stopping at the first failure")

    command = commands.add_parser("reference", help="measure the committed reference data again")
    choices = command.add_subparsers(dest="what", required=True)
    choice = choices.add_parser("baselines", help="the usual amount of data for each feed")
    choice.add_argument("--feed", choices=FEEDS, help="only this feed; the others keep theirs")
    choices.add_parser("gharchive-history", help="one archive hour a week over the past year")
    return parser


def positive_int(text: str) -> int:
    """Read a whole number above zero from the command line."""
    number = int(text)
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return number


def run_command(args: argparse.Namespace, settings: Settings) -> None:
    """Every step raises if it fails, so in "run" a bad batch never reaches the later steps."""
    match args.command:
        case "collect":
            collect_step(settings, chosen_feeds(args), args.hours, args.backfill)
        case "pull":
            pull_step(settings, args.days)
        case "transform":
            run_dbt(BUILD_DIR, as_of=utc_now())
        case "export":
            export_step(as_of=utc_now())
        case "publish":
            publish_step(settings)
        case "run":
            print("Step 1 of 5: collect")
            collect_step(settings)
            print("Step 2 of 5: pull")
            pull_step(settings)
            as_of = utc_now()  # one moment for both steps, so the page agrees with the tables
            print("Step 3 of 5: transform")
            run_dbt(BUILD_DIR, as_of)
            print("Step 4 of 5: export")
            export_step(as_of)
            print("Step 5 of 5: publish")
            publish_step(settings)
        case "reference" if args.what == "baselines":
            baselines_step(settings, chosen_feeds(args))
        case "reference":
            with make_client(settings.contact) as client:
                measure_gharchive_history(client, contracts_by_feed()["gharchive"])


def chosen_feeds(args: argparse.Namespace) -> list[str]:
    """The feed given with --feed, or else all of them."""
    return [args.feed] if args.feed else list(FEEDS)


def collect_step(
    settings: Settings,
    feed_ids: Iterable[str] = FEEDS,
    hours: int = DEFAULT_HOURS,
    backfill: bool = False,
) -> None:
    """Step 1: check the feeds and store what was measured."""
    storage = open_storage(settings.storage)
    feed_ids = judgeable_feeds(permitted_feeds(feed_ids, settings))
    with make_client(settings.contact) as client:
        outcomes = collect(
            storage, client, contracts_by_feed(), feed_ids=feed_ids, hours=hours, backfill=backfill
        )
    # A stored failure of a feed is a success for us. Failing to store anything is not.
    if outcomes[NOT_STORED] and not outcomes[STORED]:
        raise MonitorError(f"Nothing could be stored in {storage}.")


def permitted_feeds(feed_ids: Iterable[str], settings: Settings) -> list[str]:
    """Leave out the feeds whose rules for automated clients we cannot meet.

    Calling them anyway gets us refused, and the page would then call a healthy feed broken.
    Without a new observation it says "unknown" instead, which is the truth.
    """
    permitted = []
    for feed_id in feed_ids:
        if FEEDS[feed_id].NEEDS_CONTACT and not settings.contact:
            print(
                f"{feed_id:<10} NOT CHECKED: its owner requires contact details. "
                "Set DATA_MONITOR_CONTACT to a web page about this project."
            )
        else:
            permitted.append(feed_id)
    if not permitted:
        raise MonitorError("There is no feed left to check.")
    return permitted


def judgeable_feeds(feed_ids: list[str]) -> list[str]:
    """Leave out the feeds without a baseline.

    Their amount of data cannot be judged, so a nearly empty feed would be shown as healthy.
    """
    without = feeds_without_baseline(load_contracts(), BASELINES_PATH)
    judgeable = [feed_id for feed_id in feed_ids if feed_id not in without]
    for feed_id in feed_ids:
        if feed_id in without:
            print(
                f"{feed_id:<10} NOT CHECKED: its usual amount of data is not known yet. "
                f"Run 'data-monitor reference baselines --feed {feed_id}' once."
            )
    if not judgeable:
        raise MonitorError("There is no feed left to check.")
    return judgeable


def pull_step(settings: Settings, days: int = DEFAULT_DAYS) -> None:
    """Step 2: copy the recent measurements to the build folder."""
    pull(open_storage(settings.storage), BUILD_DIR, utc_now(), days)


def export_step(as_of: datetime) -> None:
    """Step 4: write status.json from the tables. (Step 3, transform, is run_dbt itself.)"""
    from data_monitor.export import export_status

    export_status(
        db_path=BUILD_DIR / "monitor.duckdb", status_path=BUILD_DIR / "status.json", as_of=as_of
    )


def publish_step(settings: Settings) -> None:
    """Step 5: assemble the page and, if a bucket is set, upload it."""
    from data_monitor.publish import publish_site

    publish_site(
        status_path=BUILD_DIR / "status.json",
        site_dir=SITE_DIR,
        out_dir=BUILD_DIR / "site",
        site_bucket=settings.site_bucket,
        distribution_id=settings.distribution_id,
    )


def baselines_step(settings: Settings, feed_ids: Iterable[str]) -> None:
    """Measure the usual amount of data for the given feeds."""
    feed_ids = permitted_feeds(feed_ids, settings)
    with make_client(settings.contact) as client:
        measure_baselines(client, contracts_by_feed(), feed_ids)


if __name__ == "__main__":
    sys.exit(main())
