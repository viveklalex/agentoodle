"""A PDF on the web is read as a PDF, whatever the server calls it."""
import asyncio
from io import BytesIO

import httpx
import pytest

from agentoodle.tools.gateway import tool_gateway
from agentoodle.web import research, service


def made(text: str) -> bytes:
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    for part in text.split("|"):
        doc.new_page().insert_text((72, 72), part)
    out = BytesIO()
    doc.save(out)
    return out.getvalue()


@pytest.fixture
def site(monkeypatch):
    files = {}
    real = httpx.AsyncClient
    monkeypatch.setattr(service.httpx, "AsyncClient", lambda **k: real(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, content=files[r.url.path], headers={"content-type": "application/octet-stream"}) if r.url.path in files else httpx.Response(404))))
    return files


def test_its_text_is_read_and_its_pages_are_counted(site):
    site["/pdf/1"] = made("The big model reached 28.4 BLEU|It was trained on eight GPUs")
    got = asyncio.run(service.web_fetch("https://example.org/pdf/1"))
    assert got["ok"] and got["pages"] == 2 and "28.4 BLEU" in got["text"] and "eight GPUs" in got["text"] and "%PDF" not in got["text"]
    assert "eight GPUs" in asyncio.run(service.web_fetch("https://example.org/pdf/1", find="GPUs"))["text"]


def test_one_that_is_broken_or_only_pictures_is_said_to_be_so(site):
    site["/bad"], site["/scan"] = b"%PDF-1.5 nothing", made("")
    assert "could not be read" in asyncio.run(service.web_fetch("https://example.org/bad"))["error"]
    assert "only pictures" in asyncio.run(service.web_fetch("https://example.org/scan"))["note"]


def test_looked_at_in_the_browser_it_still_gives_its_text(site, monkeypatch):
    site["/pdf/1"] = made("28.4 BLEU")

    async def look(url):
        return {"ok": True, "url": url, "via": "browser", "title": "", "text": "", "saved_images": ["a.jpg"]}

    monkeypatch.setattr(research, "look", look)
    got = asyncio.run(tool_gateway._web({"action": "fetch", "url": "https://example.org/pdf/1", "look": True}))
    assert "28.4 BLEU" in got["text"] and got["saved_images"] == ["a.jpg"] and got["via"] == "pdf"
