"""Adapter MCP servers (Microsoft Graph, Discord, WhatsApp) and HTTP MCP auth, against local fake APIs."""
from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

pytest.importorskip("mcp")

CALLS: list[dict] = []


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):  # quiet
        pass

    def _send(self, code: int, body) -> None:
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _record(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n).decode() if n else ""
        u = urlparse(self.path)
        item = {"method": self.command, "path": u.path, "query": parse_qs(u.query), "auth": self.headers.get("Authorization"), "body": body}
        CALLS.append(item)
        return item

    def do_GET(self):
        r = self._record()
        p = r["path"]
        if p.endswith("/mailFolders/inbox/messages"):
            return self._send(200, {"value": [{"id": "m1", "subject": "Q4 numbers", "from": {"emailAddress": {"address": "cfo@example.com"}},
                                                "receivedDateTime": "2026-12-01T09:00:00Z", "bodyPreview": "See attached"}]})
        if p.endswith("/drive/root/children"):
            return self._send(200, {"value": [{"name": "Reports", "folder": {}}, {"name": "plan.csv", "file": {}, "size": 12}]})
        if p.endswith("/users/@me/guilds"):
            return self._send(200, [{"id": "g1", "name": "Data Team"}])
        if p.endswith("/channels/c1/messages"):
            return self._send(200, [{"id": "1", "author": {"username": "ana"}, "content": "pipeline is green", "timestamp": "t"}])
        if p.endswith("/PN1"):
            return self._send(200, {"display_phone_number": "+1 555 0100", "verified_name": "Acme"})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        r = self._record()
        p = r["path"]
        if p.endswith("/oauth2/v2.0/token") or p.endswith("/token"):
            return self._send(200, {"access_token": "minted-token", "expires_in": 3600})
        if p.endswith("/sendMail"):
            self.send_response(202); self.send_header("Content-Length", "0"); self.end_headers(); return
        if p.endswith("/channels/c1/messages"):
            return self._send(200, {"id": "99", "content": json.loads(r["body"])["content"]})
        if p.endswith("/PN1/messages"):
            return self._send(200, {"messages": [{"id": "wamid.1"}]})
        return self._send(404, {"error": "not found"})


@pytest.fixture(scope="module")
def fake():
    srv = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def _call(server, tool: str, args: dict):
    result = asyncio.run(server.call_tool(tool, args))
    content = result[0] if isinstance(result, tuple) else result
    return json.loads(content[0].text)


def test_msgraph_client_credentials_and_mail(fake, monkeypatch):
    from agentoodle.mcp_servers import adapters

    monkeypatch.setenv("GRAPH_BASE_URL", fake + "/v1.0")
    monkeypatch.setenv("MS_LOGIN_URL", fake)
    for k, v in {"MS_TENANT_ID": "t1", "MS_CLIENT_ID": "c1", "MS_CLIENT_SECRET": "s1", "MS_USER": "ops@example.com"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("MS_ACCESS_TOKEN", raising=False)
    CALLS.clear()
    server = adapters.build_msgraph()
    out = _call(server, "outlook_list_messages", {"top": 5})
    assert out["messages"][0]["subject"] == "Q4 numbers" and out["messages"][0]["from"] == "cfo@example.com"
    assert CALLS[0]["path"] == "/t1/oauth2/v2.0/token"
    assert CALLS[1]["path"] == "/v1.0/users/ops%40example.com/mailFolders/inbox/messages" or CALLS[1]["path"].endswith("/mailFolders/inbox/messages")
    assert CALLS[1]["auth"] == "Bearer minted-token"
    sent = _call(server, "outlook_send_mail", {"to": "a@example.com, b@example.com", "subject": "Hi", "body": "Text"})
    assert sent["ok"] is True
    body = json.loads(CALLS[-1]["body"])
    assert [r["emailAddress"]["address"] for r in body["message"]["toRecipients"]] == ["a@example.com", "b@example.com"]
    files = _call(server, "onedrive_list", {})
    assert {i["name"]: i["type"] for i in files["items"]} == {"Reports": "folder", "plan.csv": "file"}
    missing = _call(server, "outlook_read_message", {"message_id": "nope"})
    assert missing["ok"] is False and missing["status"] == 404


def test_discord_adapter(fake, monkeypatch):
    from agentoodle.mcp_servers import adapters

    monkeypatch.setenv("DISCORD_API_BASE", fake + "/api/v10")
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "bot-secret")
    CALLS.clear()
    server = adapters.build_discord()
    assert _call(server, "list_servers", {}) == [{"id": "g1", "name": "Data Team"}]
    assert CALLS[-1]["auth"] == "Bot bot-secret"
    assert _call(server, "read_messages", {"channel_id": "c1"})[0]["content"] == "pipeline is green"
    assert _call(server, "send_message", {"channel_id": "c1", "content": "x" * 2500})["content"] == "x" * 500          # what is over one message goes out in the next
    monkeypatch.delenv("DISCORD_BOT_TOKEN")
    assert _call(server, "list_servers", {})["ok"] is False


