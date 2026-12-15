"""arXiv API parsing and batching against a recorded response. No network."""

from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from hub.ingestion.api import ApiParseError, fetch_metadata, parse_api_feed
from hub.ingestion.enrich import announcements_from_feed
from hub.ingestion.http import ArxivClient
from hub.ingestion.ratelimit import LocalRateLimiter
from hub.ingestion.rss import RssFeed, RssItem
from hub.ingestion.store import IngestStats, NewVersion, normalize_name

FIXTURE = (Path(__file__).parent.parent / "fixtures" / "arxiv" / "api_id_list.xml").read_bytes()


def entries_by_id():
    entries, skipped = parse_api_feed(FIXTURE)
    assert skipped == 0
    return {e.arxiv_id: e for e in entries}


def test_recorded_response_fields():
    e = entries_by_id()["1706.03762"]
    assert e.version == 7
    assert e.title == "Attention Is All You Need"
    assert e.abstract.startswith("The dominant sequence transduction models")
    assert e.authors[0] == "Ashish Vaswani" and len(e.authors) == 8
    assert e.primary_category == "cs.CL"
    assert e.categories == ("cs.CL", "cs.LG")
    assert e.published_at == datetime(2017, 6, 12, 17, 57, 34, tzinfo=UTC)
    assert e.updated_at == datetime(2023, 8, 2, 0, 41, 18, tzinfo=UTC)
    assert e.comments == "15 pages, 5 figures"
    assert e.doi is None and e.journal_ref is None and e.license is None
    assert e.abs_url == "https://arxiv.org/abs/1706.03762"
    assert e.pdf_url() == "https://arxiv.org/pdf/1706.03762v7"
    assert e.pdf_url(1) == "https://arxiv.org/pdf/1706.03762v1"


def test_old_style_id_with_doi_and_journal_ref():
    e = entries_by_id()["hep-th/9711200"]
    assert e.version == 3
    assert e.doi == "10.1023/A:1026654312961"
    assert e.journal_ref == "Adv.Theor.Math.Phys.2:231-252,1998"
    assert e.abstract.startswith("We show")  # leading whitespace removed


def test_error_entries_are_skipped():
    xml = """<feed xmlns="http://www.w3.org/2005/Atom"><entry>
      <id>http://arxiv.org/api/errors#incorrect_id_format_for_foo</id>
      <title>Error</title><summary>incorrect id format for foo</summary></entry></feed>"""
    assert parse_api_feed(xml) == ([], 1)


@pytest.mark.parametrize("content", [b"<<<", b"<rss version='2.0'><channel/></rss>"])
def test_unreadable_responses_raise(content):
    with pytest.raises(ApiParseError):
        parse_api_feed(content)


async def no_sleep(_seconds: float) -> None:
    return None


async def test_fetch_metadata_batches_and_reports_missing():
    seen: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        query = parse_qs(request.url.query.decode())
        ids = query["id_list"][0].split(",")
        assert query["max_results"] == [str(len(ids))]
        seen.append(ids)
        return httpx.Response(200, content=FIXTURE)  # arXiv returns what exists, any order

    client = ArxivClient(
        LocalRateLimiter(0.0, sleep=no_sleep),
        "tests@example.org",
        transport=httpx.MockTransport(handler),
        sleep=no_sleep,
    )
    async with client:
        lookup = await fetch_metadata(
            client,
            ["1706.03762", "hep-th/9711200", "1706.99999", "1706.03762"],
            batch_size=2,
        )
    assert seen == [["1706.03762", "hep-th/9711200"], ["1706.99999"]]
    assert [e.arxiv_id for e in lookup.entries] == ["1706.03762", "hep-th/9711200"]
    assert lookup.missing == ("1706.99999",)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Aidan N. Gomez", "Aidan N Gomez"),
        ("Łukasz Kaiser", "łukasz kaiser"),
        ("José  García", "Jose Garcia"),
    ],
)
def test_normalize_name(a, b):
    assert normalize_name(a) == normalize_name(b)


