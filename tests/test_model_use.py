"""Every question to a model is counted, whoever asked it (llm/usage.py); a job's first version of the answer can be read while it is checked."""
from datetime import datetime, timezone

import pytest

from agentoodle.db import SessionLocal, init_db
from agentoodle.llm import usage
from agentoodle.llm.ollama import OllamaClient, OllamaError


def test_calls_of_one_hour_add_up():
    init_db()
    with SessionLocal() as db:
        db.query(usage.ModelUse).delete()
        for _ in range(2):
            usage.add(db, "m", {"prompt_tokens": 10, "completion_tokens": 5, "latency_ms": 2000}, program="worker")
        usage.add(db, "m", {}, failed=True, program="worker")
        usage.add(db, "m", {"prompt_tokens": 1, "completion_tokens": 1, "latency_ms": 500}, program="overseer")
        got = usage.lately(db)
        assert (got["calls"], got["failed"], got["tokens"], got["seconds_per_answer"]) == (4, 1, 32, 1.5)
        assert db.query(usage.ModelUse).count() == 2


@pytest.mark.asyncio
async def test_a_failure_is_counted_once(monkeypatch):
    noted = []
    monkeypatch.setattr(usage, "note", lambda model, told, failed=False: noted.append(failed))

    async def refuse(self, messages, model, *rest):
        if model == "outer":
            return await self._chat_once(messages, "inner", *rest)
        raise OllamaError("no")

    monkeypatch.setattr(OllamaClient, "_ask_once", refuse)
    with pytest.raises(OllamaError):
        await OllamaClient()._chat_once([], "outer")
    assert noted == [True]


def test_the_first_version_can_be_read_while_it_is_checked():
    from types import SimpleNamespace as Of

    from agentoodle.api.routes.lineage import _draft

    now = datetime.now(timezone.utc)
    drafted = Of(event_type="answer.drafted", details={"text": "42"}, created_at=now)
    checked = Of(event_type="answer.read_over", details={"found": "wrong"}, created_at=now)
    running, over = Of(id="x", status="running"), Of(id="x", status="completed")
    assert _draft(running, [drafted]) == "42"
    assert _draft(running, [drafted, checked]) is None and _draft(over, [drafted]) is None and _draft(running, []) is None
