"""Routing follows the decision model's own judgements about the request; only platform facts can veto."""
from __future__ import annotations

import asyncio
import json

import pytest

from agentoodle.llm import decider

J = dict.fromkeys(decider.JUDGEMENTS, False)


def j(**on):
    return {**J, **on}


@pytest.mark.parametrize("question,judgements,model_intent,expected", [
    # follow-ups about a delivered job: questions are answered from its output, new work becomes a job
    ("Which company is this job at, and what was the role title?", j(), "job", "answer"),
    ("How often does this board refresh?", j(), "board", "answer"),
    ("Summarise this in two bullets", j(), "job", "answer"),
    ("Can you find 3 more data engineer jobs in Berlin?", j(new_work=True, needs_action=True), "answer", "job"),
    ("Email this list to me every Monday", j(new_work=True, needs_action=True, later_or_recurring=True), "answer", "job"),
    ("Build a new board for these with a salary column", j(new_work=True, stored_app=True), "board", "board"),
])
def test_followup_routing(monkeypatch, question, judgements, model_intent, expected):
    class FakeClient:
        async def chat(self, messages, **kw):
            assert "Keyword signals" not in messages[0]["content"]          # the model sees facts, not word matches
            return {"content": json.dumps({"judgements": judgements, "intent": model_intent, "confidence": 0.8,
                                           "reason": "fake", "reply": "From the output: group24 AG."})}

    monkeypatch.setattr(decider, "OllamaClient", FakeClient)
    monkeypatch.setattr(decider, "configured_decision_model", lambda db: "fake")
    d = asyncio.run(decider.decide_intent(question + "\n\nContext (from the platform): job output …", [], "",
                                          {"followup": True, "files_attached": False, "data_match": False, "data_score": 0}))
    assert d.intent == expected, d.reason


@pytest.mark.parametrize("judgements,facts,expected", [
    (j(), {}, "answer"),                                                   # pure thinking
    (j(needs_action=True), {}, "job"),                                     # web, files, desktop…
    (j(later_or_recurring=True), {}, "job"),                               # reminders, schedules
    (j(own_local_data=True), {"data_match": True}, "analyze"),             # question about known local data
    (j(own_local_data=True, chart_now=True), {"data_match": True}, "dashboard"),
    (j(own_local_data=True), {"data_match": False}, "job"),                # data the engine does not hold: agents look
    (j(own_local_data=True, later_or_recurring=True), {"data_match": True}, "job"),
    (j(stored_app=True), {}, "board"),
    (j(stored_app=True, later_or_recurring=True), {}, "board_and_job"),
])
def test_route_from_judgements(judgements, facts, expected):
    assert decider.route(judgements, facts)[0] == expected


@pytest.mark.parametrize("elsewhere,intent,status,becomes", [
    ("files", "analyze", "no_data", "job"), ("", "analyze", "no_data", "analysis"), ("files", "analyze", "answered", "analysis"),
    ("files", "answer", "", "job"), ("", "answer", "", "answer"), ("web", "answer", "", "answer")])
def test_a_file_that_is_not_connected_data_is_opened_by_an_agent(monkeypatch, elsewhere, intent, status, becomes):
    from fastapi.testclient import TestClient

    from agentoodle import chatcaps
    from agentoodle.api.routes import chat
    from agentoodle.chatcaps.understand import Request
    from agentoodle.knowledge import analysis
    from agentoodle.main import app

    async def understand(db, text, *a, **k):
        return Request(text=text, elsewhere=elsewhere)

    async def nothing(*a, **k):
        return None

    async def decide(*a, **k):
        return decider.Decision(intent=intent, confidence=1.0, reason="own data", reply="From memory.", model="fake", source="model")

    async def analyze(db, question):
        return {"kind": "analysis", "message": "from the tables", "analysis": {"status": status}}

    async def run_request(*a, **k):
        return {"kind": "job", "message": "an agent looks"}

    monkeypatch.setattr(chatcaps, "understand", understand)
    monkeypatch.setattr(chatcaps, "run", nothing)
    monkeypatch.setattr(chat, "decide_intent", decide)
    monkeypatch.setattr(chat, "_run_request", run_request)
    monkeypatch.setattr(analysis, "analyze", analyze)
    with TestClient(app) as client:
        r = client.post("/api/v1/chat", json={"prompt": "Read notes/plan.yml and list its services"})
    assert r.status_code == 200 and r.json()["kind"] == becomes, r.text[:300]


def test_a_job_notice_is_not_something_the_assistant_said():
    from agentoodle.api.routes.chat import _said

    assert "Job started" not in _said("Job started. Follow it in Executions", {"kind": "workflow", "task": {"id": "1"}})
    assert _said("Paris.", {"kind": "answer"}) == "Paris." and _said("hi", None) == "hi"


@pytest.mark.parametrize("made, only", [
    ([("job assistant", "worker"), ("resume", "document")], True), ([("job assistant", "worker"), ("dashboard", "page")], False),
    ([("expense tracker", "document")], False), ([], False)])
def test_an_assistant_is_no_board(monkeypatch, made, only):
    import asyncio
    import json

    from agentoodle.llm import decider

    class Client:
        async def chat(self, *a, **k):
            return {"content": json.dumps({"made": [{"thing": t, "it_is": k} for t, k in made]})}

    monkeypatch.setattr(decider, "OllamaClient", Client)
    assert asyncio.run(decider._only_workers("x", "m")) is only
