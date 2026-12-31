"""Universal context acquisition and integration (plan of the memory, phase 11): the sources and their sign of life, what they deliver, and what is seen only when they are read side by side."""
import json
import sqlite3
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from agentoodle import ahead
from agentoodle.cognition import memory
from agentoodle.cognition.models import Episode, Suggestion
from agentoodle.db import SessionLocal
from agentoodle.evomind import personal
from agentoodle.evomind.storage import EvoAssertion, EvoEdge
from agentoodle.main import app
from agentoodle.mcp_servers import browsed
from agentoodle.models import IntegrationConnection, IntegrationItem, PlatformSetting
from agentoodle.overseer import owner_auth
from agentoodle.overseer.models import OverseerEvent, SensorStatus
from agentoodle.overseer.vault.store import state_put, vault_session
from agentoodle.perception import connect, gather, register
from agentoodle.timeutil import now


@pytest.fixture
def db():
    with SessionLocal() as s, vault_session() as v:
        for t in (EvoEdge, EvoAssertion, Episode, Suggestion, SensorStatus, IntegrationItem, IntegrationConnection):
            s.execute(delete(t))
        s.execute(delete(PlatformSetting).where(PlatformSetting.key == connect.KEY))
        s.execute(delete(OverseerEvent).where(OverseerEvent.kind == "source.silent"))
        v.execute(delete(gather.Perceived))
        for k in ("calendar_events", "browser_seen", "weather"):
            state_put(v, k, None)
        s.commit()
        v.commit()
        yield s


@pytest.fixture
def vault():
    with vault_session() as v:
        yield v
        v.commit()


@pytest.fixture
def owner():
    with SessionLocal() as s:
        token, _ = owner_auth.create_session(s)
        s.commit()
    return {"X-Owner-Session": token}


def _on(db, *keys, on=True):
    for k in keys:
        db.merge(SensorStatus(name=k, enabled=on, healthy=True, detail="", config={}))
    db.commit()


def _model(answer, seen, stands=lambda d: True, checks=[]):  # noqa: B006
    async def ask(role, messages, schema=None):
        m = json.loads(messages[1]["content"])
        if "DRAFTS" in m:                                                           # the second look: here everything stands, unless the test says otherwise
            checks.append(m)
            return {"content": json.dumps({"stands": [{"draft": k, "title": d["title"], "text": d.get("text", ""), "means": d.get("means", ""), "helps": d.get("helps", ""), "worth": d.get("worth", 0)} for k, d in m["DRAFTS"].items() if stands(d)]})}
        seen.append(m)
        return {"content": answer if isinstance(answer, str) else json.dumps(answer(seen[-1]) if callable(answer) else answer)}
    return ask


NOTHING = {"kept": [], "together": [], "look_into": []}


def _n(material, words, of="NEW"):
    return next(k for k, v in material[of].items() if words in json.dumps(v, ensure_ascii=False))


# ------------------------------------------------------------------------------------------------ the interview
def _interview(db, vault):
    when = now() + timedelta(days=4)
    event = {"uid": "e1", "summary": "Interview, senior engineer", "location": "", "start": when.isoformat(), "end": (when + timedelta(hours=1)).isoformat(), "all_day": False}
    state_put(vault, "calendar_events", [event])
    gather.calendar(vault, [event], lambda e: "Monday 10:00")
    gather.keep(vault, "browser", "How consensus works in distributed systems (blog.test), looked at 3 times", now(), "b1", address="https://blog.test/consensus", readable=True)
    vault.commit()
    memory.record(db, "workspace", "file.created", "interview-preparation.docx: notes for the interview as senior engineer", {"path": "interview-preparation.docx"})
    memory.record(db, "agent", "investigation.finding", "Interviews for senior engineers now ask about consensus and replication", {"recommendation": "Read the ten newest questions"})
    db.commit()


