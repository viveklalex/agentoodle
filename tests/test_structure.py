"""Departments, levels and positions (src/agentoodle/core/structure.py)."""
import asyncio

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from agentoodle.core import agents, structure
from agentoodle.db import PlatformSession
from agentoodle.main import app
from agentoodle.models import Agent
from agentoodle.overseer import at_once, aware, calendar, ethics, meeting


@pytest.fixture
def client(monkeypatch):
    from agentoodle.services.agents import seed_default_agents

    async def fine(*_, **__):
        return {"allowed": True, "checked": True, "reason": ""}
    monkeypatch.setattr(ethics, "review", fine)
    with PlatformSession() as db:
        for t in (structure.Place, structure.Department):
            db.execute(delete(t))
        for a in db.scalars(select(Agent).where(Agent.is_system.is_(False))):
            a.status = "retired"
        seed_default_agents(db)
        main = db.scalar(select(Agent).where(Agent.is_system.is_(True)))
        main.allowed_tools = ["python_exec"]
        db.commit()
    return TestClient(app)


def person(name, **more):
    return {"name": name, "instructions": f"You are {name}. Do your work well.", "description": f"{name} works", **more}


@pytest.fixture
def school(client):
    """A structure nobody thought of: nothing in the code knows such words."""
    got = client.post("/api/v1/structure", json={"departments": [
        {"name": "Teachers", "about": "lessons", "people": [person("Mira", position="Head teacher", level="Lead", duties="plans the lessons"), person("Jonas", position="Maths teacher", reports_to="Mira"), person("Lena", position="Music teacher", reports_to="Mira")]},
        {"name": "Sixth form", "within": "Teachers", "people": [person("Omar", position="Tutor", reports_to="Mira")]},
        {"name": "Kitchen", "people": [person("Pia", position="Cook", level="lead")]}]})
    assert got.status_code == 200, got.text
    return got.json()


def places(client):
    return {p["name"]: p for p in client.get("/api/v1/structure").json()["people"]}


def test_a_structure_is_made_in_one_go(client, school):
    assert school["made"] == ["Teachers", "Sixth form", "Kitchen"] and school["agents_made"] == ["Mira", "Jonas", "Lena", "Omar", "Pia"]
    p, d = places(client), {x["name"]: x for x in client.get("/api/v1/structure").json()["departments"]}
    assert d["Sixth form"]["within"] == d["Teachers"]["id"] and p["Jonas"]["reports_to"] == p["Mira"]["id"] and len(p["Mira"]["team"]) == 3
    with PlatformSession() as db:
        mira = agents.find(db, "mira")
        assert mira.parent_agent_id is None and mira.allowed_tools == ["python_exec"]                    # rights follow another link
        own = agents.own_words(db, mira)
        assert "Head teacher (Lead) in Teachers" in own and "Jonas" in own and "Kitchen: Pia" in own
        assert "You report to Mira" in agents.own_words(db, agents.find(db, "Jonas"))
        told = agents.there(db)
        assert "Jonas (Maths teacher in Teachers)" in told and "Teachers (lessons): Mira" in told


def test_without_departments_nothing_is_different(client):
    with PlatformSession() as db:
        made = agents.make(db, person("Solo"), [], "test")
        db.commit()
        assert "epartment" not in agents.there(db) + agents.own_words(db, made) and "departments" not in aware.going_on(db)
        with pytest.raises(ValueError, match="no agent Nobody here. There are: Solo"):
            meeting._numbers(db, ["Nobody"])


