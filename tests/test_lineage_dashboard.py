"""The Lineage dashboard shows what was recorded: every figure, agent and edge has events behind it."""
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from agentoodle.db import SessionLocal
from agentoodle.main import app
from agentoodle.models import Agent, ExecutionEvent, Task

NOW = datetime.now(timezone.utc)


def _seed(db):
    main = db.query(Agent).filter(Agent.is_system.is_(True)).first()
    if main is None:
        main = Agent(name="Main", role="orchestrator", lifecycle_type="persistent", is_system=True)
        db.add(main)
    finder, writer = Agent(name="Finder", role="researcher", lifecycle_type="temporary"), Agent(name="Writer", role="reporter", lifecycle_type="temporary")
    db.add_all([finder, writer])
    db.flush()
    plan = {"job": {"title": "Market report"}, "agent_id_map": {"find": str(finder.id), "write": str(writer.id)},
            "agents": [{"key": "find", "name": "Finder", "role": "researcher"}, {"key": "write", "name": "Writer", "role": "reporter", "depends_on": ["find"]}]}
    good = Task(prompt="report", execution_mode="dag", agent_ids=[str(finder.id)], status="completed", plan_json=plan, started_at=NOW - timedelta(minutes=9), finished_at=NOW - timedelta(minutes=1))
    bad = Task(prompt="broken", execution_mode="dag", agent_ids=[], status="failed", plan_json={"agents": []})
    db.add_all([good, bad])
    db.flush()

    def e(kind, agent=None, minutes=5, **details):
        db.add(ExecutionEvent(event_type=kind, message=kind, task_id=good.id, agent_id=agent.id if agent else None, details=details, created_at=NOW - timedelta(minutes=minutes)))

    e("agent.delegated", main, 8, child_agent_id=str(finder.id))
    e("agent.started", finder, 8)
    e("tool.completed", finder, 7, tool="web_search")
    e("tool.failed", finder, 7, tool="web_fetch", error="404")
    e("llm.response", finder, 6, latency_ms=2000)
    e("llm.response", writer, 4, latency_ms=4000)
    e("agent.completed", finder, 6)
    e("agent.message.relayed", finder, 5, sender_agent_id=str(finder.id), recipient_agent_id=str(writer.id))
    e("agent.started", writer, 5)
    e("agent.completed", writer, 2)
    db.commit()
    return str(finder.id), str(writer.id), str(good.id)


def test_figures_edges_and_flow_come_from_the_records():
    with TestClient(app) as client, SessionLocal() as db:
        finder, writer, job = _seed(db)
        d = client.get("/api/v1/lineage/dashboard?hours=24").json()
        k = {x["key"]: x["value"] for x in d["kpis"]}
        had = {x["key"]: x.get("note") for x in d["kpis"]}
        assert (had["jobs"], had["agents"], k["tasks"], k["success"], k["failed"], k["latency"], k["communications"]) == ("2", "2", 2, 50.0, 1, 3.0, 2)
        d = client.get("/api/v1/lineage/dashboard?hours=24&show=all").json()
        edges = {(e["from"], e["to"]): e for e in d["graph"]["edges"]}
        assert edges[(finder, writer)]["count"] == 1 and edges[(finder, writer)]["kind"] == "communication"
        assert edges[("orchestrator", f"job:{job}")]["kind"] == edges[(f"job:{job}", finder)]["kind"] == "control"
        assert (f"job:{job}", writer) not in edges                                # the writer waits for the finder: the job does not start it
        one = client.get(f"/api/v1/lineage/dashboard?job={job}").json()
        edges = {(e["from"], e["to"]): e for e in one["graph"]["edges"]}
        assert edges[("orchestrator", finder)]["kind"] == "control" and ("orchestrator", writer) not in edges      # nothing recorded: no edge drawn
        assert [(s["name"], s["stage"], s["state"], s["after"]) for s in one["flow"]["steps"]] == [("Finder", 0, "completed", []), ("Writer", 1, "completed", ["Finder"])]
        assert sum(p["tasks"] for p in one["series"]["points"]) == 2
        assert [t["ok"] for t in client.get(f"/api/v1/lineage/dashboard/agent/{finder}").json()["tasks"]].count(False) == 1


def test_a_job_without_a_drawn_plan_counts_and_opens_with_its_agent():
    with TestClient(app) as client, SessionLocal() as db:
        a = Agent(name="Market Explorer", role="explorer", lifecycle_type="temporary")
        db.add(a)
        db.flush()
        t = Task(prompt="Is the port open again?", agent_ids=[str(a.id)], status="completed", finished_at=NOW)
        db.add(t)
        db.commit()
        assert {x["key"]: x.get("note") for x in client.get("/api/v1/lineage/dashboard?hours=24").json()["kpis"]}["jobs"] == "1"
        one = client.get(f"/api/v1/lineage/dashboard?job={t.id}").json()
        assert [s["name"] for s in one["flow"]["steps"]] == ["Market Explorer"] and [n["label"] for n in one["graph"]["nodes"]] == ["Market Explorer"]
        assert client.get("/api/v1/lineage/jobs").json()["jobs"][0]["agent_count"] == 1
        assert "Market Explorer" in client.get(f"/api/v1/lineage/jobs/{t.id}").text


