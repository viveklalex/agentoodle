"""What the memory pages show: the drawers, the ten memories of an agent, who read what, and the person's own part with its lock (plan of the memory, section 8 and 10.9)."""
import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from agentoodle import ahead
from agentoodle.agents.fundamentals import save_profile
from agentoodle.cognition.models import Hypothesis, Suggestion
from agentoodle.db import SessionLocal
from agentoodle.evomind import catalogue, pages, personal
from agentoodle.evomind.storage import EvoAssertion, EvoEdge
from agentoodle.evomind.work import create_assertion_node, link_edge
from agentoodle.main import app
from agentoodle.models import Agent, ExecutionEvent, Task
from agentoodle.overseer import owner_auth
from agentoodle.schemas import MemoryNodeCreate
from agentoodle.timeutil import now
from agentoodle.together import DiaryEntry


@pytest.fixture
def db():
    with SessionLocal() as s:
        for t in (EvoEdge, EvoAssertion, ExecutionEvent, Hypothesis, Suggestion, Task):
            s.execute(delete(t))
        s.commit()
        yield s


@pytest.fixture
def owner():
    with SessionLocal() as s:
        token, _ = owner_auth.create_session(s)
        s.commit()
    return {"X-Owner-Session": token}


def _agent(db, name):
    a = Agent(id=uuid.uuid4(), name=f"{name}-{uuid.uuid4().hex[:6]}", role="tester", system_prompt="x", status="active")
    db.add(a)
    db.commit()
    return a


def _memory(db, agent, label, kind="finding", drawer="work.knowledge", privacy="internal", scope="private", **more):
    made = create_assertion_node(db, agent.id, MemoryNodeCreate(memory_type="ltm", label=label, kind=kind, content={"summary": f"{label}, in full"}), scope=scope, provenance={"source": "test"})
    row = db.get(EvoAssertion, made["id"] if isinstance(made, dict) else made.assertion_id)
    row.kind, row.memory, row.domain, row.privacy = kind, [drawer] if drawer else [], drawer.split(".")[0] if drawer else None, privacy
    for k, v in more.items():
        setattr(row, k, v)
    db.commit()
    return row


def test_the_drawers_count_every_store_and_page_without_a_gap(db):
    a = _agent(db, "one")
    for n in range(5):
        _memory(db, a, f"finding {n}", created_at=now() - timedelta(minutes=n))
    _memory(db, a, "nobody sorted me", drawer="")
    db.add(Hypothesis(question="Why?", statement="It is the cache"))
    db.commit()
    work, world = pages.shelves(db, "work"), pages.shelves(db, "world")
    assert next(d for d in work["drawers"] if d["key"] == "work.knowledge")["count"] == 5 and work["unsorted"]["count"] == 1
    assert next(d for d in world["drawers"] if d["key"] == "world.hypotheses")["count"] == 1
    first = pages.entries(db, drawer="work.knowledge", most=2)
    from datetime import datetime
    seen, following = [e["title"] for e in first["entries"]], first["next"]
    while following:
        more = pages.entries(db, drawer="work.knowledge", most=2, before=datetime.fromisoformat(following))
        seen += [e["title"] for e in more["entries"]]
        following = more["next"]
    assert seen == [f"finding {n}" for n in range(5)]
    guess = pages.entries(db, drawer="world.hypotheses")["entries"][0]
    assert guess["title"] == "It is the cache" and guess["id"] is None and guess["origin"] == "inferred"
    assert [e["title"] for e in pages.entries(db, drawer=pages.UNSORTED)["entries"]] == ["nobody sorted me"]
    assert [e["title"] for e in pages.entries(db, drawer="work.knowledge", query="finding 3")["entries"]] == ["finding 3"]


def test_what_is_private_is_shown_only_to_the_owner_who_signed_in(db, owner):
    a = _agent(db, "two")
    row = _memory(db, a, "the salary talk", privacy="confidential")
    with TestClient(app) as c:
        closed = c.get("/api/v1/memory/entries", params={"drawer": "work.knowledge"}).json()["entries"][0]
        assert closed["locked"] and "salary" not in str(closed)
        assert not c.get("/api/v1/memory/entries", params={"query": "salary"}).json()["entries"]
        assert c.get(f"/api/v1/memory/nodes/{row.assertion_id}/trace").status_code == 401
        for path in ("/api/v1/memory/explorer", "/api/v1/memory/nodes", f"/api/v1/agents/{a.id}/memory"):
            assert "salary" not in c.get(path).text, path
        opened = c.get("/api/v1/memory/entries", params={"query": "salary"}, headers=owner).json()["entries"]
        assert opened[0]["title"] == "the salary talk" and c.get(f"/api/v1/memory/nodes/{row.assertion_id}/trace", headers=owner).status_code == 200


