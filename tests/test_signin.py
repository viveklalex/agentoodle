"""One-click sign-in, against an app that runs here: its sign-in, its tools, the gentle copy, and signing out."""
import asyncio
import base64
import hashlib
import json
from datetime import datetime, timezone
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import select

pytest.importorskip("mcp")

from agentoodle.db import SessionLocal
from agentoodle.hitl import controller
from agentoodle.integrations import signin
from agentoodle.integrations.mcp_bridge import mcp_bridge
from agentoodle.integrations.platform import apps, service
from agentoodle.models import Agent, IntegrationConnection, IntegrationCredential, IntegrationItem, PlatformSetting, PluginInstall
from agentoodle.overseer.chat import _records

HOME = "http://localhost:8001"
RO, RW, OUT = {"readOnlyHint": True}, {"readOnlyHint": False, "openWorldHint": False, "destructiveHint": False}, {"readOnlyHint": False, "openWorldHint": True, "destructiveHint": False}
TOOLS = [("list_labels", RO), ("newest_letters", RO), ("write_draft", RW), ("post_letter", OUT), ("no_word_about_itself", None)]
LETTERS = [{"id": f"L{i}", "parts": [{"head": f"Letter {i}", "preview": f"text {i}", "from": f"p{i}@x.test", "at": f"2026-12-2{i}T09:00:00Z"}]} for i in range(3)]


class App(BaseHTTPRequestHandler):
    log_message = lambda self, *a: None  # noqa: E731

    def _say(self, code, body=None, **headers):
        raw = json.dumps(body).encode() if body is not None else b""
        self.send_response(code)
        for k, v in {"Content-Type": "application/json", "Content-Length": str(len(raw)), **headers}.items():
            self.send_header(k.replace("_", "-"), v)
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        s, at = self.server, f"http://127.0.0.1:{self.server.server_port}"
        if self.path == "/about":
            return self._say(200, {"resource": s.names or f"{at}/mcp", "authorization_servers": [at], "scopes_supported": ["read", "write"]})
        if self.path == "/.well-known/oauth-authorization-server":
            return self._say(200, {"issuer": at, "authorization_endpoint": f"{at}/allow", "token_endpoint": f"{at}/token", "revocation_endpoint": f"{at}/revoke",
                                   "code_challenge_methods_supported": ["S256"], "token_endpoint_auth_methods_supported": ["none"], "authorization_response_iss_parameter_supported": True,
                                   "scopes_supported": ["read", "write", "offline_access"], **({"registration_endpoint": f"{at}/register"} if s.registers else {})})
        self._say(405 if self.path == "/mcp" else 404)

    do_DELETE = lambda self: self._say(200, {})  # noqa: E731

    def do_POST(self):
        s = self.server
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        if self.path == "/register":
            s.registered.append(json.loads(raw))
            return self._say(201, {"client_id": "agentoodle-1"})
        if self.path == "/revoke":
            s.revoked.append(parse_qs(raw)["token"][0])
            s.good = None
            return self._say(200, {})
        if self.path == "/token":
            form = {k: v[0] for k, v in parse_qs(raw).items()}
            s.forms.append(form)
            if form["grant_type"] == "authorization_code":
                proof = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
                if form["code"] != "the-code" or proof != s.challenge:
                    return self._say(400, {"error": "invalid_grant"})
            elif form["refresh_token"] != s.renews:          # each renewal works once
                return self._say(400, {"error": "invalid_grant"})
            s.n += 1
            s.good, s.renews = f"access-{s.n}", f"renew-{s.n}"
            who = base64.urlsafe_b64encode(json.dumps({"email": "me@x.test"}).encode()).decode().rstrip("=")
            return self._say(200, {"access_token": s.good, "refresh_token": s.renews, "expires_in": 3600, "id_token": f"h.{who}.s"})
        if s.busy:
            return self._say(429, {})
        if self.headers.get("Authorization") != f"Bearer {s.good}":
            return self._say(401, {}, WWW_Authenticate=f'Bearer resource_metadata="http://127.0.0.1:{s.server_port}/about"')
        ask = json.loads(raw)
        if "id" not in ask:
            return self._say(202)
        if ask["method"] == "initialize":
            out = {"protocolVersion": ask["params"]["protocolVersion"], "capabilities": {"tools": {}}, "serverInfo": {"name": "letters", "version": "1"}}
        elif ask["method"] == "tools/list":
            out = {"tools": [{"name": n, "description": n, "inputSchema": {"type": "object", "properties": {"size": {"type": "integer"}}}, **({"annotations": a} if a else {})} for n, a in TOOLS]}
        else:
            s.calls.append(ask["params"])
            found = {"letters": LETTERS} if ask["params"]["name"] == "newest_letters" else {"labels": []}
            out = {"content": [{"type": "text", "text": json.dumps(found)}]}
        self._say(200, {"jsonrpc": "2.0", "id": ask["id"], "result": out})