def test_nothing_recorded_shows_nothing_and_unknown_jobs_are_refused():
    with TestClient(app) as client:
        d = client.get("/api/v1/lineage/dashboard?hours=24").json()
        assert all(e["from"] == "orchestrator" or e["from"].startswith("job:") for e in d["graph"]["edges"]) and d["communications"] == [] and {x["key"]: x["value"] for x in d["kpis"]}["success"] is None
        assert client.get("/api/v1/lineage/dashboard?job=00000000-0000-0000-0000-000000000009").status_code == 404


def _shape(d):
    return {w["title"]: (w["state"], w["active"], w["agents"]) for w in d["work"]}


def test_the_graph_is_drawn_by_job_with_each_jobs_state_and_only_active_ones():
    from agentoodle.models import AgentSchedule

    with TestClient(app) as client, SessionLocal() as db:
        shared, own, old = (Agent(name=n, role=r, lifecycle_type="persistent") for n, r in (("Reader", "researcher"), ("Reporter", "reporter"), ("Old", "researcher")))
        db.add_all([shared, own, old])
        db.flush()
        day = AgentSchedule(name="Daily prices", cron_expression="0 9 * * *", timezone="UTC", prompt="prices", agent_ids=[str(shared.id)], next_run_at=NOW + timedelta(hours=5))
        off = AgentSchedule(name="Switched off", cron_expression="0 9 * * *", timezone="UTC", prompt="x", agent_ids=[str(old.id)], enabled=False, next_run_at=NOW + timedelta(hours=5))
        run = Task(prompt="Market report", agent_ids=[str(shared.id), str(own.id)], status="running", started_at=NOW)
        db.add_all([day, off, run])
        db.flush()
        db.add_all([Task(prompt="one part of it", agent_ids=[str(own.id)], status="running", trigger_json={"parent_task_id": str(run.id)}),
                    Task(prompt="Finished long ago", agent_ids=[str(old.id)], status="completed", finished_at=NOW), Task(prompt="Held", agent_ids=[str(old.id)], status="blocked", error="paused by overseer"),
                    Task(prompt="prices", agent_ids=[str(shared.id)], status="completed", schedule_id=day.id, finished_at=NOW)])
        db.add(ExecutionEvent(event_type="agent.started", message="", task_id=run.id, agent_id=own.id, details={}, created_at=NOW))
        db.commit()
        d = client.get("/api/v1/lineage/dashboard?hours=24").json()
        work = _shape(d)
        assert work["Daily prices"] == ("scheduled", True, 1) and work["Market report"] == ("running", True, 2) and "one part of it" not in work     # a part belongs to its job
        assert work["Switched off"][:2] == ("paused", False) and work["Held"][:2] == ("paused", False) and work["Finished long ago"][:2] == ("finished", False)
        nodes = {n["label"]: n for n in d["graph"]["nodes"] if ":" not in n["id"]}           # without those of the platform's own daily job
        assert set(nodes) == {"Reader", "Reporter"} and {"Daily prices", "Market report"} <= {g["label"] for g in d["graph"]["groups"]}
        assert len(nodes["Reader"]["jobs"]) == 2 and nodes["Reporter"]["state"] == "active"                                                        # one agent, two jobs, drawn once
        assert sum(e["to"] == nodes["Reader"]["id"] and e["from"].startswith("job:") for e in d["graph"]["edges"]) == 2
        assert {k["key"]: k["value"] for k in d["kpis"]}["agents"] == len(d["graph"]["nodes"])
        every = client.get("/api/v1/lineage/dashboard?hours=24&show=all").json()
        assert "Old" in {n["label"] for n in every["graph"]["nodes"]}


def test_a_watcher_is_only_called_watching_while_it_makes_its_rounds():
    import time

    from agentoodle.cognition.models import Cursor
    from agentoodle.overseer.models import WatchTopic

    with TestClient(app) as client, SessionLocal() as db:
        db.add(WatchTopic(topic="Shipping", keywords=["container ship"], sources=["rss"], enabled=True))
        kernel = db.get(Cursor, "kernel") or Cursor(name="kernel", position="", data={})
        kernel.data = {"perceive": time.time() - 30}
        db.add(kernel)
        db.commit()
        rounds = lambda: {w["id"]: w["state"] for w in client.get("/api/v1/lineage/dashboard").json()["work"] if w["kind"] == "watcher"}  # noqa: E731
        assert rounds()["watch:self"] == "watching"
        kernel.data = {"perceive": time.time() - 86400}
        db.commit()
        assert rounds()["watch:self"] == "failed"


def test_beside_an_answer_the_agent_shows_how_the_job_ended():
    """The one loop reports no end of its own: the row said "idle" under a finished answer (2026-12-26)."""
    with TestClient(app) as client, SessionLocal() as db:
        main = db.query(Agent).filter(Agent.is_system.is_(True)).first()
        for status, shown in (("completed", "completed"), ("failed", "failed"), ("cancelled", "cancelled"), ("running", "running")):
            job = Task(prompt="p", status=status, agent_ids=[str(main.id)], plan_json={"agents": [{"key": "main", "name": "Agentoodle"}], "agent_id_map": {"main": str(main.id)}})
            db.add(job)
            db.flush()
            db.add(ExecutionEvent(event_type="llm.response", message="m", task_id=job.id, agent_id=main.id, details={}))
            db.commit()
            nodes = client.get(f"/api/v1/lineage/jobs/{job.id}").json()["nodes"]
            assert [n["status"] for n in nodes if n.get("agent_id") == str(main.id)] == [shown]
