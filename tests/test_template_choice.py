"""Running a saved workflow is the model's judgement of the request, not a run-word + exact-name match."""
import asyncio
import json

from agentoodle.db import SessionLocal
from agentoodle.models import WorkflowTemplate
from agentoodle.workflow import templates


def _fake(answer):
    class Fake:
        async def chat(self, messages, **kw):
            assert "Daily news digest" in messages[0]["content"]
            return {"content": json.dumps({"workflow": answer, "reason": "test"})}
    return Fake


def test_paraphrase_finds_saved_workflow(monkeypatch):
    import agentoodle.llm.ollama as ol
    with SessionLocal() as db:
        db.add(WorkflowTemplate(name="Daily news digest", description="Collect AI news and summarise", status="active",
                                definition={}, mode="planned"))
        db.commit()
        monkeypatch.setattr(ol, "OllamaClient", _fake("Daily news digest"))
        wf = asyncio.run(templates.choose_saved(db, "do my morning news roundup again"))   # no run word, no exact name
        assert wf is not None and wf.name == "Daily news digest"
        monkeypatch.setattr(ol, "OllamaClient", _fake("none"))
        assert asyncio.run(templates.choose_saved(db, "run a new search for Berlin jobs")) is None


def test_no_saved_workflows_no_model_call(monkeypatch):
    import agentoodle.llm.ollama as ol

    class Boom:
        async def chat(self, *a, **k):
            raise AssertionError("model must not be called")
    monkeypatch.setattr(ol, "OllamaClient", Boom)
    with SessionLocal() as db:
        assert asyncio.run(templates.choose_saved(db, "run the digest")) is None