class Model:
    """Picks as the decision model would, and keeps what it was shown."""
    def __init__(self):
        self.shown = []

    async def chat(self, messages, **k):
        self.shown.append(messages[-1]["content"])
        props = k["response_format"]["properties"]
        if "entry" in props:                                # each tool judged by itself
            tool = messages[-1]["content"].split("TOOL: ")[1].split(":")[0]
            return {"content": json.dumps({"entry": tool, "many": True})}
        if "What a person finds" in messages[0]["content"]:
            return {"content": json.dumps({p.split(": ")[0]: "content" if "newest_letters" in p else "around" for p in messages[-1]["content"].split("\n\n")})}
        if "size" in props:
            return {"content": json.dumps({"size": True})}
        return {"content": json.dumps({"id": "id", "title": "parts[].head", "text": "parts[].preview", "who": "parts[].from", "time": "parts[].at"})}


@pytest.fixture
def app(monkeypatch):
    from cryptography.fernet import Fernet

    from agentoodle.config import get_settings

    monkeypatch.setattr(get_settings(), "data_source_encryption_key", Fernet.generate_key().decode())
    s = ThreadingHTTPServer(("127.0.0.1", 0), App)
    s.registers, s.names, s.busy, s.n, s.good, s.renews, s.challenge = True, None, False, 0, None, None, None
    s.registered, s.forms, s.calls, s.revoked = [], [], [], []
    threading.Thread(target=s.serve_forever, daemon=True).start()
    s.app = {"id": f"letters-{s.server_port}", "name": f"letters{s.server_port}", "title": "Letters", "url": f"http://127.0.0.1:{s.server_port}/mcp"}
    s.issuer = f"http://127.0.0.1:{s.server_port}"
    yield s
    s.shutdown()
    with SessionLocal() as db:
        for conn in db.scalars(select(IntegrationConnection).where(IntegrationConnection.provider == s.app["id"])):
            for plugin in db.scalars(select(PluginInstall).where(PluginInstall.name == conn.namespace)):
                db.delete(plugin)
            conn.status = "disconnected"
        if row := db.get(PlatformSetting, signin.KEYS):
            db.delete(row)
        db.commit()


async def allow(db, app, **back):
    begun = await signin.start(db, app.app, HOME)
    ask = {k: v[0] for k, v in parse_qs(urlsplit(begun["open"]).query).items()}
    app.challenge = ask["code_challenge"]
    return ask, begun["state"], await signin.finish(db, begun["state"], back.get("code", "the-code"), back.get("iss", app.issuer), back.get("refused", ""))


def with_app(work):
    """The connection of the bridge has to end in the same loop it was opened in."""
    async def run():
        with SessionLocal() as db:
            try:
                return await work(db)
            finally:
                for name in [n for n in mcp_bridge.servers if n.startswith("letters")]:
                    await mcp_bridge.delete_server(name)
                    mcp_bridge.installed.pop(name, None)
    return asyncio.run(run())


