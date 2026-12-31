"""Ways to hear about trouble without opening the page: a news feed and a badge for each feed."""

from datetime import timedelta
from xml.etree import ElementTree
from xml.sax.saxutils import escape

from data_monitor.config import PAGE_URL
from data_monitor.observation import format_time, parse_time

FEED_FILE = "feed.xml"
ENTRIES = 50

ATOM = "http://www.w3.org/2005/Atom"
# Names in the news feed must never change, even if the page moves to another address.
TAG = "tag:github.com,2026:DeepRajak/is-the-data-lying"

COLOURS = {"healthy": "#2f6b3a", "suspicious": "#8a5a00", "broken": "#b3261e", "unknown": "#555555"}
LETTER_WIDTH = 6.6  # close enough for 11 px Verdana, and textLength does the rest
PADDING = 7


def live_files(status: dict) -> dict[str, bytes]:
    """Every file made from the results, by its path on the website."""
    files = {FEED_FILE: news_feed(status)}
    for feed in status["feeds"]:
        files[f"badges/{feed['id']}.svg"] = badge(feed)
    return files


def news_feed(status: dict) -> bytes:
    """An Atom feed with one entry when an incident starts and one when it ends."""
    labels = {check["name"]: check["label"] for feed in status["feeds"] for check in feed["checks"]}
    entries = []
    for incident in status["incidents"]:
        name = incident["feed_name"]
        about = f"{TAG}/{incident['feed_id']}/{incident['started_at']}"
        failed = ", ".join(labels.get(check, check) for check in incident["failed_checks"])
        # It only counts as an incident once a second hour is broken.
        noticed = parse_time(incident["started_at"]) + timedelta(hours=2)
        entries.append(
            {
                "id": f"{about}/start",
                "title": f"{name} is broken",
                "updated": format_time(noticed),
                "content": f"Broken since {readable(incident['started_at'])}. Failed: {failed}.",
            }
        )
        if incident["ended_at"] and incident["end_is_known"]:
            entries.append(
                {
                    "id": f"{about}/end",
                    "title": f"{name} is no longer broken",
                    "updated": incident["ended_at"],
                    "content": f"It was broken from {readable(incident['started_at'])} "
                    f"to {readable(incident['ended_at'])}.",
                }
            )
    entries.sort(key=lambda entry: entry["updated"], reverse=True)

    root = ElementTree.Element("feed", xmlns=ATOM)
    newest = entries[0]["updated"] if entries else status["generated_at"]
    for tag, text in {
        "id": TAG,
        "title": "Is the Data Lying?",
        "subtitle": "When a public data feed breaks, and when it works again.",
        "updated": newest,
    }.items():
        ElementTree.SubElement(root, tag).text = text
    ElementTree.SubElement(root, "link", href=PAGE_URL)
    ElementTree.SubElement(root, "link", rel="self", href=PAGE_URL + FEED_FILE)
    author = ElementTree.SubElement(root, "author")
    ElementTree.SubElement(author, "name").text = "Is the Data Lying?"
    for entry in entries[:ENTRIES]:
        element = ElementTree.SubElement(root, "entry")
        for tag, text in entry.items():
            ElementTree.SubElement(element, tag).text = text
        ElementTree.SubElement(element, "link", href=PAGE_URL)
    return ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)


def badge(feed: dict) -> bytes:
    """A small picture with a feed's status, for a README.

    It says which hour it is about. A picture cannot notice that it has become old, so without the
    hour it would go on saying "healthy" if this monitor ever stopped.
    """
    left, right = feed["name"], feed["status"]
    if feed["last_hour"]:
        right += f" · {readable(feed['last_hour'])}"
    widths = [len(text) * LETTER_WIDTH for text in (left, right)]
    split = round(widths[0] + 2 * PADDING)
    total = round(split + widths[1] + 2 * PADDING)
    text = (
        '<text x="{x}" y="14" textLength="{width}" lengthAdjust="spacingAndGlyphs">{words}</text>'
    )
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{total}" height="20" role="img" '
        f'aria-label="{escape(left)}: {escape(right)}">'
        f'<rect width="{total}" height="20" rx="3" fill="#333"/>'
        f'<rect x="{split}" width="{total - split}" height="20" rx="3" '
        f'fill="{COLOURS[feed["status"]]}"/>'
        '<g fill="#fff" font-family="Verdana,Geneva,sans-serif" font-size="11">'
        + text.format(x=PADDING, width=round(widths[0]), words=escape(left))
        + text.format(x=split + PADDING, width=round(widths[1]), words=escape(right))
        + "</g></svg>"
    )
    return svg.encode("utf-8")


def readable(time: str) -> str:
    """A time such as 31 Dec 2026, 14:00 UTC."""
    when = parse_time(time)
    return f"{when.day} {when:%b %Y, %H:%M} UTC"
