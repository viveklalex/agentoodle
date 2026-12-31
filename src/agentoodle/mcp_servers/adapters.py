"""Agentoodle adapter MCP servers for apps without an official MCP server (official MCP Python SDK, stdio).

    python -m agentoodle.mcp_servers.adapters --provider msgraph    # Outlook mail, Calendar, OneDrive, Teams
    python -m agentoodle.mcp_servers.adapters --provider discord    # Discord bot
    python -m agentoodle.mcp_servers.adapters --provider whatsapp   # WhatsApp Business Cloud API

Each adapter calls the vendor's official REST API with credentials passed in the environment by Agentoodle
(decrypted from the plugin's encrypted secrets, never written to disk). Base URLs can be overridden
(``GRAPH_BASE_URL``, ``DISCORD_API_BASE``, ``WHATSAPP_API_BASE``) – used by the test suite with local fakes.
Write actions (send mail, post message …) still pass through Agentoodle's tool gateway, so HITL approval
policies apply to them like to every other tool.
"""
from __future__ import annotations

import argparse
import json
import os
import time
from typing import Any
from urllib.parse import quote

import httpx

from agentoodle.messages import parts

ONLY_READS = {"readOnlyHint": True}          # said to whoever connects, so that what is new can be looked at without asking
TIMEOUT = 30


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _all_of_it(text: str, most: int, send: Any) -> Any:
    """Send a long text whole, in several messages. It used to be cut off at what one message takes, and nobody was told."""
    said = None
    for part in parts(text, most):
        said = send(part)
        if isinstance(said, dict) and said.get("ok") is False:
            break
    return said


def _result(resp: httpx.Response) -> Any:
    if resp.status_code >= 400:
        return {"ok": False, "status": resp.status_code, "error": resp.text[:500]}
    if not resp.content:
        return {"ok": True, "status": resp.status_code}
    try:
        return resp.json()
    except ValueError:
        return {"ok": True, "text": resp.text}


# ------------------------------------------------------------------ Microsoft Graph
class Graph:
    def __init__(self) -> None:
        self.base = _env("GRAPH_BASE_URL", "https://graph.microsoft.com/v1.0").rstrip("/")
        self.login = _env("MS_LOGIN_URL", "https://login.microsoftonline.com").rstrip("/")
        self.user = _env("MS_USER")  # UPN/id; required with app-only (client credentials) tokens
        self._token: tuple[str, float] | None = None

    def token(self) -> str:
        if _env("MS_ACCESS_TOKEN"):
            return _env("MS_ACCESS_TOKEN")
        if self._token and self._token[1] > time.time() + 60:
            return self._token[0]
        tenant, cid, secret = _env("MS_TENANT_ID"), _env("MS_CLIENT_ID"), _env("MS_CLIENT_SECRET")
        if not (tenant and cid and secret):
            raise RuntimeError("Set MS_ACCESS_TOKEN, or MS_TENANT_ID + MS_CLIENT_ID + MS_CLIENT_SECRET (+ MS_USER)")
        resp = httpx.post(f"{self.login}/{tenant}/oauth2/v2.0/token", timeout=TIMEOUT,
                          data={"client_id": cid, "client_secret": secret, "grant_type": "client_credentials",
                                "scope": "https://graph.microsoft.com/.default"})
        if resp.status_code != 200:
            raise RuntimeError(f"Microsoft token request failed ({resp.status_code}): {resp.text[:200]}")
        data = resp.json()
        self._token = (data["access_token"], time.time() + float(data.get("expires_in") or 3000))
        return self._token[0]

    @property
    def me(self) -> str:
        return f"/users/{quote(self.user)}" if self.user else "/me"

    def call(self, method: str, path: str, **kw: Any) -> Any:
        try:
            headers = {**kw.pop("headers", {}), "Authorization": f"Bearer {self.token()}"}
            resp = httpx.request(method, self.base + path, timeout=TIMEOUT, headers=headers, **kw)
        except Exception as exc:  # network/auth errors come back to the agent as data
            return {"ok": False, "error": str(exc)}
        return _result(resp)


def _slim_messages(data: Any) -> Any:
    if not isinstance(data, dict) or "value" not in data:
        return data
    return {"messages": [{
        "id": m.get("id"), "subject": m.get("subject"), "from": ((m.get("from") or {}).get("emailAddress") or {}).get("address"),
        "received": m.get("receivedDateTime"), "preview": m.get("bodyPreview"), "web_link": m.get("webLink"),
    } for m in data["value"]]}