def test_one_click_connects_copies_and_signs_out(app):
    async def work(db):
        ask, state, how = await allow(db, app)
        assert how["status"] == "connected" and ask["redirect_uri"] == HOME + signin.CALLBACK and ask["scope"] == "read write offline_access"
        assert app.registered[0]["redirect_uris"] == [HOME + signin.CALLBACK]
        assert (await signin.finish(db, state, "the-code", app.issuer))["status"] == "failed"        # good for one use
        conn = service.get_connection(db, how["namespace"])
        assert conn.account == {"email": "me@x.test"}
        kept = db.scalar(select(IntegrationCredential.secret_enc).where(IntegrationCredential.connection_id == conn.id))
        assert "access-1" not in kept and "access-1" not in json.dumps(service.connection_out(db, conn), default=str)

        t = {n: f"mcp__{conn.namespace}__{n}" for n, _ in TOOLS}
        main = db.scalar(select(Agent).where(Agent.name == "Main Orchestrator"))
        if main:
            assert t["newest_letters"] in main.allowed_tools and not {t["post_letter"], t["write_draft"]} & set(main.allowed_tools)
        assert [controller.is_high_risk(t[n]) for n, _ in TOOLS] == [False, False, True, True, True]
        controller_mode = {n: None for n in t}
        db.merge(PlatformSetting(key=controller.RISK_SETTING_KEY, value={"high_risk": "supervised"}))
        db.flush()
        for n in t:
            controller_mode[n] = controller.effective_tool_policy(db, None, t[n], {})[0]
        assert controller_mode == {"list_labels": "never", "newest_letters": "never", "write_draft": "supervised", "post_letter": "always", "no_word_about_itself": "always"}
        db.rollback()
        from agentoodle import taint
        assert taint.is_untrusted_source(t["newest_letters"])

        model = Model()
        assert (await apps.sync(db, conn, client=model))["stored"] == 3
        assert not any("Letter 1" in s or "p1@x" in s for s in model.shown)                          # field names only
        items = list(db.scalars(select(IntegrationItem).where(IntegrationItem.connection_id == conn.id).order_by(IntegrationItem.external_id)))
        assert (items[1].text, items[1].author, items[1].occurred_at.day) == ("Letter 1\ntext 1", "p1@x.test", 21)
        asked = len(model.shown)
        assert (await apps.sync(db, conn, client=model))["stored"] == 0 and len(model.shown) == asked  # learned once
        assert {c["name"] for c in app.calls} == {"newest_letters"} and app.calls[0]["arguments"] == {"size": 25}

        assert not apps.only_read(db, t["write_draft"])
        conn.config = {**conn.config, "only_read": True}                                             # the owner's switch: looking goes on, changing ends
        db.commit()
        assert apps.only_read(db, t["write_draft"]) and apps.only_read(db, t["no_word_about_itself"]) and not apps.only_read(db, t["newest_letters"])
        told = _records(db, "which account is connected?")[0]                                        # the Overseer said it had no access (2026-12-23)
        assert conn.name in told and "agents may only read" in told and "Letter 1" in told
        conn.status = "paused"
        db.commit()
        assert "Letter 1" not in apps.overview(db)                                                   # not looked at: nothing of it goes to the model
        conn.status = "connected"

        # read from the wrong list before (drafts, 2026-12-23): the right one replaces the copies, and only what came after connecting is new
        conn.config = {**conn.config, "reads": {"tool": t["list_labels"], "arguments": {}, "fields": {"id": "id", "title": "id"}}}
        conn.account, conn.created_at = {"email": "p2@x.test"}, datetime(2026, 12, 21, 12, tzinfo=timezone.utc)
        db.add(IntegrationItem(connection_id=conn.id, namespace=conn.namespace, external_id="draft", item_type="entry", text="a draft"))
        db.commit()
        said = await apps.sync(db, conn, client=model)
        assert said.get("stored") == 3, said
        items = {i.external_id: i for i in db.scalars(select(IntegrationItem).where(IntegrationItem.connection_id == conn.id))}
        assert set(items) == {"L0", "L1", "L2"} and [apps._utc(items[n].created_at) > apps._utc(conn.created_at) for n in ("L0", "L1", "L2")] == [False, False, True]
        assert [items[n].direction for n in ("L0", "L1", "L2")] == ["in", "in", "out"]               # the owner's own letter is no news to them

        app.good = "something else"                                                                  # the app no longer takes the token
        assert (await apps.sync(db, conn, client=model))["ok"] and app.forms[-1]["refresh_token"] == "renew-1"
        assert await asyncio.to_thread(signin.access_token, conn.id) == "access-2"
        assert await apps.disconnected(db, conn) and app.revoked == ["renew-2"]
        assert not apps.app_tools(conn)
    with_app(work)


def test_a_busy_app_is_left_alone_for_longer_each_time(app):
    async def work(db):
        _, _, how = await allow(db, app)
        conn = service.get_connection(db, how["namespace"])
        conn.config = {**conn.config, "reads": {"way": apps.READS, "tool": "gone", "arguments": {}, "fields": {}}}
        waits = []
        for _ in range(3):
            assert not (await apps.sync(db, conn, actor_type="user"))["ok"]
            waits.append((apps.when(conn.config["pause_until"]).timestamp() - time.time()) / apps.EVERY)
        assert [round(w) for w in waits] == [2, 4, 8]
        calls = service.sync_state(db, conn).runs
        assert "pausing" in (await apps.sync(db, conn))["note"] and service.sync_state(db, conn).runs == calls
    with_app(work)


