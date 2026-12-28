"""Regression test verifying loop helper agents stay distinct and connected in Lineage."""
from __future__ import annotations

import sys
import types
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from agentoodle.api.routes import lineage


def test_plan_of_distinguishes_legacy_helpers_by_message():
    lead_id = uuid.uuid4()
    task_id = uuid.uuid4()
    task = types.SimpleNamespace(
        id=task_id,
        execution_mode=lineage.MODE,
        agent_ids=[str(lead_id)],
        plan_json={"summary": "AI news to Excel"},
    )
    # Reproduce the exact legacy bug: both agent.started rows wrote parent name in `by`
    helpers = {
        task_id: [
            {"role": "helper", "by": "Agentoodle", "task": "Fetch AI news", "_message": "ai_news_researcher started"},
            {"role": "helper", "by": "Agentoodle", "task": "Write Excel", "_message": "excel_news_writer started"},
        ]
    }
    plan = lineage.plan_of(task, helpers)
    names = [n.get("name") for n in plan["agents"] if n.get("role") == "helper"]
    assert names == ["ai_news_researcher", "excel_news_writer"]
    assert len(plan["agents"]) == 3


def test_plan_of_prefers_helper_name_and_persistent_agent_id():
    lead_id = uuid.uuid4()
    h1_id = str(uuid.uuid4())
    task_id = uuid.uuid4()
    task = types.SimpleNamespace(
        id=task_id,
        execution_mode=lineage.MODE,
        agent_ids=[str(lead_id)],
        plan_json={"summary": "Two persistent agents"},
    )
    helpers = {
        task_id: [
            {
                "role": "helper",
                "by": "ai_news_researcher",
                "helper_name": "ai_news_researcher",
                "helper_agent_id": h1_id,
                "task": "Search web",
                "_message": "ai_news_researcher started",
            }
        ]
    }
    plan = lineage.plan_of(task, helpers)
    assert len(plan["agents"]) == 2
    assert plan["agents"][1]["agent_id"] == h1_id
    assert plan["agents"][1]["lifecycle_type"] == "persistent"
