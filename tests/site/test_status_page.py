"""Checks on the status page that need no browser.

Most guard rules that fail silently: a browser simply drops what the security policy forbids,
so the page would look slightly wrong and no test of the logic would notice.
"""

import json
import re
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]
SITE = ROOT / "site"
SAMPLE = json.loads((ROOT / "tests/fixtures/status.sample.json").read_text(encoding="utf-8"))


class Page(HTMLParser):
    """Collects each tag with its attributes, and any code written directly in the page."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.inline_code = ""
        self.feed(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, dict(attrs)))

    def handle_data(self, data: str) -> None:
        if self.tags and self.tags[-1][0] in ("script", "style"):
            self.inline_code += data.strip()

    def meta(self, key: str) -> str:
        """The content of the one meta tag with this name, property or http-equiv."""
        [content] = [
            attrs["content"]
            for tag, attrs in self.tags
            if tag == "meta" and key in (attrs.get(k) for k in ("name", "property", "http-equiv"))
        ]
        return content or ""


@pytest.fixture(scope="module")
def page() -> Page:
    return Page((SITE / "index.html").read_text(encoding="utf-8"))


def test_sample_matches_the_schema():
    schema = json.loads((ROOT / "schemas/status.schema.json").read_text(encoding="utf-8"))
    errors = [error.message for error in Draft202012Validator(schema).iter_errors(SAMPLE)]
    assert errors == []


def test_sample_covers_the_states_worth_previewing():
    statuses = Counter(feed["status"] for feed in SAMPLE["feeds"])
    assert {"healthy", "broken", "unknown"} <= statuses.keys()
    assert {k: v for k, v in SAMPLE["totals"].items() if v} == statuses


def test_sample_data_stays_out_of_the_published_folder():
    published = sorted(path.relative_to(SITE).as_posix() for path in SITE.rglob("*"))
    assert not [name for name in published if name.endswith(".json") or name.startswith("data")]


def test_policy_allows_only_our_own_files(page):
    policy = page.meta("Content-Security-Policy")
    assert policy.startswith("default-src 'none'")
    sources = {word for rule in policy.split(";") for word in rule.split()[1:]}
    assert sources == {"'none'", "'self'"}


def test_nothing_in_the_page_is_blocked_by_its_own_policy(page):
    assert page.inline_code == ""
    blocked = [(t, a) for t, attrs in page.tags for a in attrs if a == "style" or a[:2] == "on"]
    assert blocked == []


def test_every_file_the_page_loads_exists_beside_it(page):
    loaded = [
        attrs.get("src") or attrs.get("href")
        for tag, attrs in page.tags
        if tag in ("script", "link", "img") and attrs.get("rel") not in ("canonical", "alternate")
    ]
    assert {"app.js", "logic.js", "styles.css"} <= set(loaded)
    assert [name for name in loaded if not (SITE / name).is_file()] == []


@pytest.mark.parametrize("script", sorted(SITE.glob("*.js")), ids=lambda path: path.name)
def test_scripts_never_turn_text_into_markup(script):
    text = script.read_text(encoding="utf-8")
    risky = (
        r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|DOMParser|\beval\(|new Function"
    )
    assert re.findall(risky, text) == []


def test_source_link_stays_hidden_until_an_address_is_filled_in(page):
    address = page.meta("source-url")
    assert address == "" or address.startswith("https://")
    [holder] = [attrs for _, attrs in page.tags if attrs.get("id") == "source"]
    assert "hidden" in holder


def test_every_link_inside_the_page_leads_somewhere(page):
    ids = [attrs["id"] for _, attrs in page.tags if "id" in attrs]
    links = [attrs["href"][1:] for tag, attrs in page.tags if tag == "a" and "href" in attrs]
    inside = {target for target in links if "#" + target in {a.get("href") for _, a in page.tags}}
    assert len(ids) == len(set(ids))
    assert inside <= set(ids)
    # The menu has exactly one link for each screen
    screens = {attrs["id"] for _, attrs in page.tags if attrs.get("class") == "view"}
    assert screens and inside == screens | {"main"}


@pytest.mark.parametrize("key", ["description", "og:description", "og:title"])
def test_preview_text_makes_no_live_claims(page, key):
    # Search engines and chat apps keep this text for weeks, so a finding in it would go stale.
    text = page.meta(key)
    assert text
    assert not re.search(r"\d", text)