def test_a_sign_in_that_ended_says_what_to_do(app):
    async def work(db):
        _, _, how = await allow(db, app)
        conn = service.get_connection(db, how["namespace"])
        app.good = app.renews = "ended"
        with pytest.raises(signin.SignInError, match="Sign in again"):
            await asyncio.to_thread(signin.access_token, conn.id, "access-1")
        db.refresh(conn)
        assert conn.status == "error" and "Sign in again" in conn.last_error
    with_app(work)


@pytest.mark.parametrize("back,why", [({"refused": "access_denied"}, "did not allow"), ({"iss": "https://evil.test"}, "another sign-in page"),
                                      ({"iss": ""}, "another sign-in page"), ({"code": "stolen"}, "did not hand out")])
def test_what_is_not_right_connects_nothing(app, back, why):
    async def work(db):
        _, state, how = await allow(db, app, **back)
        assert how["status"] == "failed" and why in how["why"] and signin.ended(state) == how
        assert db.scalar(select(IntegrationConnection).where(IntegrationConnection.provider == app.app["id"])) is None
    with_app(work)


def test_a_maker_that_wants_a_key_first(app):
    app.registers = False

    async def work(db):
        need = (await signin.start(db, app.app, HOME))["needs_key"]
        assert need["issuer"] == app.issuer and need["redirect"].startswith(HOME)
        signin._keep_key(db, app.issuer, signin.owners_key(json.dumps({"installed": {"client_id": "mine", "client_secret": "third-test-value"}})))
        assert "third-test-value" not in json.dumps(db.get(PlatformSetting, signin.KEYS).value)
        ask, _, how = await allow(db, app)
        assert ask["client_id"] == "mine" and how["status"] == "connected" and app.forms[0]["client_secret"] == "third-test-value"
        assert "needs_key" in await signin.start(db, app.app, HOME, new_key=True)      # it belonged to another account there
        signin._keep_key(db, app.issuer, signin.owners_key("", "other", "fourth-test-value"))
        assert signin.key_for(db, app.issuer)["client_id"] == "other"
        app.good = "something else"                                                    # what is connected already goes on with its own key
        assert await asyncio.to_thread(signin.access_token, service.get_connection(db, how["namespace"]).id, "access-1") == "access-2" and app.forms[-1]["client_id"] == "mine"
        shown = signin.owners_keys(db)
        assert [k["issuer"] for k in shown] == [app.issuer] and "fourth-test-value" not in json.dumps(shown)
        assert signin.forget_key(db, app.issuer) and not signin.forget_key(db, app.issuer) and signin.owners_keys(db) == []
        assert "needs_key" in await signin.start(db, app.app, HOME)                    # Connect asks for a new one
        assert signin.secret_of(db, service.get_connection(db, how["namespace"]).id)[1]["key"]["client_id"] == "mine"
    with_app(work)


def test_addresses_that_are_not_used(app):
    with SessionLocal() as db:
        for home, wrong in (("http://192.168.1.5:8001", {}), (HOME, {"url": "http://shop.test/mcp"})):
            with pytest.raises(signin.SignInError):
                asyncio.run(signin.start(db, {**app.app, **wrong}, home))
        app.names = "https://elsewhere.test/mcp"
        with pytest.raises(signin.SignInError, match="another site"):
            asyncio.run(signin.start(db, app.app, HOME))


def test_records_are_found_whatever_they_are_called():
    assert apps.entries({"content": ['{"a": {"b": [{"x": 1}, {"x": 2}]}, "n": 3}']}) == [{"x": 1}, {"x": 2}]
    assert apps.entries({"content": ["# a page"]}) == [] and apps.entries({"content": ["{}"]}) == []
    assert apps.fields({"m": [{"s": "old"}, {"s": "new"}], "l": ["a", "b"], "e": ""}) == {"m[].s": "new", "l": "a, b"}
    assert apps.when("Wed, 23 Dec 2026 10:00:00 +0000") == apps.when("2026-12-23T10:00:00Z") == apps.when(1798020000) == apps.when("1798020000000")
    assert apps.when("Letter 1") is None