def test_whatsapp_adapter(fake, monkeypatch):
    from agentoodle.mcp_servers import adapters

    monkeypatch.setenv("WHATSAPP_API_BASE", fake + "/v21.0")
    monkeypatch.setenv("WHATSAPP_TOKEN", "wa")
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "PN1")
    CALLS.clear()
    server = adapters.build_whatsapp()
    out = _call(server, "send_text", {"to": "15550100", "body": "hello"})
    assert out["messages"][0]["id"] == "wamid.1"
    sent = json.loads(CALLS[-1]["body"])
    assert sent["type"] == "text" and sent["to"] == "15550100" and CALLS[-1]["auth"] == "Bearer wa"
    assert _call(server, "phone_number_info", {})["verified_name"] == "Acme"


def test_http_auth_headers(fake):
    from agentoodle.integrations.auth import AuthError, http_auth_headers

    assert asyncio.run(http_auth_headers({"auth": {"type": "bearer", "token_env": "T"}, "env": {"T": "abc"}})) == {"Authorization": "Bearer abc"}
    with pytest.raises(AuthError):
        asyncio.run(http_auth_headers({"auth": {"type": "bearer", "token_env": "T"}, "env": {}}))
    google = {"auth": {"type": "google_oauth", "token_url": fake + "/token"},
              "env": {"GOOGLE_CLIENT_ID": "id", "GOOGLE_CLIENT_SECRET": "s", "GOOGLE_REFRESH_TOKEN": "r"}}
    assert asyncio.run(http_auth_headers(google))["Authorization"] == "Bearer minted-token"
    assert asyncio.run(http_auth_headers({"auth": {"type": "google_oauth"}, "env": {"GOOGLE_ACCESS_TOKEN": "at"}}))["Authorization"] == "Bearer at"
    with pytest.raises(AuthError):
        asyncio.run(http_auth_headers({"auth": {"type": "google_oauth"}, "env": {}}))


def test_catalog_entries_are_consistent():
    from agentoodle.plugins.catalog import CATALOG, PLACEHOLDERS

    ids = [c["id"] for c in CATALOG]
    assert len(ids) == len(set(ids))
    for needed in ["google-gmail", "google-calendar", "google-drive", "google-docs", "google-sheets", "slack",
                   "microsoft-365", "discord", "whatsapp", "telegram"]:
        assert needed in ids
    gmail = next(c for c in CATALOG if c["id"] == "google-gmail")
    assert gmail["config"]["url"] == "https://gmailmcp.googleapis.com/mcp/v1" and gmail["implementation"] == "Official MCP"
    assert next(c for c in CATALOG if c["id"] == "slack")["config"]["url"] == "https://mcp.slack.com/mcp"
    assert all(p["placeholder"] for p in PLACEHOLDERS)