def test_every_agent_has_its_ten_and_what_was_written_about_its_job_is_its_own(db):
    a, b = _agent(db, "worker"), _agent(db, "other")
    job = Task(prompt="count the shops", execution_mode="loop", agent_ids=[str(a.id)], status="completed")
    db.add_all([job, Task(prompt="still to do", execution_mode="loop", agent_ids=[str(a.id)], status="running")])
    db.commit()
    one, two = _memory(db, a, "run of the shops", kind="job", drawer="work.experience", cognitive_type="episodic", origin="experienced"), _memory(db, a, "a finding")
    link_edge(db, one.assertion_id, two.assertion_id, "supports", {})
    _memory(db, b, "the page never opened", kind="failure", drawer="work.failures", agent_id=None, task_id=str(job.id), cognitive_type="reflective")
    _memory(db, a, "what was so before", status="superseded", valid_to=now())
    db.commit()
    mine = next(x for x in pages.agents(db) if x["id"] == str(a.id))
    ten = {t["key"]: t["count"] for t in mine["ten"]}
    assert len(ten) == 10 and ten["episodic"] == 1 and ten["failure"] == 1 and ten["relationship"] == 2 and ten["temporal"] == 1 and ten["prospective"] == 1 and ten["context"] == 1, ten
    assert [e["title"] for e in pages.entries(db, agent_id=str(a.id), of_the_ten="failure")["entries"]] == ["the page never opened"]
    assert [e["title"] for e in pages.entries(db, agent_id=str(a.id), of_the_ten="temporal")["entries"]] == ["what was so before"]
    assert {e["title"] for e in pages.entries(db, agent_id=str(a.id), of_the_ten="relationship")["entries"]} == {"run of the shops", "a finding"}
    assert [x["id"] for x in pages.agents(db, str(b.id))] == [str(b.id)]


def test_every_page_answers(db, owner):
    a = _agent(db, "three")
    _memory(db, a, "a finding")
    with TestClient(app) as c:
        for path in ("shelves?domain=work", "shelves?domain=world", "agents", f"agents?agent={a.id}", "reads", "changes", "connected?one=a&other=b", "connected?one=a", "health", "questions", "entries?domain=personal", f"entries?agent={a.id}&ten=provenance"):
            assert c.get(f"/api/v1/memory/{path}").status_code == 200, path
        assert c.get("/api/v1/memory/shelves?domain=nothing").status_code == 404
        assert c.post(f"/api/v1/memory/merges/{uuid.uuid4()}/undo").status_code == 404


def test_who_read_what(db):
    a = _agent(db, "reader")
    job = Task(prompt="what do we know of the shops", execution_mode="loop", agent_ids=[str(a.id)], status="completed")
    db.add(job)
    db.flush()
    db.add_all([ExecutionEvent(event_type="tool.completed", message="x", task_id=job.id, agent_id=a.id, details={"tool": "work_memory_search", "arguments": {"query": "shops"}}, created_at=now() - timedelta(minutes=2)),
                ExecutionEvent(event_type="tool.completed", message="x", task_id=job.id, agent_id=a.id, details={"tool": "web", "arguments": {"query": "shops"}}),
                ExecutionEvent(event_type="experience.offered", message="What is known about this was given along", task_id=job.id, details={"memories": ["m1", "m2"]}, created_at=now() - timedelta(minutes=1))])
    db.commit()
    given, looked = pages.reads(db)["reads"]
    assert looked["who"] == a.name and looked["asked"] == "shops" and looked["what"] == "earlier work" and looked["job"]["request"] == job.prompt
    assert given["memories"] == ["m1", "m2"] and given["who"] == a.name