def build_msgraph():
    from mcp.server.fastmcp import FastMCP

    g = Graph()
    server = FastMCP("msgraph")

    @server.tool(annotations=ONLY_READS)
    def outlook_list_messages(folder: str = "inbox", top: int = 10, search: str = "") -> str:
        """List recent Outlook mail in a folder (inbox, sentitems, drafts …). Optional full-text search."""
        params: dict[str, Any] = {"$top": max(1, min(int(top), 50)),
                                  "$select": "id,subject,from,receivedDateTime,bodyPreview,webLink"}
        if search:
            params["$search"] = f'"{search}"'
        return _dump(_slim_messages(g.call("GET", f"{g.me}/mailFolders/{quote(folder)}/messages", params=params)))

    @server.tool(annotations=ONLY_READS)
    def outlook_read_message(message_id: str) -> str:
        """Read one Outlook message (subject, sender, recipients, text body)."""
        data = g.call("GET", f"{g.me}/messages/{quote(message_id)}", headers={"Prefer": 'outlook.body-content-type="text"'})
        if isinstance(data, dict) and "body" in data:
            data = {"id": data.get("id"), "subject": data.get("subject"),
                    "from": ((data.get("from") or {}).get("emailAddress") or {}).get("address"),
                    "to": [r["emailAddress"]["address"] for r in data.get("toRecipients") or []],
                    "received": data.get("receivedDateTime"), "body": (data["body"].get("content") or "")}
        return _dump(data)

    @server.tool()
    def outlook_send_mail(to: str, subject: str, body: str, cc: str = "") -> str:
        """Send an email from the connected Outlook mailbox. `to`/`cc` are comma-separated addresses."""
        rcpt = lambda s: [{"emailAddress": {"address": a.strip()}} for a in s.split(",") if a.strip()]
        msg = {"subject": subject, "body": {"contentType": "Text", "content": body}, "toRecipients": rcpt(to)}
        if cc:
            msg["ccRecipients"] = rcpt(cc)
        return _dump(g.call("POST", f"{g.me}/sendMail", json={"message": msg, "saveToSentItems": True}))

    @server.tool(annotations=ONLY_READS)
    def calendar_list_events(start: str, end: str, top: int = 20) -> str:
        """List calendar events between two ISO date-times (e.g. 2026-12-01T00:00:00 and 2026-12-08T00:00:00)."""
        data = g.call("GET", f"{g.me}/calendarView", params={"startDateTime": start, "endDateTime": end,
                                                          "$top": max(1, min(int(top), 100)),
                                                          "$select": "id,subject,start,end,location,organizer,webLink"})
        if isinstance(data, dict) and "value" in data:
            data = {"events": [{"id": e.get("id"), "subject": e.get("subject"), "start": (e.get("start") or {}).get("dateTime"),
                                "end": (e.get("end") or {}).get("dateTime"), "location": (e.get("location") or {}).get("displayName"),
                                "web_link": e.get("webLink")} for e in data["value"]]}
        return _dump(data)

    @server.tool()
    def calendar_create_event(subject: str, start: str, end: str, attendees: str = "", body: str = "",
                              time_zone: str = "UTC") -> str:
        """Create a calendar event. start/end are ISO date-times; attendees comma-separated emails."""
        event = {"subject": subject, "body": {"contentType": "Text", "content": body},
                 "start": {"dateTime": start, "timeZone": time_zone}, "end": {"dateTime": end, "timeZone": time_zone},
                 "attendees": [{"emailAddress": {"address": a.strip()}, "type": "required"} for a in attendees.split(",") if a.strip()]}
        return _dump(g.call("POST", f"{g.me}/events", json=event))

    @server.tool(annotations=ONLY_READS)
    def onedrive_list(path: str = "") -> str:
        """List files in a OneDrive folder ('' = root, or e.g. 'Reports/2026')."""
        p = path.strip("/")
        url = f"{g.me}/drive/root/children" if not p else f"{g.me}/drive/root:/{quote(p)}:/children"
        data = g.call("GET", url, params={"$select": "id,name,size,folder,file,lastModifiedDateTime,webUrl"})
        if isinstance(data, dict) and "value" in data:
            data = {"items": [{"name": i.get("name"), "type": "folder" if "folder" in i else "file", "size": i.get("size"),
                               "modified": i.get("lastModifiedDateTime"), "web_url": i.get("webUrl")} for i in data["value"]]}
        return _dump(data)

    @server.tool(annotations=ONLY_READS)
    def onedrive_read_text(path: str) -> str:
        """Download a text-like file (txt, csv, md, json …) from OneDrive and return its content (truncated)."""
        try:
            resp = httpx.get(f"{g.base}{g.me}/drive/root:/{quote(path.strip('/'))}:/content", timeout=TIMEOUT,
                             headers={"Authorization": f"Bearer {g.token()}"}, follow_redirects=True)
        except Exception as exc:
            return _dump({"ok": False, "error": str(exc)})
        if resp.status_code >= 400:
            return _dump({"ok": False, "status": resp.status_code, "error": resp.text[:300]})
        return _dump({"ok": True, "path": path, "content": resp.text})

    @server.tool(annotations=ONLY_READS)
    def teams_list_channels() -> str:
        """List the Teams the account belongs to and their channels (ids needed to post)."""
        teams = g.call("GET", f"{g.me}/joinedTeams")
        if not isinstance(teams, dict) or "value" not in teams:
            return _dump(teams)
        out = []
        for t in teams["value"][:20]:
            ch = g.call("GET", f"/teams/{t['id']}/channels")
            out.append({"team_id": t["id"], "team": t.get("displayName"),
                        "channels": [{"id": c["id"], "name": c.get("displayName")} for c in (ch.get("value") or [])] if isinstance(ch, dict) else ch})
        return _dump({"teams": out})

    @server.tool()
    def teams_send_message(team_id: str, channel_id: str, text: str) -> str:
        """Post a message to a Teams channel."""
        return _dump(g.call("POST", f"/teams/{quote(team_id)}/channels/{quote(channel_id)}/messages",
                            json={"body": {"contentType": "text", "content": text}}))

    return server


