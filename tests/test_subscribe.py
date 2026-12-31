"""Tests for the news feed and the badges."""

from xml.etree import ElementTree

from data_monitor.config import PAGE_URL, SITE_DIR
from data_monitor.subscribe import badge, live_files, news_feed

ATOM = {"a": "http://www.w3.org/2005/Atom"}


def incident(**changes) -> dict:
    return {
        "feed_id": "usgs",
        "feed_name": "USGS <quakes>",
        "started_at": "2026-12-31T06:00:00Z",
        "ended_at": None,
        "end_is_known": True,
        "failed_checks": ["volume"],
    } | changes


def status(*incidents: dict) -> dict:
    checks = [{"name": "volume", "label": "Normal amount"}]
    last = "2026-12-31T06:00:00Z"
    feed = {"id": "usgs", "name": "A & B", "status": "broken", "last_hour": last, "checks": checks}
    return {
        "generated_at": "2026-12-31T12:17:00Z",
        "feeds": [feed],
        "incidents": list(incidents),
    }


def entries(*incidents: dict) -> list[tuple[str, str, str]]:
    root = ElementTree.fromstring(news_feed(status(*incidents)))
    return [
        tuple(entry.findtext(f"a:{name}", namespaces=ATOM) for name in ("id", "title", "updated"))
        for entry in root.findall("a:entry", ATOM)
    ]


def test_an_incident_is_news_when_it_starts_and_again_when_it_ends():
    [open_one] = entries(incident())
    assert open_one[1:] == ("USGS <quakes> is broken", "2026-12-31T08:00:00Z")

    ended, started = entries(incident(ended_at="2026-12-31T11:00:00Z"))
    assert started == open_one  # the same entry as before, so nobody is told twice
    assert ended[1:] == ("USGS <quakes> is no longer broken", "2026-12-31T11:00:00Z")
    assert ended[0] != started[0]


def test_losing_track_of_an_incident_is_not_announced_as_its_end():
    assert len(entries(incident(ended_at="2026-12-31T11:00:00Z", end_is_known=False))) == 1


def test_without_incidents_the_feed_is_empty_but_valid():
    root = ElementTree.fromstring(news_feed(status()))
    assert root.findtext("a:updated", namespaces=ATOM) == "2026-12-31T12:17:00Z"
    assert root.findall("a:entry", ATOM) == []


def test_a_badge_says_which_hour_it_is_about():
    feed = status()["feeds"][0]
    root = ElementTree.fromstring(badge(feed))
    assert root.get("aria-label") == "A & B: broken · 31 Dec 2026, 06:00 UTC"
    never = ElementTree.fromstring(badge(feed | {"status": "unknown", "last_hour": None}))
    assert never.get("aria-label") == "A & B: unknown"


def test_the_page_links_to_these_files_and_knows_its_own_address():
    page = (SITE_DIR / "index.html").read_text(encoding="utf-8")
    assert set(live_files(status())) == {"feed.xml", "badges/usgs.svg"}
    assert 'href="feed.xml"' in page
    assert f'<link rel="canonical" href="{PAGE_URL}">' in page
    assert f'content="{PAGE_URL}share.png"' in page
    assert (SITE_DIR / "share.png").is_file()
