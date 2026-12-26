"""The owner orders something from the Overseer: the main assistant gets it word for word, and the outcome comes back into the same conversation."""
import asyncio
import uuid

import pytest
from sqlalchemy import delete, select

from agentoodle.db import SessionLocal
from agentoodle.models import PlatformSetting
from agentoodle.overseer import chat, hands
from agentoodle.overseer.models import OverseerMessage


@pytest.fixture
def thread():
    name = f"t{uuid.uuid4().hex[:8]}"
    yield name
    with SessionLocal() as db:
        db.execute(delete(OverseerMessage).where(OverseerMessage.thread == name))
        db.execute(delete(PlatformSetting).where(PlatformSetting.key == hands.SESSIONS))
        db.commit()


def test_an_order_goes_to_the_main_assistant_and_the_next_one_into_the_same_chat(thread, monkeypatch):
    sent = []

    async def post(path, body):
        sent.append((path, body))
        return {"message": "Job started.", "session_id": "s-1"}
    monkeypatch.setattr(hands, "_post", post)
    assert asyncio.run(hands.carry_out("Make a list of cheap flights", thread)) == ("Job started.", "")
    asyncio.run(hands.carry_out("make it shorter", thread, "The list is ready."))
    assert [b["prompt"] for _, b in sent] == ["Make a list of cheap flights", "make it shorter"] and sent[0][0] == "/api/v1/chat"
    assert "session_id" not in sent[0][1] and sent[1][1]["session_id"] == "s-1"
    assert "context" not in sent[0][1] and "The list is ready." in sent[1][1]["context"]


def test_the_owner_hears_the_outcome_also_when_it_fails(thread, monkeypatch):
    class Now:
        def __init__(self, target, daemon):
            self.start = target
    monkeypatch.setattr(hands.threading, "Thread", Now)

    async def post(path, body):
        raise RuntimeError("no assistant")
    monkeypatch.setattr(hands, "_post", post)
    hands.start("Do it", thread)
    with SessionLocal() as db:
        assert "no assistant" in db.scalar(select(OverseerMessage.text).where(OverseerMessage.thread == thread))


def test_what_is_written_here_goes_to_the_one_agent_with_what_stood_before(thread, monkeypatch):
    """There is one agent: a message is not sorted into talk and orders any more, and the agent sees what it is about."""
    given = []
    monkeypatch.setattr(hands, "start", lambda text, t, earlier="": given.append((text, t, earlier)))
    with SessionLocal() as db:
        db.add(OverseerMessage(thread=thread, role="overseer", text="The backup of the shop is three days old.", initiated=True))
        db.commit()
        said = asyncio.run(chat.answer(db, "Why?", thread=thread))
    (text, where, earlier), = given
    assert text == "Why?" and where == thread and "three days old" in earlier and said["waiting"] and not said["reply"]


def test_the_records_name_what_is_there():
    with SessionLocal() as db:
        text = hands.reach(db, "resume")
    assert "agents" in text and "Plugins:" in text and "Apps:" in text


def test_the_result_of_an_ordered_job_comes_back_once(thread):
    from agentoodle.models import Task
    from agentoodle.timeutil import now

    with SessionLocal() as db:
        task = Task(prompt="Make it", status="running")
        db.add(task)
        db.flush()
        db.add(OverseerMessage(thread=thread, role="overseer", text="Job started.", refs={"task": str(task.id)}))
        db.commit()
        said = lambda: list(db.scalars(select(OverseerMessage.text).where(OverseerMessage.thread == thread).order_by(OverseerMessage.created_at)))  # noqa: E731
        hands.bring_back(db)
        assert said() == ["Job started."]
        task.status, task.finished_at, task.result = "completed", now(), {"final_output": "It is in a.md"}
        db.commit()
        hands.bring_back(db)
        hands.bring_back(db)
        assert said() == ["Job started.", "It is in a.md"]