# ------------------------------------------------------------------ Discord
def build_discord():
    from mcp.server.fastmcp import FastMCP

    base = _env("DISCORD_API_BASE", "https://discord.com/api/v10").rstrip("/")
    server = FastMCP("discord")

    def call(method: str, path: str, **kw: Any) -> Any:
        token = _env("DISCORD_BOT_TOKEN")
        if not token:
            return {"ok": False, "error": "DISCORD_BOT_TOKEN is not set"}
        try:
            resp = httpx.request(method, base + path, timeout=TIMEOUT, headers={
                "Authorization": f"Bot {token}", "User-Agent": "DiscordBot (agentoodle, 1.0)"}, **kw)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return _result(resp)

    @server.tool(annotations=ONLY_READS)
    def list_servers() -> str:
        """List the Discord servers (guilds) the bot is a member of."""
        data = call("GET", "/users/@me/guilds")
        return _dump([{"id": g.get("id"), "name": g.get("name")} for g in data] if isinstance(data, list) else data)

    @server.tool(annotations=ONLY_READS)
    def list_channels(server_id: str) -> str:
        """List text channels of a Discord server."""
        data = call("GET", f"/guilds/{quote(server_id)}/channels")
        return _dump([{"id": c.get("id"), "name": c.get("name"), "type": c.get("type")} for c in data if c.get("type") in (0, 5)]
                     if isinstance(data, list) else data)

    @server.tool(annotations=ONLY_READS)
    def read_messages(channel_id: str, limit: int = 25) -> str:
        """Read the latest messages in a Discord channel (needs the Message Content intent for full text)."""
        data = call("GET", f"/channels/{quote(channel_id)}/messages", params={"limit": max(1, min(int(limit), 100))})
        return _dump([{"id": m.get("id"), "author": (m.get("author") or {}).get("username"), "content": m.get("content"),
                       "timestamp": m.get("timestamp")} for m in data] if isinstance(data, list) else data)

    @server.tool()
    def send_message(channel_id: str, content: str) -> str:
        """Send a message to a Discord channel."""
        return _dump(_all_of_it(content, 2000, lambda part: call("POST", f"/channels/{quote(channel_id)}/messages", json={"content": part})))

    return server


# ------------------------------------------------------------------ WhatsApp Business (Cloud API)
def build_whatsapp():
    from mcp.server.fastmcp import FastMCP

    base = _env("WHATSAPP_API_BASE", "https://graph.facebook.com/v21.0").rstrip("/")
    server = FastMCP("whatsapp")

    def call(method: str, path: str, **kw: Any) -> Any:
        token, phone = _env("WHATSAPP_TOKEN"), _env("WHATSAPP_PHONE_NUMBER_ID")
        if not (token and phone):
            return {"ok": False, "error": "WHATSAPP_TOKEN and WHATSAPP_PHONE_NUMBER_ID are required"}
        try:
            resp = httpx.request(method, f"{base}/{phone}{path}", timeout=TIMEOUT,
                                 headers={"Authorization": f"Bearer {token}"}, **kw)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return _result(resp)

    @server.tool()
    def send_text(to: str, body: str) -> str:
        """Send a WhatsApp text message to a phone number in international format (e.g. 15551234567).
        Free-form text only works within 24h of the user's last message; otherwise use send_template."""
        return _dump(_all_of_it(body, 4096, lambda part: call("POST", "/messages", json={"messaging_product": "whatsapp", "to": to, "type": "text", "text": {"body": part}})))

    @server.tool()
    def send_template(to: str, template: str, language: str = "en_US") -> str:
        """Send an approved WhatsApp message template (required to start a conversation)."""
        return _dump(call("POST", "/messages", json={"messaging_product": "whatsapp", "to": to, "type": "template",
                                                      "template": {"name": template, "language": {"code": language}}}))

    @server.tool(annotations=ONLY_READS)
    def phone_number_info() -> str:
        """Show the connected WhatsApp Business phone number (display number, verified name, quality)."""
        return _dump(call("GET", "", params={"fields": "display_phone_number,verified_name,quality_rating"}))

    return server


BUILDERS = {"msgraph": build_msgraph, "discord": build_discord, "whatsapp": build_whatsapp}


def main() -> None:
    parser = argparse.ArgumentParser(description="Agentoodle adapter MCP servers")
    parser.add_argument("--provider", required=True, choices=sorted(BUILDERS))
    args = parser.parse_args()
    from agentoodle.mcp_servers import own_input

    own_input.keep()
    BUILDERS[args.provider]().run("stdio")


if __name__ == "__main__":
    main()
