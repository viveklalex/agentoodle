"""Every connected app is looked at, whatever its shape: one list, channels in servers, a stretch of time, several lists, or still empty (2026-12-23)."""
import asyncio
import json
from datetime import timedelta

import pytest
from sqlalchemy import delete, select

from agentoodle.db import SessionLocal
from agentoodle.integrations.mcp_bridge import mcp_bridge
from agentoodle.integrations.platform import apps
from agentoodle.llm import judge
from agentoodle.evomind.storage import EvoNamespace
from agentoodle.models import IntegrationConnection, IntegrationItem, PluginInstall
from agentoodle.overseer import watch
from agentoodle.plugins import service as plugins
from agentoodle.timeutil import now

NAME = "teamroom"
TIME = "%Y-%m-%dT%H:%M:%SZ"


def text(name, **more):
    return {name: {"type": "string", "description": f"the {name}", **more}}


class App:
    """rooms lie in houses, notes in rooms; meetings want a stretch of time and refuse a time without its zone."""
    def __init__(self):
        self.meeting, self.empty, self.calls = now() + timedelta(days=2), False, []
        self.tools = {"list_houses": ({}, []), "list_rooms": (text("house_id"), ["house_id"]), "read_notes": (text("room_id"), ["room_id"]),
                      "list_meetings": ({**text("start"), **text("end")}, ["start", "end"]), "open_note": (text("note_id"), ["note_id"]), "list_drafts": ({}, [])}

    def say(self, tool, a):
        if tool == "list_houses":
            return [{"name": "Data", "id": "h1"}, {"name": "Home", "id": "h2"}]
        if tool == "list_rooms":
            return [{"name": f"room of {a['house_id']}", "id": a["house_id"] + "r"}] if a["house_id"] in {"h1", "h2"} else None
        if tool == "read_notes":
            if a["room_id"] not in {"h1r", "h2r"}:
                return None
            return [] if self.empty else [{"id": "1", "by": "ann", "words": f"note in {a['room_id']}", "at": (now() - timedelta(hours=1)).strftime(TIME)}]
        if tool == "list_meetings":
            if not (a["start"].endswith("Z") and a["start"] < a["end"]):
                return None
            return [] if self.empty else [{"id": "1", "words": "Interview", "by": "bob", "at": self.meeting.strftime(TIME)}]
        raise AssertionError(f"{tool} must not be called")

    async def call(self, name, args):
        tool = name.split("__")[-1]
        self.calls.append((tool, args))
        got = self.say(tool, args)
        return {"ok": True, "content": [json.dumps(got if got is not None else {"ok": False, "error": "unknown"})]}


class Model:
    async def chat(self, messages, **k):
        system, user = messages[0]["content"], messages[-1]["content"]
        props = k["response_format"]["properties"]
        if "entry" in props:
            raise AssertionError("all tools are asked about at once")
        if "0" in props and "entry" in props["0"].get("properties", {}):
            tools = {line.split(": ")[0]: line.split(": ")[1] for line in user.splitlines()[1:] if line.split(": ")[0] in props}
            return {"content": json.dumps({n: {"entry": t.split("_")[1].rstrip("s"), "many": not t.startswith("open")} for n, t in tools.items()})}
        if "What a person finds" in system:
            kind = {"house": "place", "room": "place", "note": "content", "meeting": "content", "draft": "unfinished"}
            return {"content": json.dumps({p.split(": ")[0]: kind[p.split(": ")[1]] for p in user.split("\n\n")})}
        if "p0" in props:
            wanted = system.split('must be given "')[1].split("_id")[0]
            return {"content": json.dumps({line[2:4]: f"list_{wanted}s" in line for line in user.splitlines() if line.startswith("- p")})}
        if "id" in props:
            return {"content": json.dumps({"id": "id", "title": "words", "text": "words", "who": "by", "time": "at"})}
        return {"content": json.dumps({n: {"looked_up": n.endswith("_id"), "start": n == "start", "end": n == "end"} for n in props})}


