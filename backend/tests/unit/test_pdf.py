"""PDF download against a fake arXiv. No network; files go to pytest's tmp_path."""

import hashlib
from pathlib import PurePosixPath

import httpx
import pytest

from hub.ingestion.http import ArxivClient, ArxivNotFoundError
from hub.ingestion.pdf import (
    PdfError,
    download_pdf,
    pdf_download_url,
    relative_pdf_path,
)
from hub.ingestion.ratelimit import LocalRateLimiter

PDF = b"%PDF-1.7\n" + b"x" * 200_000 + b"\n%%EOF\n"
URL = "https://export.arxiv.org/pdf/2412.01234v2"


async def no_sleep(_seconds: float) -> None:
    return None


def client_for(*responses: httpx.Response) -> ArxivClient:
    replies = list(responses)
    return ArxivClient(
        LocalRateLimiter(0.0, sleep=no_sleep),
        "tests@example.org",
        transport=httpx.MockTransport(lambda request: replies.pop(0)),
        sleep=no_sleep,
        max_attempts=1,
    )


def leftovers(directory):
    return sorted(p.name for p in directory.iterdir()) if directory.exists() else []


@pytest.mark.parametrize(
    ("arxiv_id", "version", "expected"),
    [
        ("2412.01234", 2, "pdfs/2412/2412.01234v2.pdf"),
        ("0704.0001", 1, "pdfs/0704/0704.0001v1.pdf"),
        ("hep-th/9711200", 3, "pdfs/9711/hep-th_9711200v3.pdf"),
        ("math.GT/0309136", 1, "pdfs/0309/math.GT_0309136v1.pdf"),
    ],
)
def test_relative_pdf_path(arxiv_id, version, expected):
    assert relative_pdf_path(arxiv_id, version) == PurePosixPath(expected)


def test_download_url_uses_the_export_mirror():
    assert pdf_download_url("hep-th/9711200", 3) == "https://export.arxiv.org/pdf/hep-th/9711200v3"


async def test_download_stores_file_and_hash(tmp_path):
    dest = tmp_path / "pdfs" / "2412" / "2412.01234v2.pdf"
    async with client_for(httpx.Response(200, content=PDF)) as client:
        stored = await download_pdf(client, URL, dest)
    assert dest.read_bytes() == PDF
    assert stored.sha256 == hashlib.sha256(PDF).hexdigest()
    assert stored.bytes == len(PDF)
    assert leftovers(dest.parent) == ["2412.01234v2.pdf"]  # no temp file left behind


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, html="<html>PDF is being generated, try later</html>"),
        httpx.Response(200, content=b"%PD"),  # truncated
        httpx.Response(200, content=b""),
    ],
)
async def test_non_pdf_is_rejected_and_nothing_is_kept(tmp_path, response):
    dest = tmp_path / "pdfs" / "x.pdf"
    async with client_for(response) as client:
        with pytest.raises(PdfError):
            await download_pdf(client, URL, dest)
    assert leftovers(dest.parent) == []


async def test_size_limit(tmp_path):
    dest = tmp_path / "x.pdf"
    async with client_for(httpx.Response(200, content=PDF)) as client:
        with pytest.raises(PdfError, match="larger than"):
            await download_pdf(client, URL, dest, max_bytes=1000)
    assert leftovers(tmp_path) == []


async def test_existing_file_survives_a_failed_redownload(tmp_path):
    dest = tmp_path / "x.pdf"
    dest.write_bytes(PDF)
    async with client_for(httpx.Response(404)) as client:
        with pytest.raises(ArxivNotFoundError):
            await download_pdf(client, URL, dest)
    assert dest.read_bytes() == PDF
    assert leftovers(tmp_path) == ["x.pdf"]
