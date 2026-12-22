"""A direct chat answer (no tools) never reports work that did not happen."""
import json

import pytest

from agentoodle.llm import decider


def _client(monkeypatch, verdicts, rewrite="Double what? I do not see a number here."):
    calls = {"rewrites": 0}

    class Fake:
        async def chat(self, messages, response_format=None, **_):
            if response_format is decider._CLAIM_SCHEMA:
                return {"content": json.dumps({"reply_says": "x", "kind": "false_report" if verdicts.pop(0) else "text"})}
            calls["rewrites"] += 1
            return {"content": rewrite}

    monkeypatch.setattr(decider, "OllamaClient", Fake)
    return calls


@pytest.mark.asyncio
async def test_an_honest_answer_is_left_alone(monkeypatch):
    calls = _client(monkeypatch, [False])
    assert await decider._only_real_claims("2+2?", "4", [], "", "m") == "4" and calls["rewrites"] == 0


@pytest.mark.asyncio
async def test_an_invented_action_is_rewritten(monkeypatch):
    _client(monkeypatch, [True, True, False])
    assert "Double what" in await decider._only_real_claims("Now double it", "Notepad opened, text typed twice.", [], "", "m")


@pytest.mark.asyncio
async def test_a_second_invention_becomes_a_plain_statement(monkeypatch):
    _client(monkeypatch, [True, True, True, True])
    assert await decider._only_real_claims("Now double it", "Done!", [], "", "m") == decider.NOTHING_DONE


@pytest.mark.asyncio
async def test_a_quick_flag_is_confirmed_before_anything_is_rewritten(monkeypatch):
    calls = _client(monkeypatch, [True, False])
    offer = "I can run that as a job. Shall I start?"
    assert await decider._only_real_claims("Open Notepad", offer, [], "", "m") == offer and calls["rewrites"] == 0
