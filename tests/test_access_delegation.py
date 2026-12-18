import pytest

from agentoodle import fsguard
from agentoodle.access import service as access
from agentoodle.db import SessionLocal
from agentoodle.models import Agent
from agentoodle.permission_manager import permission_manager


def _agents(db):
    root = Agent(name="Orchestrator", role="system", system_prompt=".", is_system=True)
    mgr = Agent(name="Manager", role="manager", system_prompt=".")
    child = Agent(name="Researcher", role="worker", system_prompt=".")
    grand = Agent(name="Analyst", role="worker", system_prompt=".")
    db.add_all([root, mgr, child, grand])
    db.flush()
    mgr.parent_agent_id, child.parent_agent_id, grand.parent_agent_id = root.id, mgr.id, child.id
    db.flush()
    return root, mgr, child, grand


def test_child_gets_only_what_parent_holds():
    with SessionLocal() as db:
        root, mgr, child, _ = _agents(db)
        access.delegate(db, root, mgr, "tool", "web_search")
        access.delegate(db, mgr, child, "tool", "web_search")
        with pytest.raises(access.DelegationRefused):
            access.delegate(db, mgr, child, "tool", "terminal")
        assert permission_manager.can_execute_tool(db, child, "web_search")
        assert not permission_manager.can_execute_tool(db, child, "terminal")


def test_revoking_parent_grant_cascades_down_the_chain():
    with SessionLocal() as db:
        root, mgr, child, grand = _agents(db)
        g = access.delegate(db, root, mgr, "tool", "web_search")
        access.delegate(db, mgr, child, "tool", "web_search")
        access.delegate(db, child, grand, "tool", "web_search")
        revoked = access.revoke(db, g.id, "owner")
        assert len(revoked) == 3
        for a in (mgr, child, grand):
            assert not permission_manager.can_execute_tool(db, a, "web_search")
            assert "web_search" not in (a.allowed_tools or [])


def test_stop_agent_pauses_descendants_and_revokes():
    with SessionLocal() as db:
        root, mgr, child, grand = _agents(db)
        access.delegate(db, root, mgr, "tool", "web_search")
        access.delegate(db, mgr, child, "tool", "web_search")
        out = access.stop_agent(db, mgr.id)
        assert set(out["stopped"]) == {"Manager", "Researcher", "Analyst"}
        assert child.status == "paused" and not access.active_grants(db, child.id)
        with pytest.raises(access.DelegationRefused):
            access.stop_agent(db, root.id)


def test_folder_deny_rule_blocks_reads_and_writes(tmp_path):
    with SessionLocal() as db:
        _, mgr, child, _ = _agents(db)
        secret = tmp_path / "secret"
        secret.mkdir()
        fsguard.add_grant(db, str(secret), ["read", "create", "modify"], mode="deny")
        refusal = fsguard.folder_rule_refusal(db, child, "mcp__computer_files__files",
                                              {"action": "read", "path": str(secret / "a.txt")}, [])
        assert refusal and refusal["blocked_by"] == "folder_rule"
        assert fsguard.folder_rule_refusal(db, child, "mcp__computer_files__files",
                                           {"action": "read", "path": str(tmp_path / "ok.txt")}, []) is None


def test_folder_rule_for_one_agent_only(tmp_path):
    with SessionLocal() as db:
        _, mgr, child, _ = _agents(db)
        fsguard.add_grant(db, str(tmp_path), ["read"], mode="deny", agent_id=child.id)
        args = {"action": "read", "path": str(tmp_path / "x")}
        assert fsguard.folder_rule_refusal(db, child, "mcp__computer_files__files", args, [])
        assert fsguard.folder_rule_refusal(db, mgr, "mcp__computer_files__files", args, []) is None


def test_overview_lists_grants_and_checks():
    with SessionLocal() as db:
        root, mgr, *_ = _agents(db)
        access.delegate(db, root, mgr, "tool", "web_search")
        db.commit()
        ov = access.overview(db)
        names = {a["name"]: a for a in ov["agents"]}
        assert names["Manager"]["grants"][0]["name"] == "web_search"
        assert [c["check"] for c in ov["checks"]] == ["overseer", "grant", "folder_rule", "fs_protection", "opa"]


def test_subjob_agents_only_get_what_the_starting_agent_holds():
    from agentoodle.agents.factory import agent_factory
    from agentoodle.models import Task
    from agentoodle.services.agents import seed_default_agents

    with SessionLocal() as db:
        seed_default_agents(db)
        root = db.scalar(__import__("sqlalchemy").select(Agent).where(Agent.is_system.is_(True)))
        owner = Agent(name="Lead Researcher", role="manager", system_prompt=".")
        db.add(owner)
        db.flush()
        g = access.delegate(db, root, owner, "tool", "web_search")
        task = Task(prompt="sub", status="planning", agent_ids=[], trigger_json={"parent_agent_id": str(owner.id)})
        db.add(task)
        db.flush()
        plan = {"agents": [{"key": "w", "name": "Sub Worker", "role": "researcher", "lifecycle_type": "task",
                            "requested_tools": ["web_search", "mcp__terminal__run_command"], "parent_key": None}]}
        ids = agent_factory.materialize(db, task.id, plan)
        worker = db.get(Agent, ids["w"])
        assert worker.parent_agent_id == owner.id
        assert permission_manager.can_execute_tool(db, worker, "web_search")
        assert not permission_manager.can_execute_tool(db, worker, "mcp__terminal__run_command")
        access.revoke(db, g.id)                       # owner loses it -> the sub-job worker loses it too
        assert not permission_manager.can_execute_tool(db, worker, "web_search")