def test_normalize_name_keeps_different_people_apart():
    assert normalize_name("Wei Zhang") != normalize_name("Wei Zhao")


def item(arxiv_id, categories, announce_type="new", version=1):
    return RssItem(arxiv_id, version, announce_type, "T", "A", (), tuple(categories))


def test_announcements_one_row_per_followed_category():
    feed = RssFeed(
        announce_date=date(2026, 12, 14),
        items=(
            item("2612.00001", ["cs.LG", "cs.AI", "stat.ML"]),
            item("2612.00002", ["math.OC", "cs.CV"], "replace-cross", 2),
            item("2612.00003", ["q-bio.NC"]),
        ),
    )
    rows = announcements_from_feed(feed, ["cs.LG", "cs.AI", "cs.CV"])
    assert [(r.arxiv_id, r.category, r.announce_type, r.version) for r in rows] == [
        ("2612.00001", "cs.LG", "new", 1),
        ("2612.00001", "cs.AI", "new", 1),
        ("2612.00002", "cs.CV", "replace-cross", 2),
        ("2612.00003", "q-bio.NC", "new", 1),  # unexpected, but kept under its own category
    ]
    assert {r.announce_date for r in rows} == {date(2026, 12, 14)}


def test_announcements_need_a_date():
    assert announcements_from_feed(RssFeed(None, ()), ["cs.LG"]) == []
    with pytest.raises(ValueError):
        announcements_from_feed(RssFeed(None, (item("2612.00001", ["cs.LG"]),)), ["cs.LG"])


def test_stats_merge_and_summary():
    a = IngestStats(papers_new=1, api_missing=["x"])
    b = IngestStats(papers_new=2, new_versions=[NewVersion(1, "2612.00001", 1, "u")])
    a.merge(b)
    assert a.papers_new == 3
    assert a.api_missing == ["x"]
    assert a.summary()["new_versions"] == 1


# --- backfill search ----------------------------------------------------------------------


def test_submitted_query():
    from hub.ingestion.api import submitted_query

    assert submitted_query(["cs.LG", "cs.AI"], date(2026, 11, 3)) == (
        "(cat:cs.LG OR cat:cs.AI) AND submittedDate:[202611030000 TO 202611032359]"
    )


def test_parse_api_page_total():
    from hub.ingestion.api import parse_api_page

    assert parse_api_page(FIXTURE).total == 2


async def test_search_pages_until_total():
    from support.atom import atom_entry, atom_page

    from hub.ingestion.api import search_submitted

    ids = [f"2611.{n:05d}" for n in range(5)]
    starts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        query = parse_qs(request.url.query.decode())
        start, size = int(query["start"][0]), int(query["max_results"][0])
        starts.append(query["start"][0])
        assert query["sortBy"] == ["submittedDate"]
        assert "submittedDate:[202611030000 TO 202611032359]" in query["search_query"][0]
        return httpx.Response(
            200, content=atom_page([atom_entry(i) for i in ids[start : start + size]], 5)
        )

    client = ArxivClient(
        LocalRateLimiter(0.0, sleep=no_sleep),
        "tests@example.org",
        transport=httpx.MockTransport(handler),
        sleep=no_sleep,
    )
    async with client:
        result = await search_submitted(client, ["cs.LG"], date(2026, 11, 3), page_size=2)
    assert starts == ["0", "2", "4"]
    assert [e.arxiv_id for e in result.entries] == ids
    assert (result.total, result.skipped) == (5, 0)


async def test_search_stops_on_an_empty_page():
    from support.atom import atom_entry, atom_page

    from hub.ingestion.api import search_submitted

    pages = [atom_page([atom_entry("2611.00001")], 3), atom_page([], 3)]
    client = ArxivClient(
        LocalRateLimiter(0.0, sleep=no_sleep),
        "tests@example.org",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=pages.pop(0))),
        sleep=no_sleep,
    )
    async with client:
        result = await search_submitted(client, ["cs.LG"], date(2026, 11, 3), page_size=1)
    assert len(result.entries) == 1 and result.total == 3  # the run will be marked partial