@pytest.fixture
def room(monkeypatch):
    from cryptography.fernet import Fernet

    from agentoodle.config import get_settings

    monkeypatch.setattr(get_settings(), "data_source_encryption_key", Fernet.generate_key().decode())
    app = App()
    for tool, (takes, needs) in app.tools.items():
        monkeypatch.setitem(mcp_bridge.external_tools, f"mcp__{NAME}__{tool}", {"server": NAME, "remote_name": tool, "hints": {"account": True, "reads": True}, "schema": {
            "type": "function", "function": {"name": tool, "description": tool, "parameters": {"type": "object", "properties": takes, "required": needs}}}})
    monkeypatch.setattr(mcp_bridge, "call", app.call)
    judge._known.clear()
    with SessionLocal() as db:
        db.add(PluginInstall(name=NAME, title="Team Room", source="custom", config={"transport": "stdio", "command": "x"}, secret_env=plugins.encrypt_env({"KEY": "k"})))
        db.commit()
        yield db, app
        for table, name in ((IntegrationItem, IntegrationItem.namespace), (EvoNamespace, EvoNamespace.name), (IntegrationConnection, IntegrationConnection.namespace), (PluginInstall, PluginInstall.name)):
            db.execute(delete(table).where(name == NAME))
        db.commit()


def test_an_app_with_a_key_is_looked_at_like_one_with_a_sign_in(room):
    db, app = room
    conn = next(c for c in apps.adopt(db) if c.namespace == NAME)
    assert apps.is_app(conn) and conn.mode == "sync" and watch.is_watched(conn) and not apps.adopt(db)
    assert plugins.installed_server_configs(db)[NAME]["account"] is True                 # what changes something there is asked for

    said = asyncio.run(apps.sync(db, conn, client=Model()))
    assert said["ok"] and said["stored"] == 3, said                                      # a note of each room and the meeting, although all are called "1"
    items = {i.external_id: i for i in db.scalars(select(IntegrationItem).where(IntegrationItem.connection_id == conn.id))}
    assert sorted(i.text for i in items.values()) == ["Interview", "note in h1r", "note in h2r"]
    plans = [conn.config["reads"], *conn.config["reads"]["more"]]
    meetings = next(p for p in plans if p["tool"].endswith("meetings"))
    assert meetings["arguments"]["start"]["$day"] < 0 < meetings["arguments"]["end"]["$day"]     # kept as a distance from today, not as a date
    assert asyncio.run(apps.sync(db, conn, actor_type="user", client=None))["stored"] == 0       # known now: no model is asked

    first = {k: v for k, v in conn.config["reads"].items() if k != "more"}               # learned in an older way: its other list is found, nothing is copied anew
    conn.config = {**conn.config, "reads": {**first, "way": 1}}
    db.commit()
    before = set(items)
    asyncio.run(apps.sync(db, conn, actor_type="user", client=Model()))
    assert conn.config["reads"]["tool"] == first["tool"] and conn.config["reads"]["more"] and before == {
        i.external_id for i in db.scalars(select(IntegrationItem).where(IntegrationItem.connection_id == conn.id))}
    app.meeting += timedelta(hours=3)                                                    # same words, another time
    asyncio.run(apps.sync(db, conn, actor_type="user"))
    moved = [i for i in items.values() if db.refresh(i) or (i.raw or {}).get("was")]
    assert [i.text for i in moved] == ["Interview"] and "moved, it was" in watch._about(conn, moved[0])


def test_an_empty_app_is_not_taken_for_one_that_cannot_be_read(room):
    db, app = room
    conn, app.empty = next(c for c in apps.adopt(db) if c.namespace == NAME), True
    assert "nothing in this app yet" in asyncio.run(apps.sync(db, conn, client=Model()))["note"]
    app.empty = False
    conn.config = {**conn.config, "reads": {**conn.config["reads"], "again": (now() - timedelta(minutes=1)).isoformat()}}
    db.commit()
    assert asyncio.run(apps.sync(db, conn, client=Model()))["stored"] == 3