def test_the_person_puts_right_what_is_remembered_of_them(db, owner):
    save_profile(db, {"city": "", "goals": "learn Rust", "facts_replace": ["has a dog", "drinks tea"]})
    personal.held(db, ahead.KEY).value = {"items": [{"id": "i1", "what": "call the bank", "sentence": "I must call the bank", "at": now().isoformat(), "state": "open", "private": False}]}
    personal.held(db, personal.DOCUMENT + "trips.md").value = {"text": "Window seat."}
    db.commit()
    try:
        with TestClient(app) as c:
            closed = c.get("/api/v1/profile/memory").json()
            assert closed["locked"] >= 1 and not closed["signed_in"] and "Window seat" not in str(closed)
            ids = {e["text"]: e["id"] for e in closed["entries"]}
            assert c.post(f"/api/v1/profile/memory/{ids['has a dog']}", json={"what": "edit", "text": "has two dogs"}).status_code == 200
            assert c.post(f"/api/v1/profile/memory/{ids['drinks tea']}", json={"what": "delete"}).status_code == 200
            assert c.post("/api/v1/profile/memory/intention:i1", json={"what": "edit", "text": "write to the bank"}).status_code == 200
            assert c.post("/api/v1/profile/memory/document:trips.md", json={"what": "delete"}).status_code == 401
            assert c.post("/api/v1/profile/memory/intention:nope", json={"what": "delete"}).status_code == 404
            assert c.post("/api/v1/profile/memory/intention:i1", json={"what": "burn"}).status_code == 400
            opened = c.get("/api/v1/profile/memory", headers=owner).json()
            told = {e["text"] for e in opened["entries"]}
            assert {"has two dogs", "write to the bank", "Window seat."} <= told and "drinks tea" not in told
            assert c.post("/api/v1/profile/memory/document:trips.md", json={"what": "delete"}, headers=owner).status_code == 200
            assert c.post("/api/v1/profile/memory/intention:i1", json={"what": "delete"}).status_code == 200
        assert not personal.get(personal.DOCUMENT + "trips.md") and not (personal.get(ahead.KEY) or {}).get("items")
    finally:
        personal.erase(personal.PROFILE)
        personal.erase(ahead.KEY)


def test_a_few_ideas_fill_the_places_that_are_left_and_the_answer_teaches(db):
    for n in range(4):
        db.add(Suggestion(kind="insight.file", title=f"idea {n}", body="why", score=n / 10))
    db.commit()
    ideas = [e for e in ahead.next_for_you(db)["items"] if e["kind"] == "suggestion"]
    assert [e["what"] for e in ideas] == ["idea 3", "idea 2"]
    assert ahead.answer(db, ideas[0]["id"], "never")["ok"] and ahead.answer(db, ideas[1]["id"], "do")["ask"].startswith("idea 2")
    assert ahead.answer(db, ideas[0]["id"], "do") == {"ok": False, "error": "This is no longer on the list."}
    later = next(e for e in ahead.next_for_you(db)["items"] if e["kind"] == "suggestion")
    ahead.answer(db, later["id"], "later")
    assert later["what"] not in [e["what"] for e in ahead.next_for_you(db)["items"]]


def test_the_catalogue_names_the_drawers_the_page_reads_elsewhere(db):
    assert set(pages._elsewhere()) <= {key for key, *_ in catalogue.FIRST}


def test_the_diary_is_counted_in_its_drawer_and_read_only_by_the_owner(db):
    db.execute(delete(DiaryEntry))
    db.add_all([DiaryEntry(day=now().date(), by="you", text="We walked to the lake"), DiaryEntry(day=now().date(), by="me", text="A quiet day", at=now() - timedelta(minutes=1))])
    db.commit()
    assert next(d for d in pages.shelves(db, "personal")["drawers"] if d["key"] == "personal.diary")["count"] == 2
    assert [e["text"] for e in pages.entries(db, drawer="personal.diary", signed_in=True)["entries"]] == ["We walked to the lake", "A quiet day"]
    closed = pages.entries(db, drawer="personal.diary")["entries"]
    assert len(closed) == 2 and all(e["locked"] and not e["text"] and not e["told_by"] for e in closed)
    assert not pages.entries(db, drawer="personal.diary", query="lake")["entries"]
    assert len(pages.entries(db, drawer="personal.diary", query="lake", signed_in=True)["entries"]) == 1
    db.execute(delete(DiaryEntry))
    db.commit()
