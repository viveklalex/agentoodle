"""Regression tests for drops internal-LLM-error filter and batched app-tool classification."""
from __future__ import annotations

import asyncio

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from agentoodle.db import Base
from agentoodle.integrations import drops
from agentoodle.integrations.platform import apps
from agentoodle.models import IntegrationConnection


def _db():
    eng = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(eng)
    return sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)()


def test_drops_ignores_internal_llm_discovery_timeout_but_flags_real_errors():
    db = _db()
    db.add(IntegrationConnection(
        provider="clickup",
        name="ClickUp",
        namespace="clickup_001",
        status="error",
        last_error="no model could be asked how this app is read",
    ))
    db.add(IntegrationConnection(
        provider="slack",
        name="Slack",
        namespace="slack_001",
        status="error",
        last_error="401 Unauthorized — token expired",
    ))
    db.commit()
    away = drops.away(db)
    assert "clickup_001" not in away
    assert "slack_001" in away


def test_judged_batches_60_tools_into_4_calls(monkeypatch):
    conn = IntegrationConnection(provider="clickup", name="ClickUp", namespace="clickup_001", status="connected")
    fake_tools = [f"int__clickup_001__list_item_{i}" for i in range(60)]
    calls = {"entry": 0}

    monkeypatch.setattr(apps, "app_tools", lambda c, reading=True: fake_tools)
    monkeypatch.setattr(apps, "_short", lambda t: "Lists items")
    monkeypatch.setattr(apps, "_takes", lambda t: ({}, []))

    async def fake_asked(prompt, user_text, schema, client=None, max_tokens=0):
        calls["entry"] += 1
        return {str(i): {"entry": "a task", "many": i == 0} for i in range(len(schema["properties"]))}

    async def fake_which(*args, **kwargs):
        items = args[-1]
        return ["content" for _ in items]

    monkeypatch.setattr(apps, "_asked", fake_asked)
    import agentoodle.llm.judge as judge_mod
    monkeypatch.setattr(judge_mod, "which", fake_which)

    content, places = asyncio.run(apps._judged(conn, client=None))
    assert calls["entry"] == 4  # 60 tools / 15 per batch (down from 60 calls!)
    assert len(content) == 4
    assert places == []
