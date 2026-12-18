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
