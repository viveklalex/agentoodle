"""Plan → act → check → re-plan → learn: the general mechanisms (no per-request rules)."""
import asyncio
from types import SimpleNamespace

from agentoodle.orchestration import reviewer
from agentoodle.orchestration.engine import final_from_graph
from agentoodle.overseer.learning import standing, task_succeeded
from agentoodle.planning.prompt_planner import PlannedAgent, PromptPlan, PromptPlanner


def test_broken_critic_labels_the_answer_instead_of_passing_it():
    class Broken:
        async def chat(self, *a, **k):
            raise RuntimeError("model unavailable")

    verdict = asyncio.run(reviewer.review(Broken(), "save a report", "Saved.", [{"name": "x", "arguments": {}, "result": {}}]))
    assert verdict["verdict"] == "unchecked"
    assert "Not verified" in reviewer.unverified_note(verdict)


def test_final_answer_comes_from_the_graph_not_agent_names():
    nodes = [{"key": "lead", "name": "Lead"}, {"key": "a", "name": "Reporter", "depends_on": []},
             {"key": "b", "name": "Thing", "depends_on": ["a"]}]
    out = {"a": {"output": "draft"}, "b": {"output": "final from the end of the graph"}}
    assert final_from_graph(nodes, out) == "final from the end of the graph"
    two_ends = {"a": {"output": "one"}, "c": {"output": "two"}}
    text = final_from_graph([{"key": "a", "name": "A"}, {"key": "c", "name": "C"}], two_ends)
    assert "one" in text and "two" in text


def test_procedures_are_promoted_and_retired_by_outcomes():
    p = SimpleNamespace(successes=3, failures=0, helped=1, hurt=0)
    assert standing(p) == "trusted"
    p.hurt = 3
    assert standing(p) == "retired"
    assert standing(SimpleNamespace(successes=1, failures=0, helped=0, hurt=0)) == "candidate"
    ok = SimpleNamespace(status="completed", result={"execution": {"outcome": "success"}, "outputs": [{"output": "x"}]})
    unconfirmed = SimpleNamespace(status="completed", result={"outputs": [{"output": "x", "unverified": ["part"]}]})
    assert task_succeeded(ok) and not task_succeeded(unconfirmed)


def _plan():
    return PromptPlan(summary="s", agents=[PlannedAgent(key="worker", name="Worker", role="researcher",
                                                         system_prompt="do the work well", requested_tools=[])])


def test_tools_follow_the_models_judgement_not_words():
    names = {"web", "web_collect", "knowledge_query", "knowledge_catalog"}
    needs = {k: False for k in ("web_search", "web_pages", "collect_many", "own_local_data", "web_forms", "screenshot",
                                "save_output", "local_files")}
    # "find the total" contains search/data words, but the model judged it needs nothing: no tools are added.
    plan = _plan()
    PromptPlanner()._apply_web_policy(plan, "find the total of 3 and 4", names, {"worker": []}, needs)
    PromptPlanner()._apply_knowledge_policy(plan, "find the total of 3 and 4", names, {"worker": []}, needs)
    assert plan.agents[0].requested_tools == []
    # A request with none of the words, judged to need job listings and the web, gets both.
    plan = _plan()
    PromptPlanner()._apply_web_policy(plan, "who wants a data engineer in Pune", names, {"worker": []},
                                      {**needs, "collect_many": True, "web_search": True})
    assert {"web_collect", "web"} <= set(plan.agents[0].requested_tools)


def test_integration_apps_come_from_the_judgement():
    names = {"int__telegram_001__search_messages", "int__telegram_001__list_chats", "int__telegram_001__send_message"}
    plan = _plan()
    PromptPlanner()._apply_integration_policy(plan, "message my bot that I'm done", names, {"worker": []},
                                              {"send_chat_message": True, "_apps": ["telegram_001"]})
    assert "int__telegram_001__send_message" in plan.agents[0].requested_tools


def test_retry_is_replanned_and_an_unconfirmed_answer_is_kept(monkeypatch):
    from agentoodle.db import SessionLocal
    from agentoodle.models import Task
    from agentoodle.orchestration.execution_manager import AgentExecutionManager

    with SessionLocal() as db:
        task = Task(prompt="do it", agent_ids=[], status="running")
        db.add(task)
        db.commit()
        seen = []

        async def run_once(node, deps, missing, model):
            seen.append(node.get("replan_note"))
            return {"output": "answer", "tools_used": [], "unverified": ["part one"]}

        manager = AgentExecutionManager(db, task, [{"key": "n", "name": "N", "max_attempts": 2}], run_once,
                                        lambda: None, 1)

        async def fake_replan(key, node, error, notes):
            assert "could not confirm" in error
            return "use another tool"

        monkeypatch.setattr(manager, "_replan", fake_replan)
        summary = asyncio.run(manager.run())
    assert seen == [None, "use another tool"]            # the second attempt got the new approach
    assert summary["nodes"]["n"]["state"] == "succeeded"   # the unconfirmed answer is delivered, labelled, not lost


def test_request_tool_offers_the_closest_tools_and_grants_only_after_approval(monkeypatch):
    from agentoodle.db import SessionLocal
    from agentoodle.hitl import controller as hitl
    from agentoodle.models import Task
    from agentoodle.orchestration import tool_requests
    from agentoodle.schemas import AgentCreate
    from agentoodle.services.agents import create_agent
    from agentoodle.tools.gateway import tool_gateway

    with SessionLocal() as db:
        agent = create_agent(db, AgentCreate(name="Asker", role="researcher", description="asks for tools"))
        task = Task(prompt="read a pdf", agent_ids=[str(agent.id)], status="running")
        db.add(task)
        db.commit()
        from agentoodle.permission_manager import BASELINE_TOOLS
        tool = next(i["name"] for i in tool_gateway.catalog() if i["name"] not in {*(agent.allowed_tools or []), "web", *BASELINE_TOOLS})
        asked: list[str] = []
        found, granted = asyncio.run(tool_requests.handle(db, task, agent, {"need": "search the web"}, hitl_cfg=None,
                                                          check_cancel=lambda: None, asked=asked))
        assert found["matches"] and not granted
        agent.allowed_tools = ["web"]                         # can fetch pages already: told how, nobody is asked, nothing is added
        told, granted = asyncio.run(tool_requests.handle(db, task, agent, {"tool": "web_fetch", "reason": "read a page"}, hitl_cfg=None,
                                                         check_cancel=lambda: None, asked=asked))
        assert "action='fetch'" in told["note"] and not granted and agent.allowed_tools == ["web"] and not asked

        async def approved(**kwargs):
            return hitl.Decision(status="approved", reason=None, modified=None, request_id=None, on_timeout="reject")

        monkeypatch.setattr(hitl, "request_and_wait", approved)
        result, granted = asyncio.run(tool_requests.handle(db, task, agent, {"need": "x", "tool": tool, "reason": "needed"},
                                                           hitl_cfg=None, check_cancel=lambda: None, asked=asked))
        assert granted and tool in agent.allowed_tools