async def test_what_belongs_together_is_seen_across_the_sources_kept_and_offered(db, vault):
    _on(db, "browser", "calendar")
    _interview(db, vault)
    seen = []

    def answer(m):
        ids = [_n(m, "Interview, senior"), _n(m, "consensus works"), _n(m, "interview-preparation"), _n(m, "ask about consensus")]
        return {"kept": [], "look_into": [], "together": [{"of": ids, "title": "Your interview and what you read", "means": "You have an interview on Monday, you read about distributed systems, and you have a preparation document. The new questions fit it.",
                                                            "helps": "Go through the consensus questions with your document.", "worth": 0.9}]}

    got = await connect.look(db, vault, _model(answer, seen))
    assert got["new"] == 4 and got["together"] == 1 and got["left"] == 0
    row = db.scalar(select(EvoAssertion).where(EvoAssertion.kind == connect.KIND))
    assert {p["from"] for p in row.content["made_of"]} == {"calendar", "browser", "files", "own_agents"}
    assert row.cognitive_type == "reflective" and row.origin == "inferred"
    assert row.privacy == "personal" and row.scope == "owner_private"             # as strict as its strictest part, and only for the main agent
    offered = db.scalar(select(Suggestion).where(Suggestion.kind == "context.together"))
    assert "consensus questions" in offered.body
    assert (await connect.look(db, vault, _model(NOTHING, seen)))["new"] == 0       # each thing is read once
    assert len(seen) == 1


async def test_a_draft_is_held_against_its_originals_before_it_is_kept_or_said(db, vault):
    _interview(db, vault)
    checks = []

    def answer(m):
        one = {"of": [_n(m, "Interview, senior"), _n(m, "interview-preparation")], "title": "Interview", "means": "They fit", "helps": "Read it", "worth": 0.9}
        return {**NOTHING, "kept": [{"n": [_n(m, "ask about consensus")], "title": "Questions", "text": "They ask about consensus", "concepts": [], "memory": "work.knowledge", "sensitive": False, "belongs_to": []}], "together": [one, {**one, "title": "The same again"}]}

    got = await connect.look(db, vault, _model(answer, [], stands=lambda d: d["title"] == "Interview", checks=checks))
    assert (got["kept"], got["together"]) == (0, 1)
    assert checks[0]["DRAFTS"]["D0"]["ORIGINAL"] == ["Interviews for senior engineers now ask about consensus and replication\nRead the ten newest questions"]
    assert db.scalar(select(Suggestion)).title == "Interview"


async def test_one_source_alone_is_nothing_that_belongs_together(db, vault):
    _interview(db, vault)

    def answer(m):                                                                  # the same appointment, new and on the list of what lies ahead
        return {**NOTHING, "together": [{"of": [_n(m, "Interview, senior"), _n(m, "Interview, senior", "AHEAD")], "title": "x", "means": "y", "helps": "z", "worth": 1}]}

    assert (await connect.look(db, vault, _model(answer, [])))["together"] == 0
    assert db.scalar(select(Suggestion)) is None


async def test_what_was_asked_for_and_the_job_that_did_it_are_one_source(db, vault):
    from agentoodle.models import Task

    t = Task(prompt="Open the shop and show my orders", status="completed", result={"final_output": "Three orders."}, finished_at=now())
    db.add(t)
    db.flush()
    memory.record(db, "chat", "chat.message", "Open the shop and show my orders", {})
    memory.record(db, "agent", "job.finished", "Job succeeded: Open the shop", {"task_id": str(t.id), "ok": True})
    db.commit()
    asked = _model(lambda m: {**NOTHING, "together": [{"of": list(m["NEW"]), "title": "x", "means": "y", "helps": "z", "worth": 1}]}, seen := [])
    assert (await connect.look(db, vault, asked))["together"] == 0 and len(seen[0]["NEW"]) == 2