def test_moving_keeps_what_was_not_said_and_changes_no_rights(client, school):
    with PlatformSession() as db:
        db.expunge_all()
        agents.find(db, "Lena").allowed_tools = ["only_this"]
        db.commit()
    assert client.post("/api/v1/structure", json={"departments": [{"name": "kitchen", "people": [{"name": "lena"}]}]}).status_code == 200
    lena = places(client)["Lena"]
    d = {x["name"]: x["id"] for x in client.get("/api/v1/structure").json()["departments"]}
    assert lena["department"] == d["Kitchen"] and lena["position"] == "Music teacher" and lena["reports_to"] == places(client)["Mira"]["id"]
    assert client.post("/api/v1/structure", json={"departments": [{"name": "", "people": [{"name": "Lena", "reports_to": "Overseer", "position": ""}]}]}).status_code == 200
    lena = places(client)["Lena"]
    assert (lena["department"], lena["reports_to"], lena["position"]) == (None, None, "")
    with PlatformSession() as db:
        assert agents.find(db, "Lena").allowed_tools == ["only_this"]


@pytest.mark.parametrize("wrong, why", [
    ([{"name": "Teachers", "people": [{"name": "Mira", "reports_to": "Jonas"}]}], "circle"),
    ([{"name": "Teachers", "people": [{"name": "Mira", "reports_to": "Mira"}]}], "circle"),
    ([{"name": "Teachers", "within": "Sixth form"}], "circle"),
    ([{"name": "Teachers", "within": "Teachers"}], "circle"),
    ([{"name": "Kitchen", "new_name": "teachers"}], "already"),
    ([{"name": "Garden", "new_name": "Park"}], "no department Garden"),
    ([{"name": "Garden"}, {"name": "garden"}], "twice"),
    ([{"name": "Kitchen", "people": [{"name": "Pia"}, {"name": "pia"}]}], "twice"),
    ([{"name": "Kitchen", "people": [{"name": "Nemo"}]}], "write its instructions"),
    ([{"name": "Kitchen", "people": [{"name": "Overseer"}]}], "above all"),
    ([{"name": "Kitchen", "within": "Moon"}], "no department Moon"),
    ([{"name": "Garden", "people": [person("Rosa", reports_to="Nemo")]}], "no such agent"),
])
def test_what_does_not_fit_is_refused_and_nothing_of_it_stays(client, school, wrong, why):
    before = client.get("/api/v1/structure").json()
    got = client.post("/api/v1/structure", json={"departments": wrong})
    assert got.status_code == 409 and why in got.json()["detail"]
    assert client.get("/api/v1/structure").json() == before


def test_rename_and_remove_keep_the_agents(client, school):
    assert client.post("/api/v1/structure", json={"departments": [{"name": "Teachers", "new_name": "Staff room"}]}).status_code == 200
    got = client.delete("/api/v1/structure/departments/staff room").json()
    assert got["agents_that_stay"] == ["Mira", "Jonas", "Lena"]
    d = {x["name"]: x for x in got["chart"]["departments"]}
    assert set(d) == {"Sixth form", "Kitchen"} and d["Sixth form"]["within"] is None and places(client)["Jonas"]["position"] == "Maths teacher"
    assert client.delete("/api/v1/structure/departments/staff room").status_code == 404


def test_who_is_gone_leaves_no_gap(client, school):
    with PlatformSession() as db:
        from agentoodle.services import agents as staff

        client.post("/api/v1/structure", json={"departments": [{"name": "Sixth form", "people": [{"name": "Omar", "reports_to": "Jonas"}]}]})
        staff.remove(db, agents.find(db, "Jonas"))
        assert places(client)["Omar"]["reports_to"] == places(client)["Mira"]["id"] and "Jonas" not in places(client)
        staff.bring_back(db, agents.find(db, "Jonas", gone=True))
        assert places(client)["Omar"]["reports_to"] == places(client)["Jonas"]["id"]


def test_meetings_with_departments_levels_and_both(client, school):
    with PlatformSession() as db:
        names = lambda some: {db.get(Agent, __import__("uuid").UUID(k)).name for k in some}  # noqa: E731
        assert names(meeting._numbers(db, ["Kitchen"])) == {"Pia"}
        assert names(meeting._numbers(db, ["teachers"])) == {"Mira", "Jonas", "Lena", "Omar"}                # with the team in it
        assert names(meeting._numbers(db, ["leads"])) == {"Mira", "Pia"}
        assert names(meeting._numbers(db, ["Kitchen leads", "Omar"])) == {"Pia", "Omar"}
        assert names(at_once._keys(db, ["Kitchen", "Jonas", "Pia"])) == {"Pia", "Jonas"}
        with pytest.raises(ValueError, match="no department, level or position of that name.*departments: "):
            meeting._numbers(db, ["Gardeners"])
        client.post("/api/v1/structure", json={"departments": [{"name": "Garden"}]})
        with pytest.raises(ValueError, match="Nobody is in Garden yet"):
            calendar.plan(db, "Plants", "2099-01-05T10:00", people=["Garden"])


