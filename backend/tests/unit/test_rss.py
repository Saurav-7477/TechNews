"""RSS discovery against recorded/synthetic fixtures. No network."""

from datetime import date
from pathlib import Path

import httpx
import pytest

from hub.ingestion.http import ArxivClient
from hub.ingestion.ratelimit import LocalRateLimiter
from hub.ingestion.rss import (
    RssParseError,
    feed_url,
    fetch_feed,
    parse_rss,
    split_versioned_id,
)

FIXTURES = Path(__file__).parent.parent / "fixtures" / "arxiv"
SAMPLE = (FIXTURES / "rss_sample.xml").read_bytes()
EMPTY = (FIXTURES / "rss_empty.xml").read_bytes()
FOLLOWED = ("cs.LG", "cs.AI", "cs.CV", "cs.MA")


def by_id(feed):
    return {item.arxiv_id: item for item in feed.items}


def test_sample_feed_date_and_items():
    feed = parse_rss(SAMPLE)
    assert feed.announce_date == date(2026, 12, 14)  # as stated in US Eastern, not UTC
    assert [(i.arxiv_id, i.version, i.announce_type) for i in feed.items] == [
        ("2612.04101", 1, "new"),
        ("2612.04102", 1, "cross"),
        ("2609.01234", 3, "replace"),
        ("2511.09876", 2, "replace-cross"),
        ("cs/0112017", 2, "replace"),
    ]
    assert not feed.is_empty


def test_repeated_items_are_dropped_and_unreadable_items_counted():
    feed = parse_rss(SAMPLE)
    assert len(feed.items) == 5
    assert feed.skipped == 1


def test_item_fields():
    item = by_id(parse_rss(SAMPLE))["2612.04101"]
    assert item.title == "Sparse Mixture Routing for Long-Context Agents"  # whitespace folded
    assert item.abstract.startswith("We study routing")
    assert "Announce Type" not in item.abstract
    assert item.authors == ("Ada Example", "Grace Sample", "Alan Placeholder")
    assert item.categories == ("cs.LG", "cs.AI")
    assert item.license == "http://creativecommons.org/licenses/by/4.0/"
    assert item.doi is None and item.journal_ref is None


def test_optional_doi_and_journal_reference():
    item = by_id(parse_rss(SAMPLE))["2609.01234"]
    assert item.doi == "10.1234/example.2026.0042"
    assert item.journal_ref == "Journal of Imaginary Results 12 (2026) 1-20"


def test_followed_categories_skip_ones_we_do_not_follow():
    items = by_id(parse_rss(SAMPLE))
    assert items["2612.04102"].followed_categories(FOLLOWED) == ("cs.LG",)
    assert items["2609.01234"].followed_categories(FOLLOWED) == ("cs.MA",)
    assert items["2612.04101"].followed_categories(["cs.lg"]) == ("cs.LG",)


def test_empty_feed_recorded_from_arxiv():
    feed = parse_rss(EMPTY)
    assert feed.is_empty
    assert feed.skipped == 0
    assert feed.announce_date == date(2026, 12, 15)


def test_announce_type_falls_back_to_description():
    xml = """<rss version="2.0"><channel>
      <pubDate>Mon, 14 Dec 2026 00:00:00 -0500</pubDate>
      <item><title>T</title>
        <description>arXiv:2612.00001v4 Announce Type: replace
Abstract: Text.</description>
        <category>cs.LG</category></item>
    </channel></rss>"""
    (item,) = parse_rss(xml).items
    assert (item.arxiv_id, item.version, item.announce_type) == ("2612.00001", 4, "replace")
    assert item.abstract == "Text."


def test_unknown_announce_type_is_skipped():
    xml = """<rss version="2.0" xmlns:arxiv="http://arxiv.org/schemas/atom"><channel>
      <item><guid>oai:arXiv.org:2612.00001v1</guid>
        <arxiv:announce_type>withdrawn</arxiv:announce_type></item>
    </channel></rss>"""
    feed = parse_rss(xml)
    assert feed.items == ()
    assert feed.skipped == 1
    assert feed.announce_date is None


@pytest.mark.parametrize(
    "content",
    [b"not xml at all", b"<html><body>Service unavailable</body></html>"],
)
def test_unreadable_documents_raise(content):
    with pytest.raises(RssParseError):
        parse_rss(content)


def test_entity_expansion_is_refused():
    bomb = b"""<?xml version="1.0"?>
<!DOCTYPE rss [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">
<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;"><!ENTITY d "&c;&c;&c;&c;&c;&c;&c;&c;&c;&c;">
<!ENTITY e "&d;&d;&d;&d;&d;&d;&d;&d;&d;&d;"><!ENTITY f "&e;&e;&e;&e;&e;&e;&e;&e;&e;&e;">
<!ENTITY g "&f;&f;&f;&f;&f;&f;&f;&f;&f;&f;"><!ENTITY h "&g;&g;&g;&g;&g;&g;&g;&g;&g;&g;">]>
<rss version="2.0"><channel><title>&h;</title></channel></rss>"""
    with pytest.raises(RssParseError):
        parse_rss(bomb)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("oai:arXiv.org:2412.01234v2", ("2412.01234", 2)),
        ("2501.00001v10", ("2501.00001", 10)),
        ("oai:arXiv.org:math.GT/0309136v1", ("math.GT/0309136", 1)),
        ("oai:arXiv.org:hep-th/9901001v3", ("hep-th/9901001", 3)),
        ("2412.01234", None),
        ("", None),
    ],
)
def test_split_versioned_id(value, expected):
    assert split_versioned_id(value) == expected


def test_feed_url():
    assert feed_url(FOLLOWED) == "https://rss.arxiv.org/rss/cs.LG+cs.AI+cs.CV+cs.MA"
    with pytest.raises(ValueError):
        feed_url([" "])


# --- fetching -----------------------------------------------------------------------------


async def no_sleep(_seconds: float) -> None:
    return None


def client_for(handler) -> ArxivClient:
    return ArxivClient(
        LocalRateLimiter(0.0, sleep=no_sleep),
        "tests@example.org",
        transport=httpx.MockTransport(handler),
        sleep=no_sleep,
    )


async def test_fetch_feed_returns_parsed_feed_with_validators():
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, content=SAMPLE, headers={"ETag": '"abc"'})

    async with client_for(handler) as client:
        feed = await fetch_feed(client, FOLLOWED)
    assert feed is not None and len(feed.items) == 5
    assert feed.etag == '"abc"'
    assert feed.last_modified is None
    assert str(seen[0].url) == "https://rss.arxiv.org/rss/cs.LG+cs.AI+cs.CV+cs.MA"
    assert "If-None-Match" not in seen[0].headers


async def test_fetch_feed_conditional_request_not_modified():
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(304)

    async with client_for(handler) as client:
        feed = await fetch_feed(
            client, FOLLOWED, etag='"abc"', last_modified="Mon, 14 Dec 2026 05:30:12 GMT"
        )
    assert feed is None
    assert seen[0].headers["If-None-Match"] == '"abc"'
    assert seen[0].headers["If-Modified-Since"] == "Mon, 14 Dec 2026 05:30:12 GMT"
