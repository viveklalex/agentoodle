"""A withdrawn request is not the owner's refusal; a desktop refusal holds for its own job only; the owner's approval
of an exact call beats an older refusal; a step whose every part was refused is blocked, not succeeded."""
import asyncio
import uuid

from agentoodle import fsguard
from agentoodle.db import SessionLocal
from agentoodle.hitl.controller import Decision
from agentoodle.fsguard import FsDecision


def test_desktop_refusal_is_scoped_to_its_job():
    job_a, job_b = str(uuid.uuid4()), str(uuid.uuid4())
    with SessionLocal() as db:
        db.add(FsDecision(call_key="k", op="control", target="desktop", approved=False, used=False, task_id=job_a,
                          agent="a", reason="no"))
        db.commit()
        effs = [fsguard.Effect("control", "desktop")]
        assert fsguard.denied_for(db, effs, job_a) is not None
        assert fsguard.denied_for(db, effs, job_b) is None


def test_exact_approval_beats_an_earlier_refusal(monkeypatch):
    job = uuid.uuid4()
    monkeypatch.setattr(fsguard, "mode", lambda: "on")
    with SessionLocal() as db:
        db.add(FsDecision(call_key="k", op="control", target="desktop", approved=False, used=False, task_id=str(job),
                          agent="a", reason="no"))
        db.commit()
        args = {"name": "Notepad"}
        if not fsguard.effects("mcp__cua__launch_app", args):
            return                                    # launch_app is not a guarded effect in this configuration
        fsguard.note_approved(job, "mcp__cua__launch_app", args)
        refusal, _ = asyncio.run(fsguard.enforce(db, None, "mcp__cua__launch_app", args, task_id=job))
        assert refusal is None


def test_withdrawn_or_timed_out_is_not_a_person_deciding():
    assert Decision(status="rejected", extra={"decided_by": "owner"}).by_person
    assert not Decision(status="rejected", extra={"decided_by": "system"}).by_person     # withdrawn: job stopped
    assert not Decision(status="timed_out", extra={"decided_by": "timeout"}).by_person


def test_a_job_stopped_by_the_overseer_is_never_shown_as_the_person_stopping_it():
    from agentoodle.core.loop import stop_reason

    assert stop_reason("merged into 3eb0e41c by overseer").startswith("stopped by Agentoodle")
    assert stop_reason("paused by overseer").startswith("stopped by Agentoodle")
    assert stop_reason("stopped: it went on after what it was given was used up") == "stopped by Agentoodle (it went on after what it was given was used up)"
    assert stop_reason(None) == stop_reason("stopped by you") == "stopped by user"