async def test_a_long_memory_nearby_is_given_by_its_title_and_said_to_be_longer(db, vault):
    from agentoodle.evomind.work import create_assertion_node
    from agentoodle.schemas import MemoryNodeCreate

    create_assertion_node(db, None, MemoryNodeCreate(memory_type="ltm", label="The export of large files", kind="finding", content={"summary": "The export of large files " * 60}), scope="shared", provenance={"source": "test"})
    memory.record(db, "chat", "chat.message", "How does the export of large files work?", {})
    db.commit()
    await connect.look(db, vault, _model(NOTHING, seen := []))
    assert seen[0]["KNOWN"]["K0"] == {"title": "The export of large files", "only the title": True, "since": f"{now():%Y-%m-%d}"}


async def test_what_is_kept_is_tied_to_what_is_known_and_carries_the_class_of_its_source(db, vault):
    _on(db, "browser")
    gather.keep(vault, "browser", "A new design for memory in language models (papers.test), looked at 1 time", now(), "p", address="https://papers.test/a", readable=True)
    memory.record(db, "mcp:codex", "agent.told", "The export fails for files over 2 GB because the counter is 32 bit", {"by": "Codex"})
    vault.commit()
    db.commit()

    def answer(m):
        return {**NOTHING, "kept": [{"n": _n(m, "2 GB"), "title": "Export fails over 2 GB", "text": "The export fails for files over 2 GB: its counter is 32 bit.", "concepts": ["export"], "memory": "work.failures", "sensitive": False, "belongs_to": []},
                                    {"n": _n(m, "new design"), "title": "New memory design", "text": "They follow new designs for memory in language models.", "concepts": ["memory"], "memory": "personal.knowledge", "sensitive": False, "belongs_to": []},
                                    {"n": "N77", "title": "made up", "text": "nothing", "concepts": [], "memory": "work.failures", "sensitive": False, "belongs_to": []},
                                    {"n": _n(m, "2 GB"), "title": "no such drawer", "text": "x", "concepts": [], "memory": "work.nothing", "sensitive": False, "belongs_to": []}]}

    assert (await connect.look(db, vault, _model(answer, [])))["kept"] == 2
    told, read = (db.scalar(select(EvoAssertion).where(EvoAssertion.memory_tier == "work", EvoAssertion.kind == connect.KIND, EvoAssertion.privacy == p)) for p in ("internal", "personal"))
    assert told.taint == "external" and told.scope == "project" and told.told_by == "Codex"       # any agent finds it, as the word of another one
    assert read.scope == "owner_private" and read.content["address"] == "https://papers.test/a"
    raw = db.connection().exec_driver_sql(f"select value_json from evomind_assertions where assertion_id = '{read.assertion_id}'").scalar()
    assert "language models" not in str(raw)                                                       # locked in the common store


async def test_a_page_or_a_whole_result_is_brought_when_it_seems_to_matter(db, vault):
    from agentoodle.models import Task

    _on(db, "browser")
    t = Task(prompt="Compare the two databases", status="completed", result={"final_output": "The second one is faster by half."}, finished_at=now())
    db.add(t)
    db.flush()
    memory.record(db, "agent", "job.finished", "Job succeeded: Compare", {"task_id": str(t.id), "ok": True})
    db.commit()
    gather.keep(vault, "browser", "Untitled notes (site.test), looked at 4 times", now(), "u", address="https://site.test/n", readable=True)
    vault.commit()
    seen = []

    async def fetch(url):
        assert url == "https://site.test/n"
        return {"ok": True, "text": "It is about replication."}

    await connect.look(db, vault, _model(lambda m: {**NOTHING, "look_into": [_n(m, "Untitled"), _n(m, "two databases")]}, seen), fetch)
    assert "faster by half" not in json.dumps(seen[0])
    await connect.look(db, vault, _model(NOTHING, seen))
    assert "faster by half" in json.dumps(seen[1]) and "about replication" in json.dumps(seen[1])
    assert (await connect.look(db, vault, _model(NOTHING, seen)))["new"] == 0


