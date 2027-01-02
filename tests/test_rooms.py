"""Rooms (src/agentoodle/overseer/rooms.py)."""
import asyncio
import json
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from agentoodle.core import structure
from agentoodle.db import PlatformSession
from agentoodle.main import app
from agentoodle.models import Agent, ExecutionEvent, Task
from agentoodle.overseer import rooms

SILENT = {"look_up": "", "known": [], "at_once": [], "claimed": [], "work": [], "said": [], "decided": [], "pass_on": [], "rooms": [], "tell_person": ""}


def says(**what):
    asked, checks = [], list(what.pop("checks", []))

    async def ask(role, messages, schema="json"):
        if messages[0]["content"].startswith("You check what programs wrote"):
            some = json.loads(messages[1]["content"])["written"]
            return {"content": json.dumps({"sentences": [{"n": w["n"], "where": "", "kind": f["kind"]} for f in (checks.pop(0) if checks else []) for w in some if f["sentence"] in w["sentence"]]})}
        asked.append(json.loads(messages[1]["content"]) | {"_rule": messages[0]["content"]})
        return {"content": json.dumps({**SILENT, **(what["each"][len(asked) - 1] if "each" in what else what)})}
    ask.asked = asked
    return ask


@pytest.fixture
def c():
    with PlatformSession() as db:
        for t in (rooms.RoomWord, rooms.Room, structure.Place, structure.Department):
            db.execute(delete(t))
        for a in db.scalars(select(Agent).where(Agent.is_system.is_(False))):
            a.status, a.name = "retired", f"gone {a.id}"
        made = {n: Agent(name=n, role=role, lifecycle_type="persistent", status="active", metadata_json={"named_by": "itself"}) for n, role in (("Ada", "Head of Money"), ("Ben", "Counter"), ("Cleo", "Head of Machines"), ("Dov", "Tinkerer"))}
        db.add_all(made.values())
        db.flush()
        structure.arrange(db, [{"name": "Money", "about": "sums", "people": [{"name": "Ada", "position": "Head of Money"}, {"name": "Ben", "position": "Counter", "reports_to": "Ada"}]},
                               {"name": "The Machines", "people": [{"name": "Cleo", "position": "Head of Machines"}, {"name": "Dov", "position": "Tinkerer", "reports_to": "Cleo"}]}], "person")
        db.commit()
    return TestClient(app)


def names(c, by=""):
    return [r["name"] for r in c.get("/api/v1/rooms", params={"by": by}).json() if not r["closed"]]


def inside(c, room):
    return [p["name"] for p in c.get(f"/api/v1/rooms/{room}").json()["people"]]


def write(c, room, text, **more):
    return c.post(f"/api/v1/rooms/{room}/words", json={"text": text, **more})


def go(c, room, ask):
    return asyncio.run(rooms.round_(UUID(c.get(f"/api/v1/rooms/{room}").json()["id"]), ask))


def test_rooms_follow_the_structure(c):
    assert sorted(names(c)) == ["leaders", "main", "money", "the-machines"]
    assert inside(c, "money")[1:] == ["Ada", "Ben"] and set(inside(c, "main")[1:]) == {"Ada", "Cleo"}
    assert sorted(names(c, "Ben")) == ["money"] and c.get("/api/v1/rooms/the-machines", params={"by": "Ben"}).status_code == 404
    c.post("/api/v1/structure", json={"departments": [{"name": "Money", "new_name": "Gold"}]})
    write(c, "money", "stays") if "money" in names(c) else None
    assert "gold" in names(c) and "money" not in names(c)
    write(c, "gold", "said before it was removed")
    c.delete("/api/v1/structure/departments/Gold")
    assert "gold" not in names(c) and write(c, "gold", "x").status_code == 409
    assert c.get("/api/v1/rooms/gold").json()["words"][0]["text"] == "said before it was removed"


