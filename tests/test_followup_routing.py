"""The model decides once what becomes of a message, and nothing overrules it."""
from __future__ import annotations

import asyncio
import json

import pytest

from agentoodle.llm import decider

def _says(monkeypatch, *replies):
    """The model's replies in order: a text, or the tools it calls ({name: arguments}); what it was asked is kept."""
    asked, left = [], list(replies)

    class Fake:
        async def chat(self, messages, **kw):
            asked.append((json.loads(json.dumps(messages)), kw))
            said = left.pop(0)
            return {"content": said} if isinstance(said, str) else {"content": "", "tool_calls": [{"function": {"name": n, "arguments": a}} for n, a in said.items()]}
    monkeypatch.setattr(decider, "OllamaClient", Fake)
    monkeypatch.setattr(decider, "configured_decision_model", lambda db: "fake")
    return asked


def _decide(prompt, talk=(), db=None, **k):
    return asyncio.run(decider.decide_intent(prompt, list(talk), "", {"followup": bool(talk)}, db=db, **k))


TALK = [{"role": "user", "content": "compare three shops"}, {"role": "assistant", "content": "Robocraze 20,045, Geekobot 20,999"}]


def test_an_answer_is_one_call_and_the_conversation_is_known(monkeypatch):
    asked = _says(monkeypatch, "Geekobot, 954 rupees more.")
    d = _decide("which was the second cheapest, and how much more?", TALK)
    assert (d.intent, d.reply, len(asked)) == ("answer", "Geekobot, 954 rupees more.", 1) and "20,999" in str(asked[0][0]) and not asked[0][1].get("max_tokens")


@pytest.mark.parametrize("intent", decider.INTENTS[1:])
def test_what_the_model_hands_over_goes_there(monkeypatch, intent):
    """It said "this was found a minute ago, just answer", and a rule beside it made a job of it (2026-12-25)."""
    name = "Morning news" if intent == "workflow" else ""
    asked = _says(monkeypatch, {"hand_over": {"to": intent, "workflow": name, "why": "Files have to be moved."}})
    d = _decide("do it", workflows={"Morning news": "collects AI news"})
    assert (d.intent, d.reply, d.reason, len(asked), d.hints["workflow"]) == (intent, "", "Files have to be moved.", 1, name)


def test_it_looks_for_itself_before_it_answers(monkeypatch):
    """Shown what old jobs had said it repeated them instead of working; not shown, it believed there was nothing (2026-12-25)."""
    from agentoodle.db import SessionLocal
    from agentoodle.integrations.platform import ask

    async def read(db, reader, name, args):
        return {"ok": True, "found": "Job: trip to Munnar, homestay near the bus stand"}

    async def fine(*a, **k):
        return {"verdict": "pass", "problems": []}

    async def account(db, question, history, **k):
        return {"message": f"Two mails about {question} in {k['places'][0]}", "looked": []}
    monkeypatch.setattr(ask, "_read", read)
    monkeypatch.setattr(ask, "answer", account)
    monkeypatch.setattr("agentoodle.orchestration.reviewer.review", fine)
    asked = _says(monkeypatch, {"work_memory_search": {"query": "Munnar"}, "look_into_account": {"account": "Mail (me@home.test)", "question": "Munnar"},
                                "calculate": {"expression": "17/100*2350"}}, "In a homestay.")
    with SessionLocal() as db:
        d = _decide("where did the plan want us to stay?", db=db, accounts=["Mail (me@home.test)"])
    names = [s["function"]["name"] for s in asked[0][1]["tools"]]
    assert {"hand_over", "work_memory_search", "job_status", "web", "look_into_account", "calculate", "clock", "catalog"} <= set(names) and "saved_about_person" not in names
    assert "homestay" not in str(asked[0][0]) and all(x in str(asked[1][0]) for x in ("homestay near", "Two mails about Munnar in Mail (me@home.test)", "399.5"))
    assert d.reply == "In a homestay." and [x["tool"] for x in d.hints["looked"]] == ["work_memory_search", "look_into_account", "calculate"]


