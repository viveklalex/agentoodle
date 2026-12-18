"""Output Evaluation engine + shared Human-in-the-Loop controller."""
import asyncio
import json

from sqlalchemy import select

from agentoodle.db import SessionLocal
from agentoodle.hitl import controller as hitl
from agentoodle.hitl.evaluation import evaluate, extract_json
from agentoodle.models import Agent, ApprovalHistory, ApprovalRequest, OutputEvaluation, Task
from agentoodle.orchestration.execution_manager import AgentExecutionManager, classify

JOBS = [
    {"title": "Data Engineer", "company": "A", "country": "Germany", "salary": 72000, "match_score": 88, "link": "https://a.example/1"},
    {"title": "Senior Data Engineer", "company": "B", "country": "India", "salary": 40000, "match_score": 65, "link": "https://b.example/2"},
]
SCHEMA = {"type": "array", "items": {"type": "object", "required": ["title", "link"],
                                     "properties": {"title": {"type": "string"}, "link": {"type": "string"}}}}


def test_extract_json_from_fenced_or_embedded_answers():
    assert extract_json("Here you go:\n```json\n[1, 2]\n```") == [1, 2]
    assert extract_json('Result {"a": 1} done') == {"a": 1}
    assert extract_json("no json here") is None


def test_schema_business_rules_and_quality_are_deterministic():
    text = json.dumps(JOBS)
    rules = [
        {"field": "country", "op": "ne", "value": "India", "action": "require_approval", "message": "non-India role"},
        {"field": "salary", "op": "lt", "value": 50000, "action": "fail", "message": "salary below 50k"},
        {"field": "match_score", "op": "lt", "value": 70, "action": "flag"},
    ]
    result = evaluate(text, output_format="json", schema=SCHEMA, rules=rules,
                      quality={"required_fields": ["title", "link"], "min_sources": 2}, objective="data engineer jobs")
    by_name = {c["name"]: c for c in result["checks"]}
    assert by_name["schema"]["ok"] is True
    assert by_name["sources"]["ok"] is True
    assert by_name["country ne India"]["ok"] is False and "Germany" in by_name["country ne India"]["detail"]
    assert by_name["salary lt 50000"]["ok"] is False and "40000" in by_name["salary lt 50000"]["detail"]
    assert result["action"] == "fail"  # the strongest triggered action wins
    clean = evaluate(json.dumps([JOBS[0]]), schema=SCHEMA,
                     rules=[{"field": "salary", "op": "lt", "value": 50000, "action": "fail"}])
    assert clean["passed"] and clean["action"] == "pass"


def test_quality_failures_use_on_fail_and_schema_errors_are_explained():
    bad = evaluate('[{"title": "x"}]', schema=SCHEMA, on_fail="retry")
    assert bad["action"] == "retry" and "link" in bad["summary"]
    weak = evaluate("I could not find anything.", quality={"min_length": 50, "min_relevance": 0.5},
                    objective="Find data engineer jobs in Berlin")
    assert weak["action"] == "require_approval" and not weak["passed"]
    conf = evaluate("Answer. Confidence: 0.4", quality={"min_confidence": 0.7})
    assert conf["checks"][0]["ok"] is False


def _agent_and_task():
    with SessionLocal() as db:
        agent = Agent(name="Mailer", system_prompt="You send mail.", metadata_json={"agent_key": "mailer"})
        task = Task(prompt="email the report", status="running", agent_ids=[])
        db.add_all([agent, task])
        db.commit()
        cfg = hitl.save_hitl_config(db, agent.id, {"tool_policies": {"send_email": "always", "*delete*": "always"},
                                                   "timeout_seconds": 60, "on_timeout": "reject"})
        db.commit()
        db.refresh(agent)
        db.refresh(task)
        db.refresh(cfg)
        db.expunge_all()
        return agent, task, cfg


def test_tool_policy_matching():
    agent, _, cfg = _agent_and_task()
    assert hitl.tool_policy(cfg, "int__gmail_001__send_email") == "always"
    assert hitl.tool_policy(cfg, "mcp__filesystem__delete_file") == "always"
    assert hitl.tool_policy(cfg, "web_search") == "never"
    assert hitl.is_sensitive("int__telegram_001__send_message") and not hitl.is_sensitive("web_search")


def _decide_soon(action, modified=None, delay=0.2):
    async def go():
        await asyncio.sleep(delay)
        with SessionLocal() as db:
            request = db.scalar(select(ApprovalRequest).where(ApprovalRequest.status == "pending"))
            hitl.decide_hitl(db, request, action, "reviewer", "checked", modified)
            db.commit()
    return go()


def test_request_waits_for_a_person_and_applies_modification():
    agent, task, cfg = _agent_and_task()

    async def scenario():
        waiter = hitl.request_and_wait(task_id=task.id, agent=agent, kind="hitl_tool", resource="send_email",
                                       description="send", payload={"tool": "send_email", "arguments": {"to": "a@x"}},
                                       cfg=cfg, poll_seconds=0.05)
        decision, _ = await asyncio.gather(waiter, _decide_soon("modify", {"to": "b@x"}))
        return decision

    decision = asyncio.run(scenario())
    assert decision.status == "modified" and decision.modified == {"to": "b@x"} and decision.proceed
    with SessionLocal() as db:
        request = db.scalar(select(ApprovalRequest))
        assert request.node_key == "mailer" and request.payload["arguments"] == {"to": "a@x"}
        actions = [h.action for h in db.scalars(select(ApprovalHistory).order_by(ApprovalHistory.created_at))]
        assert actions == ["requested", "modified"]


def test_timeout_applies_on_timeout_action():
    agent, task, cfg = _agent_and_task()
    cfg.timeout_seconds = 0  # already overdue
    decision = asyncio.run(hitl.request_and_wait(task_id=task.id, agent=agent, kind="hitl_final", resource="out",
                                                 description="final", payload={"output": "x"}, cfg=cfg, poll_seconds=0.05))
    assert decision.status == "timed_out" and not decision.proceed
    assert classify(hitl.HumanRejected("rejected")) == "fatal"


def test_waiting_for_a_human_pauses_the_node_timeout():
    task = Task(prompt="t", status="running", agent_ids=[])

    async def slow_but_mostly_waiting(node, deps, missing, model):
        clock = hitl.HITL_PAUSE.get()
        clock.start()
        await asyncio.sleep(0.6)  # human review time: not counted
        clock.stop()
        await asyncio.sleep(0.1)
        return {"output": "ok"}

    with SessionLocal() as db:
        db.add(task)
        db.commit()
        manager = AgentExecutionManager(db, task, [{"key": "a", "name": "A", "depends_on": []}],
                                        slow_but_mostly_waiting, lambda: None, max_parallel=1)
        result = asyncio.run(manager._run_with_deadline({"key": "a"}, {}, [], None, 0.4))
    assert result["output"] == "ok"


def test_evaluate_output_records_evaluation_row():
    agent, task, _ = _agent_and_task()
    with SessionLocal() as db:
        hitl.save_output_config(db, agent.id, {"output_format": "json", "schema": SCHEMA, "on_fail": "retry",
                                               "rules": [{"field": "country", "op": "eq", "value": "India", "action": "require_approval"}]})
        db.commit()
        agent_row, task_row = db.get(Agent, agent.id), db.get(Task, task.id)
        result, row = hitl.evaluate_output(db, task_row, agent_row, json.dumps(JOBS))
        assert result["action"] == "require_approval"
        assert db.scalar(select(OutputEvaluation)).node_key == "mailer"