async def test_what_is_off_is_not_read_and_an_answer_that_cannot_be_used_is_tried_with_less(db, vault):
    _on(db, "browser", on=False)
    for i in range(6):
        memory.record(db, "chat", "chat.message", f"{i} " + "word " * 1500, {}, ts=now() - timedelta(minutes=10 - i))
    db.commit()
    seen = []
    first = await connect.look(db, vault, _model("not json", seen))
    second = await connect.look(db, vault, _model(NOTHING, seen))
    assert first["new"] == 0 and len(seen[1]["NEW"]) < len(seen[0]["NEW"])
    assert all(len(n["text"]) > 7000 for n in seen[0]["NEW"].values())              # less at once, never less of one
    rounds = second["new"]
    while (got := await connect.look(db, vault, _model(NOTHING, seen)))["new"]:
        rounds += got["new"]
    assert rounds == 6                                                             # and all of it is read in the end


async def test_every_source_that_leaves_something_is_read(db, vault):
    """In the list and never read would be a source in name only."""
    from agentoodle.overseer.events import emit
    from agentoodle.together import DiaryEntry

    db.execute(delete(DiaryEntry))
    _on(db, *[s.key for s in register.SOURCES if s.switch])
    for kind, key in connect.EVENTS.items():
        memory.record(db, "x", kind, f"from {key} by {kind}", {})
    memory.record(db, "github", connect.RELEASES, "a release", {})
    memory.record(db, "bluesky", connect.RELEASES, "one of a thousand posts", {})
    db.add(DiaryEntry(day=now().date(), by="you", text="I was glad about the talk"))
    for kind in connect.PRIVATE:
        emit(db, source="x", kind=kind, message=f"private {kind}", privacy="sensitive")
    db.commit()
    gather.keep(vault, "calendar", "Dentist", now(), "c")
    gather.keep(vault, "browser", "A page", now(), "b")
    vault.commit()
    await connect.look(db, vault, _model(NOTHING, seen := []))
    read = {n["source"] for n in seen[0]["NEW"].values()}
    # voice arrives as a conversation, posts of the world as the news that touches the person, weather and place stand beside what is read
    assert {s.key for s in register.SOURCES} - read == {"voice", "bluesky", "weather", "place"}
    assert "thousand posts" not in json.dumps(seen[0])
    db.execute(delete(DiaryEntry))
    db.commit()


async def test_a_long_session_of_a_coding_agent_is_told_by_what_was_asked_and_brought_whole_when_it_matters(db, vault):
    memory.record(db, "history:codex", "conversation.turn", "[Codex] Export\nRequest: why does the export fail?\nAnswer: " + "because of the counter " * 100, {})
    db.commit()
    await connect.look(db, vault, _model(lambda m: {**NOTHING, "look_into": ["N0"]}, seen := []))
    await connect.look(db, vault, _model(NOTHING, seen))
    assert "why does the export fail?" in seen[0]["NEW"]["N0"]["text"] and "counter" not in seen[0]["NEW"]["N0"]["text"] and seen[0]["NEW"]["N0"]["can be read"]
    assert seen[1]["NEW"]["N0"]["text"].count("counter") == 100


# ------------------------------------------------------------------------------------------------ the sources
def test_the_history_of_a_browser_gives_titles_and_never_what_may_hold_a_key(tmp_path):
    home = tmp_path / "Chrome" / "Default"
    home.mkdir(parents=True)
    con = sqlite3.connect(home / "History")
    con.executescript("create table urls (id integer, url text, title text); create table visits (url integer, visit_time integer);")
    stamp = int((now() - browsed._1601) / timedelta(microseconds=1))
    for i, (url, title) in enumerate([("https://a.test/read?token=abc", "One"), ("https://a.test/plain", "Two"), ("chrome://settings", "Settings"), ("http://localhost:8001/", "Agentoodle"), ("https://b.test/", "")]):
        con.execute("insert into urls values (?,?,?)", (i, url, title))
        con.executemany("insert into visits values (?,?)", [(i, stamp - 1_000_000), (i, stamp)])
    con.commit()
    con.close()
    got = browsed.since((now() - timedelta(hours=1)).isoformat(), ([tmp_path / "Chrome"], []))
    pages = {p["title"]: p for p in got["pages"]}
    assert set(pages) == {"One", "Two"} and pages["Two"]["times"] == 2
    assert "abc" not in json.dumps(got) and pages["One"]["cut"] is True and pages["Two"]["cut"] is False