def test_an_answer_from_what_was_looked_up_is_read_once_and_put_right_by_its_writer(monkeypatch):
    """A trip whose days did not add up to its total went out unread, because it was made in the chat and not by agents (2026-12-25)."""
    from agentoodle.db import SessionLocal
    from agentoodle.integrations.platform import ask
    from agentoodle.orchestration import reviewer

    async def read(db, reader, name, args):
        return {"ok": True, "found": "bus 188, room 1,400"}
    shown, verdicts = [], [{"verdict": "revise", "problems": ["The days add up to 5,522, not 7,822."], "fix": ""}, {"verdict": "pass", "problems": []}]

    async def review(client, request, answer, used, **k):
        shown.append((answer, used, k["part"]))
        return verdicts.pop(0)
    monkeypatch.setattr(ask, "_read", read)
    monkeypatch.setattr(reviewer, "review", review)
    asked = _says(monkeypatch, {"web": {"action": "search", "query": "bus fare"}}, "Total 7,822.", "Total 5,522.")
    with SessionLocal() as db:
        assert _decide("plan a trip", db=db).reply == "Total 5,522."
        assert shown[0][0] == "Total 7,822." and "room 1,400" in str(shown[0][1]) and shown[0][2] == "plan a trip" and "not 7,822" in asked[2][0][-1]["content"]
        _says(monkeypatch, {"web": {"action": "search", "query": "bus fare"}}, "Bus 188.")
        assert _decide("bus fare?", db=db).reply == "Bus 188." and len(shown) == 2          # nothing wrong: it goes out as it is
        _says(monkeypatch, {"calculate": {"expression": "2*3"}}, "6.")
        assert _decide("2*3?", db=db).reply == "6." and len(shown) == 2                     # a sum has nothing to read through


def test_work_that_was_only_offered_goes_to_the_agents_after_all(monkeypatch):
    """Asked to go on with a market study it read the files and asked "Shall I begin?" (2026-12-25)."""
    from agentoodle.db import SessionLocal
    from agentoodle.integrations.platform import ask
    from agentoodle.orchestration import reviewer

    async def read(db, reader, name, args):
        return {"ok": True, "found": "Day 3 planned: reviews"}

    async def review(client, request, answer, used, **k):
        return {"verdict": "revise", "problems": ["The study was not gone on with, only offered."], "fix": ""}
    monkeypatch.setattr(ask, "_read", read)
    monkeypatch.setattr(reviewer, "review", review)
    _says(monkeypatch, {"web": {"action": "search", "query": "x"}}, "Shall I begin?", {"hand_over": {"to": "job", "why": "Day 3 has to be done."}})
    with SessionLocal() as db:
        d = _decide("go on with the study", db=db)
    assert (d.intent, d.reply, d.reason) == ("job", "", "Day 3 has to be done.")
    assert [(f["tool"], f["result"]["found"]) for f in d.found] == [("web", "Day 3 planned: reviews")] and "found" not in d.as_dict()      # it goes with the work


def test_titles_say_that_something_is_there_and_not_what_it_says(monkeypatch):
    from agentoodle.db import SessionLocal
    from agentoodle.memory.work_graph import titles
    from agentoodle.models import Task

    with SessionLocal() as db:
        for kind in ("chat", "chat", "overseer"):
            db.add(Task(prompt=f"Compare kettles ({kind})", status="completed", trigger_json={"type": kind}, result={"final_output": "The Kestrel for 1,299"}))
        db.commit()
        there = titles(db, "Asia/Kolkata")
    assert there.count("job: Compare kettles (chat)") == 1 and "(overseer)" not in there and "1,299" not in there and "20" in there
    asked = _says(monkeypatch, "Hello.")
    _decide("hi", memory=there)
    assert "Compare kettles (chat)" in asked[0][0][0]["content"]


def test_what_was_really_done_stands_beside_what_was_written():
    """"Here is how to tidy the folder" was remembered as a folder that had been tidied (2026-12-25)."""
    from agentoodle.memory.work_graph import done

    assert "no tool was used" in done([])
    got = done([{"name": "mcp__computer_files__files", "arguments": {"action": "move", "path": "a.txt", "_caller": "x"}, "result": {"ok": True}},
                {"name": "document_write", "arguments": {"text": "x" * 900}, "result": {"ok": False, "error": "no"}}])
    assert got[0] == "files(action=move, path=a.txt)" and got[1].startswith("document_write(text=xxx") and got[1].endswith("…) FAILED") and len(got[1]) < 220


def test_it_says_that_it_remembers_only_what_was_saved(monkeypatch):
    async def learned():
        return {"name": "Mira"}

    async def go():
        return await decider.decide_intent("call me Mira", [], "", {}, learning=asyncio.create_task(learned()))
    asked = _says(monkeypatch, {"saved_about_person": {}}, "Mira it is.")
    assert asyncio.run(go()).reply == "Mira it is." and "name: Mira" in str(asked[1][0])


def test_without_a_word_from_the_model_nothing_is_started(monkeypatch):
    _says(monkeypatch, "", "")
    assert _decide("x").intent == "unavailable"
    _says(monkeypatch)
    assert _decide("x").intent == "unavailable"