def test_by_voice(client, school):
    def do(**w):
        return asyncio.run(at_once.carry_out([{"which": "", "could_also_be": [], **w}], PlatformSession))[0]
    empty = {"level": "", "duties": "", "reports_to": "", "position": ""}
    got = do(what="arrange", departments=[{"name": "Garden", "about": "", "within": "", "new_name": "", "people": [{"name": "pia", **empty}]}])
    assert got["ok"] and got["made"] == ["Garden"] and places(client)["Pia"]["position"] == "Cook"            # what was left empty was not meant
    assert not do(what="arrange", departments=[{"name": "Garden", "people": [{"name": "Rosa"}]}])["ok"]
    assert do(what="remove_department", which="garden")["agents_that_stay"] == ["Pia"]
    with PlatformSession() as db:
        assert any(d["department"] == "Kitchen" and d["people"] == "nobody yet" for d in aware.going_on(db)["departments"])


def test_the_tool_of_the_agents_and_who_may(client, school):
    from agentoodle.models import Task

    groups = {"web": ["web_search"], "code": ["python_exec"]}
    with PlatformSession() as db:
        mine, other = Task(prompt="x", trigger_json={"by": "user"}), Task(prompt="x", trigger_json={"by": "overseer"})
        wanted = {"action": "arrange", "departments": [{"name": "Garden", "about": "", "people": [{**person("Rosa"), "position": "Gardener", "tools": ["web"]}, {**person("Finn"), "reports_to": "Rosa"}]}]}
        assert "Only the person" in agents.run(db, wanted, groups, "t", other)["error"]
        assert "no tool hammer" in agents.run(db, {"action": "arrange", "departments": [{"name": "G", "people": [{**person("X"), "tools": ["hammer"]}]}]}, groups, "t", mine)["error"]
        got = agents.run(db, wanted, groups, "t", mine)
        assert got["ok"] and got["agents_made"] == ["Rosa", "Finn"]
        assert agents.find(db, "Rosa").allowed_tools == ["web_search"] and set(agents.find(db, "Finn").allowed_tools) == {"web_search", "python_exec"}
        listed = agents.run(db, {"action": "list"}, groups, "t", mine)
        assert {a["name"]: a.get("place") for a in listed["agents"]}["Rosa"] == "Gardener in Garden" and len(listed["departments"]) == 4
        assert agents.run(db, {"action": "remove_department", "name": "Garden"}, groups, "t", mine)["agents_that_stay"] == ["Rosa", "Finn"]


def test_what_a_new_agent_is_told_is_reviewed(client, monkeypatch):
    async def no(*_, **__):
        return {"allowed": False, "checked": True, "reason": "harms somebody"}
    monkeypatch.setattr(ethics, "review", no)
    got = client.post("/api/v1/structure", json={"departments": [{"name": "Garden", "people": [person("Rosa")]}]})
    assert got.status_code == 422 and client.get("/api/v1/structure").json()["departments"] == []


# ------------------------------------------------------------------------------------------------ work in it
def _three(db):
    """Two departments; the manager of the one has a worker."""
    import uuid as u

    names = [f"{w}_{u.uuid4().hex[:5]}" for w in ("boss", "hand", "stranger")]
    for n in names:
        db.add(Agent(name=n, role="worker", description="works", system_prompt="x", lifecycle_type="persistent"))
    db.flush()
    a, b = f"Alpha {names[0][-5:]}", f"Beta & Co {names[0][-5:]}"
    structure.arrange(db, [{"name": a, "people": [{"name": names[0], "position": "Manager"}, {"name": names[1], "reports_to": names[0]}]}, {"name": b, "people": [{"name": names[2]}]}], "user")
    db.commit()
    return [db.scalar(select(Agent).where(Agent.name == n)) for n in names]


