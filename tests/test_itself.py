"""The platform as a tool of its own agents (src/agentoodle/itself.py)."""
import asyncio

import pytest
from fastapi.testclient import TestClient

from agentoodle import itself
from agentoodle.db import PlatformSession
from agentoodle.main import app


@pytest.fixture
def client():
    from agentoodle.services.agents import seed_default_agents

    with PlatformSession() as db:
        seed_default_agents(db)
        db.commit()
    return TestClient(app)


@pytest.fixture
def there(client, monkeypatch):
    async def request(method, path, query=None, body=None):
        got = client.request(method, path, params=query, json=body)
        return got.status_code, got.json() if got.content else None
    monkeypatch.setattr(itself, "_request", request)
    monkeypatch.setattr(itself, "_kept", (0.0, {}))
    return asyncio.run(itself.operations())


def test_what_decides_over_safety_is_not_reachable(there):
    names = " ".join(there)
    for word in ("approvals", "/access", "hitl", "vault", "signin", "/kill", "grants", "registry", "owner", "risk", "permissions", "ticket"):
        assert word not in names, word
    assert not any(itself.BUILT.search(n) and not n.startswith("GET") and not itself.deletes(n) for n in there)        # how it is built changes only with the person's yes
    assert "GET /api/v1/jobs" in there and "PUT /api/v1/voice/people/{who}" in there and "POST /api/v1/leaders/{task_id}/talk" in there


def test_it_reads_and_changes_what_a_page_reads_and_changes(there):
    assert asyncio.run(itself.do("GET /api/v1/voice", {}))["result"]["me"]["name"] == "Overseer"
    got = asyncio.run(itself.do("put /api/v1/voice/people/{who}", {"who": "overseer", "name": "Nova"}))
    assert got["ok"] and got["result"]["name"] == "Nova"
    assert "needs who" in asyncio.run(itself.do("PUT /api/v1/voice/people/{who}", {"name": "x"}))["error"]
    assert not asyncio.run(itself.do("PUT /api/v1/voice/people/{who}", {"who": "../approvals", "name": "x"}))["ok"]
    assert not asyncio.run(itself.do("POST /api/v1/approvals/{request_id}/approve", {"request_id": "1"}))["ok"]


def test_a_find_tells_what_an_operation_needs(there, monkeypatch):
    found = asyncio.run(itself.find("change the voice of an agent"))
    one = next(o for o in found if o["name"] == "PUT /api/v1/voice/people/{who}")
    assert one["in_path"] == ["who"] and "tone" in one["body"]["properties"]


def test_every_page_it_can_open_is_a_page(there):
    import re
    from pathlib import Path

    html = (Path(itself.__file__).parent / "static" / "index.html").read_text(encoding="utf-8")
    assert set(itself.PAGES) <= set(re.findall(r'data-page="([\w-]+)"', html))
    assert itself.address(job="abc") == "#/jobs?open=run:abc" and itself.address("nowhere") == "#/home"


def test_only_what_deletes_waits():
    assert itself.deletes("delete /api/v1/x") and not itself.deletes("PUT /api/v1/x")


def test_the_platform_speaks_mcp(client):
    asked = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    with client:                                               # the server behind it lives as long as the platform
        got = client.post("/mcp/", json=asked, headers={"Accept": "application/json, text/event-stream"})
    assert got.status_code == 200 and {"platform_open", "platform_find", "platform_do", "memory_recall"} <= {t["name"] for t in got.json()["result"]["tools"]}
