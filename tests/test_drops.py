"""An app that drops is told before a planned job runs into it, once, and again when it is back (integrations/drops.py)."""
import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import delete, select

from agentoodle.db import SessionLocal
from agentoodle.integrations import drops
from agentoodle.integrations.mcp_bridge import mcp_bridge
from agentoodle.integrations.platform import service
from agentoodle.models import AgentSchedule, ExecutionEvent, IntegrationConnection, Task
from agentoodle.services.execution_events import add_execution_event


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(mcp_bridge, "servers", {})
    monkeypatch.setattr(mcp_bridge, "external_tools", {})
    monkeypatch.setattr(mcp_bridge, "disabled_servers", set())
    with SessionLocal() as session:
        for table in (drops.Drop, IntegrationConnection, ExecutionEvent):
            session.execute(delete(table))
        session.commit()
        yield session
        session.rollback()
        for table in (drops.Drop, IntegrationConnection):
            session.execute(delete(table))
        session.commit()


def _told(db):
    return [e.details["message"] for e in db.scalars(select(ExecutionEvent).where(ExecutionEvent.event_type == "notify").order_by(ExecutionEvent.created_at))]


def _conn(db, **more):
    c = IntegrationConnection(**{"provider": "mail", "name": "My mail", "namespace": "mail_001", **more})
    db.add(c)
    db.commit()
    return c


def _later(db):
    for d in db.scalars(select(drops.Drop)):
        d.since = d.since - drops.SETTLES - timedelta(minutes=1)
    db.commit()


def test_a_sign_in_that_ended_is_told_at_once_with_the_jobs_that_need_it(db):
    c = _conn(db, status="error", last_error=f"The app ended the sign-in. {drops.AGAIN}.")
    plan = AgentSchedule(name="Morning mail", cron_expression="0 9 * * *", prompt="mail", agent_ids=[], next_run_at=drops._now())
    db.add(plan)
    db.flush()
    t = Task(prompt="mail", agent_ids=[], status="completed", schedule_id=plan.id)
    db.add(t)
    db.flush()
    add_execution_event(db, "tool.completed", "x", task_id=t.id, details={"tool": "mcp__mail_001__search"})
    db.commit()
    assert drops.look(db)["told"] == ["mail_001"] and drops.look(db)["told"] == []
    assert len(_told(db)) == 1 and "Morning mail" in _told(db)[0] and drops.AGAIN in _told(db)[0]
    assert drops.listed(db)[0]["sign_in"] is True
    c.status, c.last_error = "connected", None
    db.commit()
    assert drops.look(db)["back"] == ["mail_001"] and _told(db)[1:] == ["My mail is connected again."] and drops.listed(db) == []


def test_a_short_break_is_nobody_s_news(db):
    c = _conn(db, status="error", last_error="It did not answer.")
    assert drops.look(db)["told"] == [] and drops.listed(db) == []
    c.status = "connected"
    db.commit()
    drops.look(db)
    assert _told(db) == []


def test_the_helper_of_the_computer_is_one_thing_and_what_is_paused_or_switched_off_is_none(db):
    place = "http://host.docker.internal:8765/"
    mcp_bridge.servers.update({"cua": {"url": place + "mcp/"}, "terminal": {"url": place + "terminal/"}, "shop": {"url": "https://shop.example/mcp"}, "off": {"url": "https://off.example"}})
    mcp_bridge.external_tools.update({f"__error__{n}": {"error": "refused"} for n in ("cua", "terminal", "shop", "off")})
    mcp_bridge.disabled_servers.add("off")
    _conn(db, status="paused", last_error="x")
    drops.look(db)
    _later(db)
    assert sorted(drops.look(db)["told"]) == ["shop", "this computer"]
    assert len(_told(db)) == 1 and "Your computer" in _told(db)[0]


def test_an_app_used_only_on_demand_is_asked_whether_it_still_knows_us(db, monkeypatch):
    c = _conn(db, provider="telegram", name="Bot", namespace="telegram_001", mode="on_demand")
    asked, answers = [], [RuntimeError("Unauthorized"), None]

    async def api(_db, conn, method, *a, **k):
        asked.append(method)
        if (wrong := answers.pop(0)):
            raise wrong
        return {}
    monkeypatch.setattr(service, "_api", api)
    monkeypatch.setattr(drops, "_looked", {})
    asyncio.run(drops.ask_the_quiet_ones(db))
    assert c.status == "error" and "Unauthorized" in c.last_error
    asyncio.run(drops.ask_the_quiet_ones(db))
    assert asked == ["getMe"]                              # not every minute
    drops._looked.clear()
    asyncio.run(drops.ask_the_quiet_ones(db))
    assert c.status == "connected"