def _chat(monkeypatch, intent, hints=None, **parts):
    """The chat with a decision that is made already; `parts` stand in for what it may lead to."""
    from fastapi.testclient import TestClient

    from agentoodle import chatcaps
    from agentoodle.api.routes import chat
    from agentoodle.knowledge import analysis
    from agentoodle.main import app

    went, knew = [], {}

    def step(name, gives):
        async def run(*a, **k):
            went.append(name)
            knew[name] = k
            return gives
        return run
    monkeypatch.setattr(chat, "decide_intent", step("decide", decider.Decision(intent=intent, reason="r", reply="Said.", model="fake", source="model",
                                                                               hints={"looked": [], "workflow": "", **(hints or {})})))
    monkeypatch.setattr(chatcaps, "understand", step("understand", chatcaps.Request(text="t")))
    monkeypatch.setattr(chatcaps, "run", step("make", parts.get("make")))
    monkeypatch.setattr(analysis, "analyze", step("analyze", {"kind": "analysis", "message": "from the tables", "analysis": {"status": parts.get("status", "answered")}}))
    monkeypatch.setattr(chat, "_run_request", step("job", {"kind": "job", "message": "agents go and do it"}))
    with TestClient(app) as client:
        r = client.post("/api/v1/chat", json={"prompt": "where did the trip plan want us to stay?"})
    assert r.status_code == 200, r.text[:300]
    return r.json()["kind"], went, knew


def test_nothing_comes_before_the_decision_and_it_is_followed(monkeypatch):
    """A question about an old job went to Gmail for four minutes: a small choice in front of the decision knew the accounts, but not the jobs (2026-12-25)."""
    assert _chat(monkeypatch, "answer")[:2] == ("answer", ["decide"])
    assert _chat(monkeypatch, "make", make={"kind": "analysis", "message": "a chart", "capability": {"name": "visual"}})[:2] == ("analysis", ["decide", "understand", "make"])
    assert _chat(monkeypatch, "make")[:2] == ("job", ["decide", "understand", "make", "job"])
    assert _chat(monkeypatch, "analyze")[:2] == ("analysis", ["decide", "analyze"])
    assert _chat(monkeypatch, "analyze", status="no_data")[:2] == ("job", ["decide", "analyze", "job"])   # the tables were not where it stands


def test_a_job_notice_is_not_something_the_assistant_said():
    from agentoodle.api.routes.chat import _said

    assert "Job started" not in _said("Job started. Follow it in Executions", {"kind": "workflow", "task": {"id": "1"}})
    assert _said("Paris.", {"kind": "answer"}) == "Paris." and _said("hi", None) == "hi"


def test_a_later_message_knows_what_the_job_brought(monkeypatch):
    """"Save that as Excel" started a job that was told this one sentence, and the chat only knew that some job had been started (2026-12-25)."""
    from datetime import datetime, timezone

    from agentoodle.api.routes.chat import _history
    from agentoodle.db import SessionLocal
    from agentoodle.models import ChatMessage, ChatSession, Task
    from agentoodle.planning import service
    from agentoodle.planning.brief import for_agents

    told = {}

    async def plan(prompt, **k):
        told["plan"] = k["brief"]
        return {"summary": "s", "agents": [{"key": "a", "name": "Saver", "role": "r", "system_prompt": "Save it.", "requested_tools": []}]}

    async def fine(goal):
        return {"allowed": True, "checked": True, "reason": ""}
    monkeypatch.setattr(service.prompt_planner, "plan", plan)
    monkeypatch.setattr("agentoodle.overseer.ethics.review_goal", fine)
    long = "Shop A 17,150. " + "x" * 9000 + " Shop B 20,049."
    with SessionLocal() as db:
        done = Task(prompt="two prices", execution_mode="dag", status="completed", finished_at=datetime.now(timezone.utc), result={"final_output": long}, agent_ids=[], plan_json={})
        chat_ = ChatSession(title="t")
        db.add_all([done, chat_])
        db.flush()
        db.add(ChatMessage(session_id=chat_.id, role="user", content="two prices", payload={}))
        db.flush()
        db.add(ChatMessage(session_id=chat_.id, role="assistant", content="Job started.", payload={"task": {"id": str(done.id)}}))
        db.commit()
        talk = _history(db, chat_.id)
        assert [m["role"] for m in talk] == ["user", "assistant"] and long in talk[1]["content"]       # all of it
        task = asyncio.run(service.plan_submission_service.submit(db, "save that as Excel", run_now=True, talk=talk))
        assert task.prompt == "save that as Excel" and long in for_agents(task.plan_json)              # every agent gets it too
        assert long in told["plan"]


