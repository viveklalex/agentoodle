"""Results in a chat answer come from a calculator, never from the model's head (17% of 2350 was answered 401.5)."""
import asyncio
import json

import pytest

from agentoodle.llm import arithmetic, decider


def test_the_calculator_does_plain_sums_only():
    assert arithmetic.calculate("17/100*2350") == pytest.approx(399.5)
    assert arithmetic.calculate("100,000*(1+8/100)**5") == pytest.approx(146932.8077)
    assert arithmetic.calculate("pi*12**2") == pytest.approx(452.389, abs=1e-3)
    for bad in ("__import__('os').getcwd()", "x+1", "9**9**9", "1/0", "", None, "open('a')", "(1).real"):
        assert arithmetic.calculate(bad) is None


def _ask(monkeypatch, reply, expression="17/100*2350", question="What is 17% of 2350?"):
    seen = []

    class Fake:
        async def chat(self, messages, **kw):
            system = messages[0]["content"]
            if system.startswith("List the results"):
                assert "401.5" not in messages[1]["content"]           # asked without showing any answer
                return {"content": json.dumps({"results": [{"what": "17% of 2350", "formula": "p/100*n", "expression": expression}]})}
            if "decision module" in system:
                return {"content": json.dumps({"judgements": {}, "intent": "answer", "reason": "", "confidence": 1})}
            if system.startswith("You are the Main Orchestrator"):
                seen.append(system)
                return {"content": reply}
            return {"content": "{}"}
    monkeypatch.setattr(decider, "OllamaClient", Fake)
    monkeypatch.setattr("agentoodle.llm.ollama.OllamaClient", Fake)
    return asyncio.run(decider.decide_intent(question, [], "", {})).reply, seen


def test_the_answer_is_written_with_the_exact_result(monkeypatch):
    reply, seen = _ask(monkeypatch, "It is 399.5.")
    assert reply == "It is 399.5." and "= 399.5" in seen[0]


def test_a_result_the_answer_gets_wrong_is_put_right(monkeypatch):
    reply, _ = _ask(monkeypatch, "It is 401.5.")
    assert "17/100*2350 = 399.5" in reply


def test_a_question_without_numbers_costs_no_extra_call(monkeypatch):
    reply, seen = _ask(monkeypatch, "Hello!", question="Hi there")
    assert reply == "Hello!" and "calculator" not in seen[0]


def _route(monkeypatch, router, facts):
    class Fake:
        async def chat(self, messages, **kw):
            system = messages[0]["content"]
            if system.startswith("Establish facts"):
                return {"content": json.dumps({"asks_for": "", "about": "the_world", "answer_last_year": "possibly_different", "search": "q", **facts})}
            if "decision module" in system:
                return {"content": json.dumps({"judgements": router, "intent": "job", "reason": "", "confidence": 1})}
            return {"content": "text"}

    async def looked_up(decision, *a):
        decision.reply = "LOOKED UP"
        return decision
    monkeypatch.setattr(decider, "OllamaClient", Fake)
    monkeypatch.setattr(decider, "_looked_up", looked_up)
    d = asyncio.run(decider.decide_intent("question", [], "", {}))
    return d.intent, d.reply


def test_one_fact_from_the_web_is_looked_up_here_and_anything_more_is_a_job(monkeypatch):
    act = {"needs_action": True}
    assert _route(monkeypatch, act, {"wants": "one_fact"}) == ("answer", "LOOKED UP")
    assert _route(monkeypatch, act, {"wants": "something_done"})[0] == "job"
    assert _route(monkeypatch, {"needs_lookup": True}, {"wants": "several_findings"})[0] == "job"
    assert _route(monkeypatch, {**act, "later_or_recurring": True}, {"wants": "one_fact"})[0] == "job"
    assert _route(monkeypatch, act, {"wants": "one_fact", "about": "us"})[0] == "job"
    assert _route(monkeypatch, act, {"wants": "one_fact", "besides_telling": "save it to a file"})[0] == "job"