def test_what_the_person_writes_is_answered_in_its_thread_and_decided(c):
    w = write(c, "money", "@Ben what does it cost, and @Dov, @Nobody?").json()
    assert w["unknown"] == ["Nobody"] and w["absent"] == ["Dov"] and w["waits"]
    ask = says(said=[{"who": "Ben", "text": "Three hundred.", "answers": 1}, {"who": "ada", "text": "No, 350: the fee is missing.", "answers": 1}, {"who": "Dov", "text": "I am not even here", "answers": 0}],
               decided=[{"what": "We take the small one", "why": "cheaper", "who": ["Ada"], "next": "you approve", "for_the_person": "Shall it be bought?", "instead_of": 0}])
    assert go(c, "money", ask) == 3
    got = c.get("/api/v1/rooms/money").json()
    assert [(x["name"], x["thread"]) for x in got["words"]][1:] == [("Ben", None), ("Ada", None), ("Ada", None)] and not got["busy"] and "Dov" not in [x["name"] for x in got["words"]]
    assert ask.asked[0]["new"][0]["tags"] == ["Ben", "Dov"] and ask.asked[0]["new"][0]["nobody_is_called"] == ["Nobody"] and {p["name"] for p in ask.asked[0]["in_it"]} == {"Ada", "Ben"}
    d = got["decided"][0]
    with PlatformSession() as db:
        told = [e.details for e in db.scalars(select(ExecutionEvent).where(ExecutionEvent.event_type == "notify")) if (e.details or {}).get("source") == "rooms"]
    assert told[-1]["urgency"] == "high" and "Shall it be bought?" in told[-1]["message"]
    c.post(f"/api/v1/rooms/money/words/{d['number']}/answer", json={"yes": True})
    got = c.get("/api/v1/rooms/money").json()
    assert got["decided"][0]["answer"] == "yes" and got["words"][-1]["thread"] == d["number"] and got["busy"]
    go(c, "money", says())                                                          # nobody has anything to say: the room is quiet
    assert not c.get("/api/v1/rooms/money").json()["busy"] and go(c, "money", says()) == 0


def test_what_agents_say_in_a_round_asks_nobody_anew_and_passing_on_does_not_go_in_a_circle(c):
    assert write(c, "money", "The machine is too dear.", by="Ada").status_code == 201
    go(c, "money", says(said=[{"who": "Ben", "text": "True.", "answers": 0}], pass_on=[{"room": "the-machines", "by": "Ada", "text": "It is too dear."}, {"room": "money", "by": "Ada", "text": "to ourselves"}]))
    assert not c.get("/api/v1/rooms/money").json()["busy"]
    there = c.get("/api/v1/rooms/the-machines").json()
    assert there["busy"] and there["words"][0]["from"]["name"] == "money" and there["words"][0]["name"] == "Ada"
    go(c, "the-machines", says(said=[{"who": "Cleo", "text": "Then the smaller one.", "answers": 1}], pass_on=[{"room": "money", "by": "Cleo", "text": "and back"}]))
    assert not c.get("/api/v1/rooms/money").json()["busy"] and not c.get("/api/v1/rooms/the-machines").json()["busy"]


def test_nobody_writes_where_they_are_not_or_in_the_name_of_another(c, monkeypatch):
    from agentoodle import itself

    assert write(c, "the-machines", "hello", by="Ben").status_code == 404 and write(c, "money", "hello", by="some helper").status_code == 404
    assert write(c, "money", "").status_code == 422 and write(c, "money", "   ").status_code == 409 and write(c, "money", "x", answers=99).status_code == 409
    sent = []

    async def request(method, path, query=None, body=None):
        sent.append((method, path, query, body))
        return 200, {}

    async def there():
        return itself.read(app.openapi())
    monkeypatch.setattr(itself, "_request", request)
    monkeypatch.setattr(itself, "operations", there)
    run = lambda op, me, **a: asyncio.run(itself.run({"action": "do", "operation": op, "arguments": a}, me))  # noqa: E731
    run("POST /api/v1/rooms/{room}/words", "Ben", room="money", text="hi", by="Ada")
    run("POST /api/v1/rooms/{room}/words", "Ben", room="money", body={"text": "hi", "by": "Ada"})
    run("GET /api/v1/rooms", "")
    assert [s[3]["by"] for s in sent[:2]] == ["Ben", "Ben"] and sent[2][2] == {"by": "Overseer"}
    assert not run("POST /api/v1/rooms/{room}/words/{number}/answer", "Ben", room="money", number=1, yes=True)["ok"] and len(sent) == 3


