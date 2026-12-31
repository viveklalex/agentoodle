import pytest
from fastapi import HTTPException
from sqlalchemy import select

from agentoodle.api.routes import memory as api
from agentoodle.db import SessionLocal
from agentoodle.evomind.storage import EvoAssertion, EvoEvidence, EvoEdge
from agentoodle.evomind.work import create_assertion_node, record_work, search_work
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
        one = create_assertion_node(db, agent.id, MemoryNodeCreate(memory_type="stm", label="Acme was founded", content={"year": 2020}))
        two = create_assertion_node(db, agent.id, MemoryNodeCreate(memory_type="ltm", label="Acme is based in Berlin", content={"city": "Berlin"}))
        api.add_agent_memory_edge(agent.id, MemoryEdgeCreate(source_node_id=one["id"], target_node_id=two["id"], relationship="same_entity"), db)
        graph = api.get_agent_memory_graph(agent.id, one["id"], 2, db)
        assert {n["title"] for n in graph["nodes"]} == {"Acme was founded", "Acme is based in Berlin"} and graph["nodes"][0]["content"]
        assert [e["relationship"] for e in graph["edges"]] == ["same_entity"]


def test_agent_cannot_reach_another_agents_private_memory():
    with SessionLocal() as db:
        seed_default_agents(db)
        first, second = _child(db, "Research Test Agent"), _child(db, "Analysis Test Agent")
        theirs = create_assertion_node(db, first.id, MemoryNodeCreate(memory_type="ltm", label="Private fact", content={"secret": "x"}))
        own = create_assertion_node(db, second.id, MemoryNodeCreate(memory_type="ltm", label="Own fact", content={"x": 1}))
        for asked in (lambda: api.get_agent_memory_graph(second.id, theirs["id"], 1, db),
                      lambda: api.add_agent_memory_edge(second.id, MemoryEdgeCreate(source_node_id=own["id"], target_node_id=theirs["id"], relationship="x"), db)):
            with pytest.raises(HTTPException) as exc:
                asked()
            assert exc.value.status_code == 403


def test_who_does_not_say_who_it_is_finds_only_what_is_shared():
    with SessionLocal() as db:
        seed_default_agents(db)
        agent = _child(db, "Research Test Agent")
        create_assertion_node(db, agent.id, MemoryNodeCreate(memory_type="ltm", label="private-only", content={"x": 1}))
        create_assertion_node(db, None, MemoryNodeCreate(memory_type="shared", label="shared-only", content={"x": 2}), scope="shared")
        assert [r["title"] for r in search_work(db)] == ["shared-only"]


def test_what_came_from_a_connected_app_is_not_found_by_every_agent():
    """After the move to EvoMind the mails and messages of the apps stood in the search of every agent (2026-12-31)."""
    from memory_rows import row

    with SessionLocal() as db:
        seed_default_agents(db)
        agent = _child(db, "Research Test Agent")
        mail = row("Mail about the marmot", {"text": "marmot"}, "owner_private", kind="message")
        mail.namespace = "google_gmail_001"
        db.add(mail)
        db.commit()
        assert not search_work(db, "marmot", agent=agent) and search_work(db, "marmot", everything=True)


def test_a_memory_is_kept_whole_and_what_the_person_deletes_is_gone():
    with SessionLocal() as db:
        seed_default_agents(db)
        agent = _child(db, "Research Test Agent")
        node = record_work(db, agent, None, "Long one", "y" * 50_000, data={"rows": list(range(500)), "deep": [[[[[[[["bottom"]]]]]]]]})
        db.commit()
        db.refresh(node)
        assert len(node.value_json["summary"]) == 50_000 and len(node.value_json["data"]["rows"]) == 500 and "bottom" in str(node.value_json["data"]["deep"])
        api.delete_memory_node(node.assertion_id, db)
        assert not db.scalar(select(EvoAssertion)) and not db.scalar(select(EvoEdge)) and not db.scalar(select(EvoEvidence))