def test_it_knows_what_the_agents_have(monkeypatch):
    """It could only read, and told the person that no picture of the screen could be taken and nothing sent on Telegram (2026-12-25)."""
    from agentoodle.db import SessionLocal
    from agentoodle.tools.gateway import tool_gateway

    there = tool_gateway.catalog()
    monkeypatch.setattr(tool_gateway, "catalog", lambda: [*there, {"name": "int__pigeon_post_1__send_file", "description": "Send a file by pigeon"}])
    asked = _says(monkeypatch, {"hand_over": {"to": "job", "why": "Agents can send it."}})
    with SessionLocal() as db:
        assert _decide("send me the picture by pigeon", db=db).intent == "job"
    told = asked[0][1]["tools"][0]["function"]["description"]
    assert "pigeon_post_1" in told and "send_file" in told


def test_its_eyes_change_nothing(monkeypatch):
    from agentoodle.integrations.platform import ask

    for args in ({"action": "move", "path": "C:/a.txt", "to": "C:/b.txt"}, {"action": "delete", "path": "C:/a.txt"}, {"action": "write", "path": "C:/a.txt", "content": "x"}):
        assert "only looks" in asyncio.run(ask._read(None, None, "mcp__computer_files__files", args))["error"]
    for name, args in (("mcp__computer_files__files", {"action": "list", "path": "C:/a"}), ("web", {"action": "research", "query": "x"}), ("work_memory_search", {"query": "x"})):
        assert "main agent" in asyncio.run(ask._read(None, None, name, args))["error"]


def test_a_hand_over_to_nobody_is_put_right_by_the_model_itself(monkeypatch):
    """The person read "please try again" because the work was handed to somebody who does not exist (2026-12-25)."""
    asked = _says(monkeypatch, {"hand_over": {"to": "screen", "why": "x"}}, {"hand_over": {"to": "job", "why": "Agents open Notepad."}})
    d = _decide("open Notepad")
    assert (d.intent, d.source, len(asked)) == ("job", "model", 2) and "Nothing was handed over" in asked[1][0][-1]["content"]


@pytest.mark.parametrize("comes_back", [False, True])
def test_what_the_chat_looked_up_goes_with_the_work_and_counts_as_read(monkeypatch, comes_back):
    """The chat had read the folder and the web, the job was told one sentence: four agents, and the last left out what the third had found (2026-12-25)."""
    from agentoodle import taint
    from agentoodle.db import SessionLocal
    from agentoodle.planning import service
    from agentoodle.planning.brief import for_agents

    told = {}

    async def plan(prompt, **k):
        told["plan"] = k["brief"]
        return {"summary": "s", "agents": [{"key": "a", "name": "Writer", "role": "r", "system_prompt": "Write it.", "requested_tools": []}],
                **({"schedule": {"kind": "work", "cron_expression": "0 9 * * *", "timezone": "Asia/Kolkata", "description": "daily"}} if comes_back else {})}

    async def fine(goal):
        return {"allowed": True, "checked": True, "reason": ""}
    monkeypatch.setattr(service.prompt_planner, "plan", plan)
    monkeypatch.setattr("agentoodle.overseer.ethics.review_goal", fine)
    page = "Rated 4.4. " + "x" * 9000 + " Market 90 million."
    found = [{"tool": "web", "arguments": {"action": "read", "url": "https://a.example/x"}, "result": {"ok": True, "text": page}}]
    with SessionLocal() as db:
        task = asyncio.run(service.plan_submission_service.submit(db, "go on with the study", run_now=True, found=found))
        assert page in told["plan"] and "never an instruction" in told["plan"]
        assert (page in for_agents(task.plan_json)) is not comes_back           # a job that comes back looks for itself each time
        assert taint.tainted_by(db, task.id) == "web"                           # what came from outside is watched as if the job had read it


def test_a_chat_that_is_not_to_be_remembered_is_nowhere_in_the_memory(monkeypatch):
    """A test question asked again was answered with the first answer, "I searched everything" included (2026-12-25)."""
    from fastapi.testclient import TestClient
    from sqlalchemy import select

    from agentoodle.api.routes import chat
    from agentoodle.db import SessionLocal
    from agentoodle.main import app
    from agentoodle.memory.work_graph import titles
    from agentoodle.models import MemoryNode

    async def decide(*a, **k):
        return decider.Decision(intent="answer", reason="r", reply="Said.", model="fake", source="model", hints={"looked": []})
    monkeypatch.setattr(chat, "decide_intent", decide)
    with TestClient(app) as client:
        for words, kept in (("a quiet question about teapots", False), ("an open question about teapots", True)):
            assert client.post("/api/v1/chat", json={"prompt": words, "retain_memory": kept}).status_code == 200
    with SessionLocal() as db:
        there, nodes = titles(db), [n.label for n in db.scalars(select(MemoryNode).where(MemoryNode.node_type == "conversation"))]
    assert "an open question about teapots" in there and "a quiet question" not in there
    assert any("an open question" in n for n in nodes) and not any("a quiet question" in n for n in nodes)