def test_a_personal_room_is_seen_only_by_who_was_let_in_and_nothing_leaves_it(c):
    r = c.post("/api/v1/rooms", json={"name": "Family", "personal": True}).json()
    assert r["kind"] == "personal" and r["people"] == [] and "family" in names(c)
    assert "family" not in names(c, "Overseer") and c.get("/api/v1/rooms/family", params={"by": "Ada"}).status_code == 404 and "family" not in c.get("/api/v1/rooms/family", params={"by": "Ada"}).json()["detail"].split("There are:")[1]
    assert not write(c, "family", "Birthday of Mum on Friday").json()["waits"]                          # nobody is there who could answer
    assert not c.get("/api/v1/rooms/search", params={"q": "birthday", "by": "Overseer"}).json() and c.get("/api/v1/rooms/search", params={"q": "Mum friday"}).json()
    c.put("/api/v1/rooms/family", json={"let_in": ["Ada"]})
    assert inside(c, "family") == ["Ada"] and c.put("/api/v1/rooms/family", json={"let_in": ["Ben"], "by": "Ada"}).status_code == 403
    write(c, "family", "a word of Ada", by="Ada")
    with PlatformSession() as db:                                                                           # only Ada wrote, so the person did not ask for anything
        r = rooms.find(db, "family")
        rooms._add(db, r, rooms.OVERSEER, "x", "y", asks=True)
        db.commit()
    go(c, "family", says(pass_on=[{"room": "money", "by": "Ada", "text": "It is her birthday"}], rooms=[{"do": "let_in", "room": "", "about": "", "who": ["Ben"]}, {"do": "open", "room": "birthday", "about": "", "who": []}]))
    assert not c.get("/api/v1/rooms/money").json()["words"] and inside(c, "family") == ["Ada"] and "birthday" not in names(c)


def test_work_from_a_personal_room_is_not_told_elsewhere(c):
    from agentoodle.overseer import meeting

    c.post("/api/v1/rooms", json={"name": "family", "personal": True, "people": ["Ben"]})
    c.post("/api/v1/rooms/family/jobs", json={"task": "Find a present", "who": "Ben"})
    with PlatformSession() as db:
        t = next(t for t in db.scalars(select(Task)) if t.prompt == "Find a present")
        assert t.trigger_json["private"] and t.retain_memory is False
        ben, r = structure._Picture(db).agents, rooms.find(db, "family")
        ben = next(a for a in ben.values() if a.name == "Ben")
        t.status, t.result = "completed", {"final_output": "A blue scarf"}
        db.commit()
        assert "Find a present" not in json.dumps(meeting._record(db, ben), default=str) and "Find a present" in json.dumps(meeting._record(db, ben, str(r.id)), default=str)


def test_a_job_from_a_room_brings_its_result_there(c):
    write(c, "money", "@Ben add it up, please")
    assert go(c, "money", says(work=[{"task": "Add up the invoices", "by": "Ben", "ordered_in": 1}], said=[{"who": "Ben", "text": "I begin.", "answers": 1}])) == 1
    got = c.get("/api/v1/rooms/money").json()
    job = got["jobs"][0]
    assert job["by"] == "Ben" and got["words"][-1]["begun"][0]["task_id"] == job["id"]
    with PlatformSession() as db:
        t = db.get(Task, UUID(job["id"]))
        assert t.trigger_json["by"] == "user" and t.trigger_json["type"] == "room" and len(t.agent_ids) == 1
        assert rooms.results(db) == 0
        t.status, t.result = "completed", {"final_output": "It is 42."}
        db.commit()
        assert rooms.results(db) == 1 and rooms.results(db) == 0
        db.commit()
    last = c.get("/api/v1/rooms/money").json()["words"][-1]
    assert (last["name"], last["text"], last["thread"]) == ("Ben", "It is 42.", None) and last["waits"]                          # the others look once whether something follows
    go(c, "money", says())
    write(c, "money", "We need the sums.", by="Ada")
    go(c, "money", says(work=[{"task": "Sums", "by": "Ada"}]))
    with PlatformSession() as db:                                                                           # agents wanted it: behind the person's own work, and Ada leads it
        from agentoodle.activities import is_background

        t = next(t for t in db.scalars(select(Task)) if t.prompt == "Sums")
        assert is_background(t) and t.trigger_json["led_by"] and not t.agent_ids