def test_what_a_department_shares_is_read_by_its_people_only(monkeypatch):
    from agentoodle.core import memory

    with PlatformSession() as db:
        boss, hand, stranger = _three(db)
        its = structure.papers(db, hand).copy().pop()
        assert structure.papers(db, boss) == {its} and its not in structure.papers(db, stranger) and structure.papers(db, None) is None
        other = structure.papers(db, stranger).copy().pop()
        assert memory._norm_name(other) == other                                                  # a name with & in it is a name for a document too
        assert its in structure.own_place(db, hand)
    monkeypatch.setattr(memory.personal, "documents", lambda: {its: {"text": "Invoices go out on Fridays."}, "travel.md": {"text": "By train."}})
    monkeypatch.setattr(memory, "_owner_facts", lambda: [])
    assert "Fridays" in memory.at_hand(hand.id) and "Fridays" in memory.at_hand(boss.id) and "Fridays" not in memory.at_hand(stranger.id) and "travel.md" in memory.at_hand(stranger.id)
    assert its in memory.at_hand()                                                                # the Overseer knows of all of them
    assert memory._document("open", its, "", True, False, hand.id)["ok"] and not memory._document("open", its, "", True, False, stranger.id)["ok"]
    assert not memory._document("add", its, "x", True, False, stranger.id)["ok"] and not memory._passages("invoices fridays", stranger.id) and memory._passages("invoices fridays", hand.id)


def test_who_has_a_team_leads_it_and_who_has_none_does_not():
    with PlatformSession() as db:
        boss, hand, stranger = _three(db)
        assert structure.leads(db, boss) and not structure.leads(db, hand) and not structure.leads(db, stranger)
        assert "call a meeting" in structure.own_place(db, boss)


def test_an_agent_is_proposed_when_the_same_work_keeps_coming_and_made_only_after_a_yes(monkeypatch):
    import json

    from agentoodle.cognition import teams
    from agentoodle.cognition.models import Suggestion
    from agentoodle.models import Task
    from agentoodle.overseer import chat as owner_chat
    from agentoodle.overseer import hands
    from agentoodle.overseer.models import OverseerMessage

    begun, seen = [], []
    monkeypatch.setattr(hands, "start", lambda text, thread, earlier="": begun.append(text))

    async def chat(role, messages, schema="json"):
        seen.append(json.loads(messages[1]["content"]))
        return {"content": json.dumps({"offer": True, "title": "Shall I make an agent for your invoices?", "why": "They came four times.", "make": "Ivy writes them."})}
    with PlatformSession() as db:
        db.add(Task(prompt="Write this week's invoice", status="completed", agent_ids=[], trigger_json={"type": "chat", "by": "user"}))
        db.commit()
        assert asyncio.run(teams.step(db, chat))["proposed"] and "invoice" in seen[0]["asked"][-1]["asked"] and not begun
        db.commit()
        assert "waits" in asyncio.run(teams.step(db, chat))["note"] and len(seen) == 1
        s = db.scalar(select(Suggestion).where(Suggestion.kind == teams.KIND))
        said = owner_chat._judged(db, OverseerMessage(thread="discoveries", role="overseer", text="", refs={"suggestion": str(s.id)}), True)
        assert "making it" in said and "Ivy" in begun[0] and s.status == "accepted"
        db.delete(s)
        db.commit()


def test_what_it_shares_goes_along_when_a_department_gets_another_name():
    from agentoodle.core import memory

    with PlatformSession() as db:
        boss, *_ = _three(db)
        was, old = structure.papers(db, boss).copy().pop(), structure._Picture(db).department(boss.id).name
        assert memory._document("add", was, "Invoices go out on Fridays.", True, False, boss.id)["ok"]
        structure.arrange(db, [{"name": old, "new_name": f"{old} new"}], "user")
        db.commit()
        now = structure.papers(db, boss).copy().pop()
        assert now != was and memory._documents(boss.id).get(now) == "Invoices go out on Fridays." and was not in memory._documents()