# ---------------------------------------------------------------- a list ordered by the beginning of a conversation hides the reply of today
class Mails:
    """Lists conversations by their first message, two on a page; `find` takes "from:YYYY/MM/DD"."""
    def __init__(self, hides=False):
        self.hides, self.calls = hides, []
        ago = lambda **k: (now() - timedelta(**k)).strftime(TIME)  # noqa: E731
        self.talks = [[("n1", ago(hours=1), "new one")], [("n2", ago(hours=5), "another")], [("m1", ago(days=9), "question"), ("m2", ago(hours=2), "the reply")]]

    async def call(self, name, args):
        self.calls.append(args)
        talks, first = self.talks, int(args.get("page") or 0)
        if day := str(args.get("find") or "").removeprefix("from:").replace("/", "-"):
            talks = [t for t in talks if t[-1][1][:10] >= day and not (self.hides and t[-1][0] == "n2")]
        shown = [{"mails": [{"id": i, "at": at, "words": w, "by": "ann"} for i, at, w in t]} for t in talks[first:first + 2]]
        return {"ok": True, "content": [json.dumps({"talks": shown, **({"nextPage": str(first + 2)} if len(talks) > first + 2 else {})})]}


class Says:
    def __init__(self):
        self.asked = 0

    async def chat(self, messages, **k):
        self.asked += 1
        day = messages[0]["content"].split("everything since ")[1][:10]
        return {"content": json.dumps({"param": "find", "value": f"from:{day.replace('-', '/')}"})}


def look(room, monkeypatch, hides):
    db, _ = room
    box, model, tool = Mails(hides), Says(), f"mcp__{NAME}__list_talks"
    monkeypatch.setitem(mcp_bridge.external_tools, tool, {"server": NAME, "remote_name": "list_talks", "hints": {"account": True, "reads": True}, "schema": {"type": "function", "function": {
        "name": tool, "description": "lists talks", "parameters": {"type": "object", "properties": {**text("find"), **text("page")}}}}})
    monkeypatch.setattr(mcp_bridge, "call", box.call)
    conn = next(c for c in apps.adopt(db) if c.namespace == NAME)
    conn.config = {**(conn.config or {}), "reads": {"way": apps.READS, "tool": tool, "arguments": {}, "fields": {"id": "mails[].id", "text": "mails[].words", "who": "mails[].by", "time": "mails[].at"}}}
    db.commit()
    said = asyncio.run(apps.sync(db, conn, client=model))
    assert said["ok"], said
    return db, conn, box, model


def test_a_reply_in_an_old_conversation_is_noticed(room, monkeypatch):
    db, conn, box, model = look(room, monkeypatch, hides=False)
    here = {i.external_id: i for i in db.scalars(select(IntegrationItem).where(IntegrationItem.connection_id == conn.id))}
    assert set(here) == {"n1", "n2", "m2"} and here["m2"].text == "the reply"
    assert here["m2"].created_at.replace(tzinfo=None) <= conn.created_at.replace(tzinfo=None)       # it was there before the app was connected: no news
    assert conn.config["reads"]["since"]["find"]["as"] == "from:%Y/%m/%d"                           # a distance from today, not a date
    box.talks[2].append(("m3", now().strftime(TIME), "one more reply"))
    asyncio.run(apps.sync(db, conn, actor_type="user", client=model))
    new = db.scalar(select(IntegrationItem).where(IntegrationItem.connection_id == conn.id, IntegrationItem.external_id == "m3"))
    assert new.text == "one more reply" and model.asked == 1 and str(box.calls[-1]["find"]).startswith("from:") and box.calls[-1]["page"] == "2"


def test_a_search_that_hides_something_is_not_used(room, monkeypatch):
    db, conn, _, _ = look(room, monkeypatch, hides=True)
    assert conn.config["reads"]["since"] == {}