def test_pages_are_kept_once_and_sealed(db, vault):
    page = {"title": "Secret plan", "site": "a.test", "address": "https://a.test/x", "cut": False, "times": 1, "last": now().isoformat()}
    ask = lambda since: {"ok": True, "until": now().isoformat(), "pages": [page]}                                     # noqa: E731
    assert gather.browser(vault, ask)["new"] == 1 and gather.browser(vault, ask)["new"] == 0
    row = vault.scalar(select(gather.Perceived))
    assert b"Secret plan" not in row.body


def test_the_weather_is_asked_for_the_area_only(db, vault, monkeypatch):
    from agentoodle import whereabouts

    monkeypatch.setattr(whereabouts, "position", lambda db: {"on": True, "latitude": 12.345678, "longitude": 76.54321, "at": now().isoformat()})
    asked = {}

    class R:
        raise_for_status = staticmethod(lambda: None)
        json = staticmethod(lambda: {"current": {"weather_code": 61, "temperature_2m": 21.4, "apparent_temperature": 22, "wind_speed_10m": 9}, "daily": {"time": ["2026-12-31"], "weather_code": [3], "temperature_2m_min": [15], "temperature_2m_max": [24], "precipitation_probability_max": [40]}})

    gather.weather(db, vault, lambda url, params, timeout: asked.update(params) or R)
    vault.commit()
    assert (asked["latitude"], asked["longitude"]) == (12.3, 76.5)
    assert gather.weather_now()["now"].startswith("light rain, 21 °C")


def test_a_source_that_falls_silent_is_said_once_until_it_delivers_again(db):
    db.add(SensorStatus(name="calendar", enabled=True, healthy=True, last_seen=now() - timedelta(days=3), detail="", config={}))
    db.add(SensorStatus(name="screen", enabled=False, healthy=True, last_seen=now() - timedelta(days=9), detail="", config={}))
    db.commit()
    assert register.watch(db) == ["Calendar"] and register.watch(db) == []
    assert next(s for s in register.listing(db) if s["key"] == "calendar")["state"] == "silent"
    register.alive(db, "calendar", True, "ok")
    assert register.watch(db) == []
    db.get(SensorStatus, "calendar").last_seen = now() - timedelta(days=2)
    assert register.watch(db) == ["Calendar"]


def test_one_source_that_fails_leaves_the_others_alone(db, vault, monkeypatch):
    _on(db, "browser", "weather")
    monkeypatch.setattr(gather, "browser", lambda v: (_ for _ in ()).throw(RuntimeError("Unknown tool: browsed")))
    monkeypatch.setattr(gather, "weather", lambda d, v: {"now": "clear"})
    got = gather.round_(db, vault)
    assert "weather" in got and "browser" not in got
    lines = {s["key"]: s for s in register.listing(db)}
    assert lines["browser"]["state"] == "failing" and "restart" in lines["browser"]["detail"] and lines["weather"]["state"] == "alive"


# ------------------------------------------------------------------------------------------------ the page, the calendar link, what waits
def test_a_calendar_link_is_kept_in_the_vault_and_shown_to_nobody(db, owner):
    c, secret = TestClient(app), "https://calendar.test/private-abc123/basic.ics"
    assert c.put("/api/v1/overseer/sensors/calendar", json={"enabled": True, "config": {"sources": [secret]}}).status_code == 401
    assert c.put("/api/v1/overseer/sensors/calendar", json={"enabled": True, "config": {"sources": ["C:/x.ics"]}}, headers=owner).status_code == 422
    assert c.put("/api/v1/overseer/sensors/calendar", json={"enabled": True, "config": {"sources": [secret]}}, headers=owner).status_code == 200
    from agentoodle.overseer.models import OverseerAudit
    from agentoodle.overseer.sensors.personal import calendar_sources

    assert secret in calendar_sources(db)
    page = c.get("/api/v1/memory/context", headers=owner)
    said = c.get("/api/v1/overseer/sensors").text + page.text + "".join(str(a.data) for a in db.scalars(select(OverseerAudit)) if hasattr(a, "data"))
    assert "abc123" not in said and page.json()["calendar_links"] == 1
    assert {s["group"] for s in page.json()["sources"]} >= {"personal", "digital", "external", "agents", "environment"}