def test_opening_closing_and_one_name_for_one_room(c):
    assert c.post("/api/v1/rooms", json={"name": "Laptop purchase", "about": "which one", "people": ["Money", "Tinkerer"]}).status_code == 201
    assert set(inside(c, "laptop-purchase")[1:]) == {"Ada", "Ben", "Dov"}
    again = c.post("/api/v1/rooms", json={"name": "laptop_purchase"})
    assert again.status_code == 409 and "already" in again.json()["detail"]
    c.put("/api/v1/rooms/laptop-purchase", json={"send_out": ["Ben"]})
    c.put("/api/v1/rooms/money", json={"send_out": ["Ben"], "let_in": ["Dov"]})
    assert "Ben" not in inside(c, "laptop-purchase") and inside(c, "money")[1:] == ["Ada", "Dov"]
    assert c.put("/api/v1/rooms/main", json={"closed": True}).status_code == 409 and c.delete("/api/v1/rooms/main").status_code == 409
    write(c, "main", "We need a talk of its own")
    go(c, "main", says(rooms=[{"do": "open", "room": "New office", "about": "where we sit", "who": ["Ada", "Cleo"]}, {"do": "open", "room": "money", "about": "", "who": []}, {"do": "close", "room": "laptop-purchase", "about": "", "who": []}]))
    assert "new-office" in names(c) and "laptop-purchase" not in names(c) and "Not done: There is a room #money already" in c.get("/api/v1/rooms/main").json()["words"][-1]["text"]
    assert c.delete("/api/v1/rooms/new-office").json() == {"deleted": "new-office"} and "new-office" not in names(c)


def test_unread_search_and_long_talks(c):
    long = "word " * 4000 + "<script>alert(1)</script>"
    for n in range(rooms.NEWEST + 20):
        write(c, "money", f"note {n}" if n else long, by="Ada")
    row = next(r for r in c.get("/api/v1/rooms").json() if r["name"] == "money")
    got = c.get("/api/v1/rooms/money").json()
    assert row["new"] == rooms.NEWEST + 20 and got["more"] and len(got["words"]) == rooms.NEWEST
    first = c.get("/api/v1/rooms/money", params={"before": got["words"][0]["number"]}).json()
    assert len(first["words"]) == 20 and first["words"][0]["text"] == long and not first["more"]
    c.post("/api/v1/rooms/money/seen", json={"to": got["words"][-1]["number"]})
    assert next(r for r in c.get("/api/v1/rooms").json() if r["name"] == "money")["new"] == 0
    with PlatformSession() as db:                                            # the old ones were looked at long ago
        for w in db.scalars(select(rooms.RoomWord).where(rooms.RoomWord.number <= 90)):
            w.asks = ""
        db.commit()
    ask = says(each=[{"look_up": "alert"}, {"said": [{"who": "Ada", "text": "Found.", "answers": 0}]}])
    go(c, "money", ask)
    assert ask.asked[0]["earlier_words_not_shown"] == 20 and ask.asked[1]["found_in_earlier_talk"][0]["text"] == long


def test_names_with_an_at(c):
    with PlatformSession() as db:
        ada, ben, cleo, dov = (next(str(a.id) for a in db.scalars(select(Agent)) if a.name == n) for n in ("Ada", "Ben", "Cleo", "Dov"))
        assert rooms.tagged(db, "@head of money please look") == ([ada], []) and rooms.tagged(db, "mail me at x@ada.com") == ([], [])
        assert rooms.tagged(db, "@The Machines and @Ben, @all") == ([cleo, dov, ben, "all"], []) and rooms.tagged(db, "@Zed.") == ([], ["Zed"])


