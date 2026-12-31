"""The graph as memory: how two things are connected and by what that is proven, what changed, and merges that can be taken back (cognition/graph.py)."""
import asyncio
import json
import uuid

from agentoodle.cognition import graph
from agentoodle.cognition import memory as mem
from agentoodle.cognition.models import Entity, Fact
from agentoodle.db import PlatformSession


def _n() -> str:
    return uuid.uuid4().hex[:8]


def test_two_things_are_connected_step_by_step_with_the_proof():
    n = _n()
    with PlatformSession() as db:
        ep = mem.record(db, "chat", "chat.message", f"The person said who works on harbour{n}")
        anna, project, job = (mem.entity(db, k, f"{x}{n}", f"{x}{n}") for k, x in (("person", "anna"), ("project", "harbour"), ("job", "report")))
        mem.assert_fact(db, anna, "works_on", project, source="chat", episode=ep, functional=False)
        mem.assert_fact(db, job, "belongs_to", project, functional=False)
        db.commit()
        out = graph.connect(db, f"anna{n}", f"report{n}")
        first, second = out["ways"][0]
        assert first["from"]["name"] == f"anna{n}" and first["is"] == "works on" and f"harbour{n}" in first["seen_in"]
        assert second["from"]["name"] == f"report{n}" and second["to"]["name"] == f"harbour{n}"
        none = graph.connect(db, f"anna{n}", f"nobody{n}")
        assert not none["ways"] and "no proof" in none["note"]


def test_what_is_over_still_connects_and_says_until_when():
    n = _n()
    with PlatformSession() as db:
        ben, firm = mem.entity(db, "person", f"ben{n}", f"ben{n}"), mem.entity(db, "org", f"firm{n}", f"firm{n}")
        f = mem.assert_fact(db, ben, "works_at", firm)
        f.valid_to = mem.utcnow()
        db.commit()
        assert graph.connect(db, f"ben{n}", f"firm{n}")["ways"][0][0]["until"]


def test_a_change_says_what_it_was_and_what_it_is():
    n = _n()
    with PlatformSession() as db:
        thing = mem.entity(db, "project", f"boat{n}", f"boat{n}")
        mem.assert_fact(db, thing, "status", value="planned", source="chat")
        mem.assert_fact(db, thing, "status", value="built", source="chat")
        db.commit()
        about, = graph.changes(db, f"boat{n}")
        only, = about["changes"]
        assert (only["was"], only["is"], only["what"]) == ("planned", "built", "status")
        assert graph.changes(db, f"unknown{n}") == []


def test_a_merge_is_taken_back_whole_and_not_made_again():
    n = _n()
    with PlatformSession() as db:
        keep, gone = mem.entity(db, "tool", f"calc{n}", f"calc{n}"), mem.entity(db, "topic", f"calc{n}", f"calc{n}")
        f = mem.assert_fact(db, gone, "is_used_for", value="sums")
        graph.merge(db, keep, gone, "the same program", "the model")
        db.commit()
        assert db.get(Fact, f.id).subject_id == keep.id and mem.entity(db, "topic", f"calc{n}").id == keep.id
        assert any(m["id"] == str(gone.id) and m["why"] == "the same program" for m in graph.merges(db))
        assert graph.split(db, gone)
        db.commit()
        assert db.get(Fact, f.id).subject_id == gone.id and gone.merged_into is None
        assert not any({a.id, b.id} == {keep.id, gone.id} for a, b in graph.doubtful(db, [], 1000))
        assert not graph.split(db, gone)


def test_only_what_the_model_is_sure_of_becomes_one(monkeypatch):
    n = _n()
    with PlatformSession() as db:
        pairs = [(mem.entity(db, "tool", f"{x}{n}", f"{x}{n}"), mem.entity(db, "topic", f"{x}{n}", f"{x}{n}")) for x in ("same", "unsure")]
        db.commit()
        monkeypatch.setattr(graph, "doubtful", lambda *a, **k: pairs)

        async def ask(role, messages, form):
            assert f"same{n}" in messages[1]["content"]
            return {"content": json.dumps({"pairs": [{"n": 0, "same": True, "sure": True, "why": "x"}, {"n": 1, "same": True, "sure": False}, {"n": 9, "same": True, "sure": True}]})}
        assert asyncio.run(graph.settle(db, ask, [])) == {"one": 1, "two": 1}
        assert db.get(Entity, pairs[0][1].id).merged_into == pairs[0][0].id and db.get(Entity, pairs[1][1].id).merged_into is None


def test_a_thing_is_found_by_its_name_and_not_by_a_letter_of_it():
    n = _n()
    with PlatformSession() as db:
        for name in ("a", f"C:\\work\\mill{n}", f"mill{n}-old"):
            mem.entity(db, "topic", name, name)
        db.commit()
        assert [e.name for e in graph.find(db, f"mill{n}")] == [f"C:\\work\\mill{n}"]
        assert [e.name for e in graph.find(db, f"what about mill{n}-old then")] == [f"mill{n}-old"]


def test_the_way_through_a_thing_everything_hangs_on_comes_last():
    n = _n()
    with PlatformSession() as db:
        one, other, hub, own = (mem.entity(db, "module", f"{x}{n}", f"{x}{n}") for x in ("one", "other", "hub", "own"))
        for i in range(20):
            mem.assert_fact(db, mem.entity(db, "module", f"m{i}{n}", f"m{i}{n}"), "depends_on", hub, functional=False)
        for a in (one, other):
            for b in (hub, own):
                mem.assert_fact(db, a, "depends_on", b, functional=False)
        db.commit()
        ways = graph.connect(db, f"one{n}", f"other{n}")["ways"]
        assert [w[0]["to"]["name"] for w in ways] == [f"own{n}", f"hub{n}"]