async def test_what_was_connected_is_locked_without_the_owner(db, vault, owner):
    _on(db, "browser", "calendar")
    _interview(db, vault)
    await connect.look(db, vault, _model(lambda m: {**NOTHING, "together": [{"of": [_n(m, "Interview, senior"), _n(m, "consensus works")], "title": "Private title", "means": "Private words", "helps": "", "worth": 0.2}]}, []))
    c = TestClient(app)
    assert "Private words" not in c.get("/api/v1/memory/context").text
    got = c.get("/api/v1/memory/context", headers=owner).json()["connected"][0]
    assert got["joined"] and got["fields"]["means"] == "Private words"


def test_what_waits_for_the_person_can_be_answered(db):
    personal.held(db, ahead.ANSWERED).value = {}
    conn = IntegrationConnection(provider="gmail", name="Mail", namespace="mail_t")
    db.add(conn)
    db.flush()
    db.add(IntegrationItem(connection_id=conn.id, namespace="mail_t", external_id="m1", container_id="c1", container_name="Mail", direction="in", author="Someone", text="Can you send it?", raw={"judged": {"asks": True, "why": "They ask for the papers"}}, occurred_at=now() - timedelta(hours=9)))
    db.commit()
    item = next(e for e in ahead.next_for_you(db)["items"] if e["kind"] == "waits_for_you")
    assert "papers" in ahead.answer(db, item["id"], "do")["ask"]
    assert ahead.answer(db, item["id"], "later")["ok"] and not [e for e in ahead.next_for_you(db)["items"] if e["id"] == item["id"]]
    assert ahead.answer(db, item["id"], "done")["ok"] and item["id"] not in {e["id"] for e in ahead.everything(db)}
    assert not ahead.answer(db, item["id"], "done")["ok"]


async def test_a_voice_message_is_written_down_here_and_answered_or_told_why(db, monkeypatch):
    from agentoodle.overseer import chat, telegram_channel
    from agentoodle.perception import voice

    said, asked = [], []

    class Client:
        async def call(self, method, params=None):
            said.append(params["text"])
            return {}, 1.0

        async def file(self, file_id):
            return b"sound"

    async def answer(db, text, thread):
        asked.append(text)

    conn = IntegrationConnection(provider="telegram", name="Bot", namespace="tg_v", config={})
    db.add(conn)
    db.commit()
    telegram_channel._save(db, conn, chat_id=7)
    monkeypatch.setattr(chat, "answer", answer)
    monkeypatch.setattr(voice, "written", lambda sound, suffix: "remind me of the bank")
    update = {"update_id": 1, "message": {"chat": {"id": 7}, "voice": {"file_id": "f", "mime_type": "audio/ogg"}}}
    assert await telegram_channel.handle_update(db, conn, update, Client()) is False and "switched off" in said[-1] and not asked
    _on(db, "voice")
    assert await telegram_channel.handle_update(db, conn, update, Client()) is True
    assert asked == ["remind me of the bank"]
    monkeypatch.setattr(voice, "written", lambda sound, suffix: (_ for _ in ()).throw(RuntimeError("Whisper is not installed")))
    assert await telegram_channel.handle_update(db, conn, update, Client()) is False and "not installed" in said[-1]
    assert await telegram_channel.handle_update(db, conn, {"message": {"chat": {"id": 8}, "voice": {"file_id": "f"}}}, Client()) is False and len(asked) == 1      # a stranger's voice is not listened to
