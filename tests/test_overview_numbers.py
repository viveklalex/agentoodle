"""The Overview counts every job, not only the ones it lists, and one odd record never empties a page."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from agentoodle.api.routes.ops import _job_numbers, live_dashboard
from agentoodle.db import SessionLocal
from agentoodle.models import Agent, AgentInstance, ApprovalRequest, ExecutionEvent, Task

NOW = datetime(2026, 12, 23, 6, 0, tzinfo=timezone.utc)                    # 11:30 in India


def _job(status, ago_hours, seconds=None, **more):
    began = NOW - timedelta(hours=ago_hours)
    return Task(prompt=f"{status} job", agent_ids=[], status=status, created_at=began, started_at=began, finished_at=began + timedelta(seconds=seconds) if seconds else None, **more)


def test_the_numbers_cover_every_job_and_add_up():
    with SessionLocal() as db:
        db.add_all([_job("completed", 1, 60) for _ in range(45)] + [_job("completed", 1, 5000)] + [_job("failed", 30, 9) for _ in range(23)] + [_job("cancelled", 30, 9) for _ in range(10)]
                   + [_job("blocked", 50), _job("failed", 24 * 9, 5)])
        db.commit()
        n = _job_numbers(db, NOW, "Asia/Kolkata")
    assert (n["jobs_24h"], n["jobs_previous_24h"], n["jobs_7d"]) == (46, 33, 80)
    assert sum(d["jobs"] for d in n["jobs_per_day"]) == n["jobs_7d"] == sum(n["outcomes_7d"].values())
    assert n["success_rate"] == round(46 / 69 * 100, 1) and n["typical_job_seconds"] == 60          # stopped jobs do not count; one very long job does not shift it


def test_a_day_is_the_readers_day():
    with SessionLocal() as db:
        db.add(_job("completed", 10, 5))                                   # 20:00 UTC on the 22nd is already the 23rd in India
        db.commit()
        busy = lambda tz: [d["day"] for d in _job_numbers(db, NOW, tz)["jobs_per_day"] if d["jobs"]]  # noqa: E731
        assert busy("Asia/Kolkata") == ["2026-12-23"] and busy("UTC") == ["2026-12-22"] and busy("no/such zone")


def test_nothing_finished_is_no_rate_instead_of_zero():
    with SessionLocal() as db:
        n = _job_numbers(db, NOW)
    assert n["success_rate"] is None and n["typical_job_seconds"] is None and n["jobs_7d"] == 0


def test_long_running_jobs_stay_visible_and_ended_ones_have_nobody_working():
    with SessionLocal() as db:
        agent, other = Agent(name="A", role="r"), Agent(name="B", role="r")
        old, ended = _job("running", 500), _job("cancelled", 400, 9)
        db.add_all([agent, other, old, ended] + [_job("completed", 1, 5) for _ in range(60)])
        db.flush()
        db.add_all([AgentInstance(agent_id=a.id, task_id=t.id, lifecycle_type="temporary", state="running", context_json={}) for a, t in ((agent, old), (other, ended))])
        db.add(ApprovalRequest(task_id=old.id, agent_id=agent.id, resource_name="x", status="pending"))
        db.add_all([ExecutionEvent(task_id=old.id, event_type="tool.completed", message=f"e{i}", details={}, created_at=NOW + timedelta(seconds=i)) for i in range(300)])
        db.commit()
        seen = live_dashboard(db=db)
        by_id = live_dashboard(task_id=ended.id, db=db)
    m = seen["metrics"]
    assert (m["running_tasks"], m["agents_working_now"], m["waiting_for_you"], m["agent_instance_counts"]) == (1, 1, 1, {"running": 1, "terminated": 1})
    assert seen["tasks"][0]["id"] == str(old.id) and seen["tasks"][0]["waiting_for_you"] and seen["events"][-1]["message"] == "e299"
    assert by_id["selected_task"]["id"] == str(ended.id)


def test_options_written_as_one_sentence_are_one_option():
    from agentoodle.api.routes.overseer import decisions
    from agentoodle.overseer.models import OverseerDecision, OverseerProposal

    with SessionLocal() as db:
        OverseerDecision.metadata.create_all(db.get_bind(), tables=[OverseerDecision.__table__, OverseerProposal.__table__])
        db.add(OverseerDecision(trigger="t", correlation_id="c", options="Research first; then tell the owner"))
        db.commit()
        db.execute(OverseerDecision.__table__.update().values(options="An older record"))              # as it was stored before
        db.commit()
        db.expire_all()
        assert decisions(db=db)[0]["options"] == ["An older record"]
        assert OverseerDecision(options=None).options == [] and OverseerDecision(options=["a"]).options == ["a"]


@pytest.mark.parametrize("said, share", [(0.8, 0.8), ("80%", 0.8), (80, 0.8), ("high", 0.5), (None, 0.5), (-1, 0.0), ("nan", 0.5)])
def test_any_way_of_saying_how_sure_it_is_keeps_the_decision(said, share):
    from agentoodle.overseer.brain import _share

    assert _share(said) == pytest.approx(share)
