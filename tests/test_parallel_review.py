"""Ethics review and planning run at the same time; a refusal still wins and nothing is created."""
import asyncio
import time

import pytest

from agentoodle.overseer import ethics
from agentoodle.overseer.ethics import EthicsRefusal
from agentoodle.planning import service as svc


class _StopAfterPlan(Exception):
    pass


def _patch(monkeypatch, allowed: bool):
    async def review(goal, context=""):
        await asyncio.sleep(0.3)
        return {"allowed": allowed, "rule": 0 if allowed else 1, "reason": "test", "checked": True}

    async def plan(*a, **k):
        await asyncio.sleep(0.3)
        return {"agents": []}

    monkeypatch.setattr(ethics, "review_goal", review)
    from agentoodle.planning import brief

    async def nothing(*a, **k):
        return {"text": "", "looked_up": []}
    monkeypatch.setattr(brief, "think", nothing)
    monkeypatch.setattr(svc.prompt_planner, "plan", plan)
    # Stop right after the gate so no database is needed.
    monkeypatch.setattr(svc.subagent_manager, "validate_plan", lambda agents: (_ for _ in ()).throw(_StopAfterPlan()))


def test_review_and_plan_overlap(monkeypatch):
    monkeypatch.setenv("ETHICS_REVIEW", "on")
    _patch(monkeypatch, allowed=True)
    start = time.perf_counter()
    with pytest.raises(_StopAfterPlan):
        asyncio.run(svc.PlanSubmissionService().submit(None, "do something"))
    assert time.perf_counter() - start < 0.55  # one wait, not two (0.6 s)


def test_refusal_wins(monkeypatch):
    monkeypatch.setenv("ETHICS_REVIEW", "on")
    _patch(monkeypatch, allowed=False)
    with pytest.raises(EthicsRefusal):
        asyncio.run(svc.PlanSubmissionService().submit(None, "do something bad"))


def test_refusal_wins_over_planner_error(monkeypatch):
    monkeypatch.setenv("ETHICS_REVIEW", "on")
    _patch(monkeypatch, allowed=False)

    async def broken(*a, **k):
        raise RuntimeError("planner down")

    monkeypatch.setattr(svc.prompt_planner, "plan", broken)
    with pytest.raises(EthicsRefusal):
        asyncio.run(svc.PlanSubmissionService().submit(None, "do something bad"))