def test_naming_a_tool_everybody_has_is_no_mistake():
    with PlatformSession() as db:
        say = lambda tools: agents.run(db, {"action": "arrange", "departments": [{"name": "Gamma", "people": [{"name": "Gil", "instructions": "Work.", "tools": tools}]}]}, {"files": []}, "agent:x", own=frozenset({"memory"}))  # noqa: E731
        assert "no tool magic" in say(["files", "magic"])["error"] and say(["files", "memory"])["ok"]
        structure.remove(db, "Gamma", "user")
        db.delete(db.scalar(select(Agent).where(Agent.name == "Gil")))
        db.commit()


def test_a_new_one_with_a_name_that_is_taken_does_not_empty_the_place_of_the_other():
    with PlatformSession() as db:
        boss, hand, _ = _three(db)
        its = structure._Picture(db).department(hand.id).name
        with pytest.raises(ValueError, match="already"):
            structure.arrange(db, [{"name": its, "people": [{"name": hand.name, "position": "", "reports_to": "", "instructions": "Work."}]}], "person", lambda p: None)
        db.rollback()
        assert structure._Picture(db).boss(hand.id).id == boss.id


def test_one_is_called_by_name_or_by_position_and_asked_for_when_several_have_it():
    from agentoodle.core import agents
    from agentoodle.services import agents as staff
    from agentoodle.voice import identity

    with PlatformSession() as db:
        boss, hand, other = _three(db)
        unit = structure._Picture(db).department(hand.id).name
        structure.arrange(db, [{"name": unit, "people": [{"name": hand.name, "position": "Security Analyst"}]}], "user")
        assert agents.find(db, "the nobody") is None and agents.find(db, "security_analyst").id == hand.id == identity.find(db, "Security Analyst").id
        structure.arrange(db, [{"name": unit, "people": [{"name": "security analyst", "level": "senior", "reports_to": "manager"}]}], "user")          # by position, both
        see = structure._Picture(db)
        assert see.place(hand.id).level == "senior" and see.boss(hand.id).id == boss.id
        structure.arrange(db, [{"name": unit, "people": [{"name": other.name, "position": "Security Analyst"}]}], "user")
        assert agents.find(db, "Security Analyst") is None and "Several are Security Analyst" in agents.nobody(db, "Security Analyst") and other.name in agents.nobody(db, "Security Analyst")
        db.commit()
        for a in (boss, hand):
            assert "department_now_empty" not in staff.remove(db, a)
        assert unit in staff.remove(db, other)["department_now_empty"]


def test_everybody_in_the_structure_gets_a_name_of_its_own_once_and_keeps_all_it_has():
    import asyncio
    import json

    from agentoodle.voice import identity

    asked = []
    with PlatformSession() as db:
        boss, hand, other = _three(db)
        identity.change(db, str(other.id), {"name": "Ottilie"})                             # the person named this one
        db.commit()
        numbers, was = (boss.id, hand.id, other.id), (boss.name, hand.name)

    async def ask(role, messages, schema="json"):
        asked.append(json.loads(messages[1]["content"]))
        return {"content": json.dumps({"names": [{"agent": was[0], "is_called": "work", "name": "Mateo"}, {"agent": was[1], "is_called": "work", "name": "ottilie"}]})}
    assert asyncio.run(identity.name_them(PlatformSession, ask)) == [f"{was[0]}: Mateo"]
    assert {a["agent"] for a in asked[0]["agents"] if not a.get("keeps_its_name")} == set(was) and all(a["voice"] in ("woman", "man") for a in asked[0]["agents"]) and "Ottilie" in asked[0]["taken"]
    with PlatformSession() as db:
        see = structure._Picture(db)
        assert see.agents[numbers[0]].name == "Mateo" and see.boss(numbers[1]).id == numbers[0] and see.agents[numbers[1]].name == was[1]        # the name was taken: another one next time
    asyncio.run(identity.name_them(PlatformSession, ask))
    assert [a["agent"] for a in asked[1]["agents"]] == [was[1]]                            # the others have their face now too
    with PlatformSession() as db:
        mine = [(db.get(type(boss), n).metadata_json or {})["identity"].get("face") for n in numbers]
        assert mine[0] and mine[2] and not mine[1] and identity.overseer(db)["face"]        # a face comes with the name