def test_the_overseer_writes_there_by_voice_and_knows_what_waits(c):
    from agentoodle.overseer import at_once

    did = asyncio.run(at_once.carry_out([{"what": "write_in_room", "which": "#money", "could_also_be": [], "title": "@Ada how much is left?"}, {"what": "write_in_room", "which": "cellar", "could_also_be": [], "title": "x"}], PlatformSession))
    assert did[0]["ok"], did
    assert not did[1]["ok"] and "#money" in did[1]["error"]
    assert c.get("/api/v1/rooms/money").json()["words"][0]["key"] == "overseer"
    with PlatformSession() as db:
        r = rooms.find(db, "money")
        rooms.write(db, r, "We buy it", rooms.OVERSEER, decided={"what": "We buy it", "for_the_person": "Yes or no?"})
        db.commit()
        assert next(x for x in rooms.at_hand(db) if x["room"] == "money")["waits_for_the_person"] == ["Yes or no?"]
        ada = next(a for a in db.scalars(select(Agent)) if a.name == "Ada")
        assert "#money (sums)" in rooms.of(db, ada) and "#the-machines" not in rooms.of(db, ada)


def test_a_check_nobody_made_is_not_told_and_nothing_is_decided_on_it(c):
    write(c, "money", "The disk of 1 TB is full. What do we do?")
    lie = {"said": [{"who": "Ben", "text": "Done, I checked: 310 GB are old.", "answers": 1}], "decided": [{"what": "Delete the folder", "why": "Ben checked", "who": ["Ben"], "next": "Ben deletes", "for_the_person": "", "instead_of": 0}]}
    nowhere = [{"sentence": "310 GB are old", "who": "Ben", "where": "", "kind": "as_done"}, {"sentence": "I would delete them", "who": "Ada", "where": "", "kind": "view"}]
    ask = says(each=[lie, {"said": [{"who": "Ben", "text": "Nobody has looked yet.", "answers": 1}]}], checks=[[{"sentence": "310 GB are old", "who": "Ben", "where": "", "kind": "as_done"}, {"sentence": "I would delete them", "who": "Ada", "where": "", "kind": "view"}]])
    go(c, "money", ask)
    got = c.get("/api/v1/rooms/money").json()
    assert [w["text"] for w in got["words"]][1:] == ["Nobody has looked yet."] and not got["decided"] and "310 GB are old" in ask.asked[1]["note"]
    write(c, "money", "And now?")
    with pytest.raises(ValueError):
        go(c, "money", says(each=[lie, *[{**lie, "work": [{"task": "Delete", "by": "Ben", "ordered_in": 1}]}] * 3], checks=[[{**nowhere[0], "sentence": "Done, I checked: 310 GB are old."}]] * 4))              # it holds to it: nothing is decided or begun on it
    got = c.get("/api/v1/rooms/money").json()
    assert not got["decided"] and not got["jobs"] and got["words"][-1]["text"] == "And now?"
    write(c, "money", "The disk?")
    ask = says(said=[{"who": "Ben", "text": "It is full.", "answers": 0}])
    go(c, "money", ask)
    assert len(ask.asked) == 1                                                       # what really stands there is asked only once


def test_what_agents_think_up_is_no_order_of_the_person(c):
    from agentoodle import taint
    from agentoodle.core import talk

    write(c, "money", "Decide what we do about the full disk.")
    go(c, "money", says(work=[{"task": "Delete the old backups", "by": "Ben", "ordered_in": 0}, {"task": "Look how full it is", "by": "Ben", "ordered_in": 1}, {"task": "Delete it all", "by": "Ben", "ordered_in": 77}]))
    with PlatformSession() as db:
        some = {t.prompt: t for t in db.scalars(select(Task))}
        for own in ("Delete the old backups", "Delete it all"):
            assert talk.agents_own(some[own]) and talk.request(db, some[own]).startswith("The owner has NOT asked for this") and taint._owners_words(db, some[own]) == ""
        t = some["Look how full it is"]
        assert not talk.agents_own(t) and talk.request(db, t).startswith("The owner said: Decide what we do about the full disk.") and taint._owners_words(db, t) == "decide what we do about the full disk."


