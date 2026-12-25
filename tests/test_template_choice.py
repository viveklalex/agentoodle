"""A saved workflow is run when the decision names it; which one is meant is the model's judgement, not a run-word."""
from agentoodle.db import SessionLocal
from agentoodle.models import WorkflowTemplate
from agentoodle.workflow import templates


def test_the_saved_workflow_that_was_named_is_run(monkeypatch):
    from test_followup_routing import _chat

    ran = []

    async def run(db, wf, **k):
        ran.append(wf.name)
        from types import SimpleNamespace

        return SimpleNamespace(id="1", status="queued", agent_ids=[], schedule_id=None)
    monkeypatch.setattr(templates, "run", run)
    with SessionLocal() as db:
        db.add_all([WorkflowTemplate(name="Daily news digest", description="Collect AI news", status="active", definition={}, mode="planned"),
                    WorkflowTemplate(name="Old one", description="", status="archived", definition={}, mode="planned")])
        db.commit()
        assert "Daily news digest" in [w.name for w in templates.saved(db)] and "Old one" not in [w.name for w in templates.saved(db)]
    assert _chat(monkeypatch, "workflow", {"workflow": "Daily news digest"})[0] == "workflow" and ran == ["Daily news digest"]
