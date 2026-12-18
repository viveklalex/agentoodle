from sqlalchemy import select

from agentoodle.db import SessionLocal
from agentoodle.memory.service import create_edge, create_node, traverse_graph
from agentoodle.models import Agent
from agentoodle.schemas import AgentCreate, MemoryEdgeCreate, MemoryNodeCreate
from agentoodle.services.agents import create_agent, seed_default_agents


def _child(db, name):
    root = db.scalar(select(Agent).where(Agent.is_system.is_(True)))
    return create_agent(db, AgentCreate(name=name, role="researcher", description="test specialist",
                                        lifecycle_type="task", parent_agent_id=root.id))


def test_per_agent_graph_memory_and_traversal():
    with SessionLocal() as db:
        seed_default_agents(db)
        agent = _child(db, "Research Test Agent")
        one = create_node(db, agent.id, MemoryNodeCreate(memory_type="stm", label="Acme was founded", content={"year": 2020}))
        two = create_node(db, agent.id, MemoryNodeCreate(memory_type="ltm", label="Acme is based in Berlin", content={"city": "Berlin"}))
        create_edge(db, MemoryEdgeCreate(source_node_id=one.id, target_node_id=two.id, relationship="same_entity"), actor_agent_id=agent.id)
        graph = traverse_graph(db, one.id, agent.id, depth=2)
        assert len(graph["nodes"]) == 2
        assert graph["edges"][0]["relationship"] == "same_entity"


def test_agent_cannot_traverse_another_agents_private_graph():
    from fastapi import HTTPException
    import pytest
    with SessionLocal() as db:
        seed_default_agents(db)
        first, second = _child(db, "Research Test Agent"), _child(db, "Analysis Test Agent")
        node = create_node(db, first.id, MemoryNodeCreate(memory_type="ltm", label="Private fact", content={"secret": "x"}))
        with pytest.raises(HTTPException) as exc:
            traverse_graph(db, node.id, second.id, depth=1)
        assert exc.value.status_code == 403


def test_anonymous_memory_search_only_returns_explicitly_shared_nodes():
    from agentoodle.memory.service import search_nodes
    with SessionLocal() as db:
        seed_default_agents(db)
        agent = _child(db, "Research Test Agent")
        create_node(db, agent.id, MemoryNodeCreate(memory_type="ltm", label="private-only", content={"x": 1}))
        create_node(db, None, MemoryNodeCreate(memory_type="shared", label="shared-only", content={"x": 2}), scope="shared")
        rows = search_nodes(db, query="", agent_id=None, include_shared=True)
        assert [row.label for row in rows] == ["shared-only"]
        assert search_nodes(db, query="", agent_id=None, include_shared=False) == []