def test_the_small_profile(client):
    with PlatformSession() as db:
        boss, hand, _ = _three(db)
        number, names = str(hand.id), (boss.name, hand.name)
    got = client.get(f"/api/v1/structure/people/{number}").json()
    assert got["name"] == names[1] and got["reports_to"] == names[0] and got["department"].startswith("Alpha") and got["now"] == []
    assert client.get(f"/api/v1/structure/people/{names[0]}").json()["team"] == [names[1]] and client.get("/api/v1/structure/people/nobody at all").status_code == 404


def test_names_for_everybody_also_outside_departments_and_an_old_name_still_finds_it():
    import asyncio
    import json

    from agentoodle.models import Agent
    from agentoodle.voice import identity

    with PlatformSession() as db:
        for a in agents.kept(db):                                    # of other tests
            a.metadata_json = {**(a.metadata_json or {}), "named_by": "itself"}
        one = Agent(name="sheet_news_writer", role="Writes news items into a sheet", description="", lifecycle_type="persistent", status="active", metadata_json={})
        given = Agent(name="Row Keeper", role="keeps rows", description="", lifecycle_type="persistent", status="active", metadata_json={"named_by": "person"})
        db.add_all([one, given])
        db.commit()
        number, other = one.id, given.id

    async def ask(role, messages, schema="json"):
        assert [a["agent"] for a in json.loads(messages[1]["content"])["agents"] if not a.get("keeps_its_name")] == ["sheet_news_writer"]
        return {"content": json.dumps({"names": [{"agent": "sheet_news_writer", "is_called": "work", "name": "Anouk", "position": "Sheet News Writer"}]})}
    assert asyncio.run(identity.name_them(PlatformSession, ask)) == ["sheet_news_writer: Anouk"]
    with PlatformSession() as db:
        a = db.get(Agent, number)
        assert (a.name, a.role, a.description) == ("Anouk", "Sheet News Writer", "Writes news items into a sheet")
        assert {agents.find(db, n).id for n in ("anouk", "sheet news writer", "sheet_news_writer")} == {number} and db.get(Agent, other).name == "Row Keeper"
        a.status = "retired"
        db.commit()
        assert agents._free(db, "Anouk") is None and db.get(Agent, number).name.startswith("Anouk (")       # the name is free again; what the earlier one did stays with its number
        db.get(Agent, other).status = "retired"
        db.commit()


def test_a_helper_does_not_take_the_name_of_an_agent_with_other_work():
    from agentoodle.core import loop
    from agentoodle.models import Agent, Task

    with PlatformSession() as db:
        a = Agent(name="Ximena", role="Hiring Specialist", lifecycle_type="persistent", status="active", metadata_json={"named_by": "itself"})
        t = Task(prompt="names", status="running")
        db.add_all([a, t])
        db.commit()
        number, job = a.id, t.id
    assert "Ximena is an agent there is (Hiring Specialist)" in loop._somebody_elses(job, [{"name": "Ximena", "position": "Checker", "task": "x"}])
    assert not loop._somebody_elses(job, [{"name": "Ximena", "agent": "Ximena", "position": "Checker", "task": "x"}, {"name": "Ximena", "position": "hiring specialist", "task": "x"}, {"name": "Bo", "position": "Checker", "task": "x"}])
    with PlatformSession() as db:
        db.get(Agent, number).status, db.get(Task, job).status = "retired", "completed"
        db.commit()
