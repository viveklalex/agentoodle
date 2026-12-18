from datetime import datetime, timedelta, timezone
from sqlalchemy import select
from agentoodle.db import SessionLocal
from agentoodle.models import Agent, AgentPermission
from agentoodle.permission_manager import permission_manager
from agentoodle.services.agents import seed_default_agents, create_agent
from agentoodle.schemas import AgentCreate
from agentoodle.apps.workspace import workspace_manager


def test_workspace_agent_tool_permissions_are_source_scoped():
    with SessionLocal() as db:
        seed_default_agents(db)
        root = db.scalar(select(Agent).where(Agent.is_system.is_(True)))
        agent = create_agent(db, AgentCreate(name="Scoped Agent", role="worker", description="test", parent_agent_id=root.id))
        agent.allowed_tools = ["workspace_record_upsert"]
        db.add(AgentPermission(agent_id=agent.id, resource_type="tool", resource_name="workspace_record_upsert",
                               permission="execute", status="active", scope_json={"source_ids": ["source-a"]}))
        db.commit()
        assert permission_manager.can_execute_tool(db, agent, "workspace_record_upsert", {"source_id": "source-a"})
        assert not permission_manager.can_execute_tool(db, agent, "workspace_record_upsert", {"source_id": "source-b"})
        assert not permission_manager.can_execute_tool(db, agent, "workspace_record_upsert", {})


def test_workspace_upsert_deduplicates_by_unique_identifier_beyond_recent_window():
    from asyncio import run
    from agentoodle.tools.gateway import tool_gateway
    from agentoodle.models import WorkspaceRecord
    from sqlalchemy import select

    with SessionLocal() as db:
        _dataset, source = workspace_manager.create_dataset(db, {
            "name": "Bookmark tracker", "columns": [
                {"name": "url", "type": "url"}, {"name": "title", "type": "text"},
                {"name": "status", "type": "text"},
            ]
        })
        existing = workspace_manager.add_record(db, _dataset, {"url": "https://example.com/a", "title": "Old", "status": "saved"})
        db.commit()
        result = run(tool_gateway._workspace_record_upsert({
            "source_id": str(source.id),
            "data": {"url": "https://example.com/a", "title": "Updated", "status": "read"},
        }))
        assert result["status"] == "updated"
        assert result["record_id"] == str(existing.id)
        db.expire_all()
        rows = list(db.scalars(select(WorkspaceRecord).where(WorkspaceRecord.dataset_id == _dataset.id)))
        assert len(rows) == 1
        assert rows[0].data_json["title"] == "Updated"