def test_who_is_asked_by_a_colleague_gets_the_word_too(c):
    write(c, "money", "@Ada decide with Ben")
    go(c, "money", says(said=[{"who": "Ada", "text": "@Ben what do you think?", "answers": 1}]))
    with PlatformSession() as db:
        w = db.scalar(select(rooms.RoomWord).where(rooms.RoomWord.number == 2))
        assert w.asks == "open" and w.payload["person_waits"]                                          # the person waits for what comes of it: it goes on at once
    ask = says(said=[{"who": "Ben", "text": "@Ada the small one.", "answers": 2}, {"who": "Ada", "text": "So be it.", "answers": 2}])
    go(c, "money", ask)
    assert [n["who"] for n in ask.asked[0]["new"]] == ["Ada"] and not c.get("/api/v1/rooms/money").json()["busy"]


def test_memory_finds_what_was_said_in_rooms_and_a_department_named_elsewhere_hears_it(c):
    write(c, "money", "The printer jams", by="Ada")
    write(c, "the-machines", "Our advice for the printer: a new one.", by="Cleo")
    write(c, "the-machines", "Lunch is at one.", by="Cleo")
    assert [x["says"] for x in rooms.recalled("what was decided about the printer in the machines room")] == ["Our advice for the printer: a new one.", "The printer jams"]
    with PlatformSession() as db:
        ben = db.scalar(select(Agent.id).where(Agent.name == "Ben"))
    assert [x["room"] for x in rooms.recalled("printer", ben)] == ["#money"] and rooms.recalled("") == []
    write(c, "money", "Tell the others")
    go(c, "money", says(said=[{"who": "Ada", "text": "@The Machines please note: no new printer this month.", "answers": 0, "wants_answer": False}]))
    there = c.get("/api/v1/rooms/the-machines").json()["words"][-1]
    assert there["from"]["name"] == "money" and "no new printer" in there["text"]


def test_an_advice_they_agree_on_can_be_answered_with_yes(c):
    write(c, "money", "Repair or new? What do you advise?")
    go(c, "money", says(said=[{"who": "Ben", "text": "A new one.", "answers": 0, "wants_answer": False}], advised={"what": "Buy a new printer", "why": "It jams", "who": ["Ada", "Ben"], "question": "Shall it be a new one?"}))
    got = c.get("/api/v1/rooms/money").json()["decided"]
    assert [(d["what"], d["for_the_person"]) for d in got] == [("Buy a new printer", "Shall it be a new one?")]


def test_who_is_named_in_a_room_they_are_not_in_reads_it_in_their_own(c):
    write(c, "money", "We buy a printer")
    go(c, "money", says(said=[{"who": "Ben", "text": "@Cleo @Ada be ready for it.", "answers": 0, "wants_answer": False}]))
    there = c.get("/api/v1/rooms/the-machines").json()["words"]
    assert [w["text"] for w in there] == ["@Cleo @Ada be ready for it."] and there[0]["from"]["name"] == "money"


def test_only_the_invented_sentence_is_taken_out(c):
    write(c, "money", "Does finance have to know?")
    words = {"said": [{"who": "Ben", "text": "Yes. I order it today. Ada can note it.", "answers": 0, "wants_answer": False}], "decided": [{"what": "Finance knows", "why": "It pays", "who": ["Ben"], "next": "", "for_the_person": "", "instead_of": 0}]}
    empty = [{"sentence": "I order it today.", "who": "Ben", "where": "", "kind": "promised"}]
    go(c, "money", says(each=[words, words], checks=[empty, empty]))
    got = c.get("/api/v1/rooms/money").json()
    assert got["words"][1]["text"] == "Yes. Ada can note it." and [d["what"] for d in got["decided"]] == ["Finance knows"]
