"""The chat picks charts, networks, diagrams, pictures, boards and agents by facts, and checks what it shows."""
import asyncio
from types import SimpleNamespace as NS

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from agentoodle.apps.generator import AppGenerationError, app_generator
from agentoodle.apps.service import platform_source
from agentoodle.chatcaps import boards, tables
from agentoodle.db import Base
from agentoodle.models import Agent, ExecutionEvent, GeneratedApp, Task


@pytest.fixture()
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine, expire_on_commit=False)() as s:
        yield s


def test_the_platforms_own_activity_can_be_asked_in_sql(db):
    agent = Agent(name="Writer", role="writer")
    db.add(agent)
    db.flush()
    db.add_all([Task(prompt="a", status="failed", agent_ids=[str(agent.id)]), Task(prompt="b", status="completed", agent_ids=[])])
    db.add(ExecutionEvent(event_type="llm.response", message="", agent_id=agent.id, details={"model": "m", "latency_ms": 120.5, "total_tokens": 10}))
    db.add(ExecutionEvent(event_type="tool.failed", message="", agent_id=agent.id, details={"tool": "web", "ok": False}))
    db.commit()
    with tables.opened() as t:
        tables.load_platform(t, db)
        assert t.query("SELECT COUNT(*) FROM jobs WHERE status = 'failed'")["rows"] == [[1]]
        assert t.query("SELECT agent, AVG(latency_ms) FROM model_calls GROUP BY 1")["rows"] == [["Writer", 120.5]]
        assert t.query("SELECT tool FROM tool_calls WHERE NOT succeeded AND at > now() - INTERVAL 1 DAY")["rows"] == [["web"]]
        for bad in ("DELETE FROM jobs", "SELECT * FROM read_csv('x')", "SELECT * FROM secrets"):
            with pytest.raises(ValueError):
                t.query(bad)
        folder = t.folder
    assert not folder.exists()


@pytest.fixture()
def board(db):
    source = platform_source(db)
    w = lambda i, t: {"id": i, "type": "metric", "title": t, "source_id": str(source.id), "sql": "SELECT COUNT(*) AS n FROM jobs", "value_field": "n"}  # noqa: E731
    app = GeneratedApp(name="Agents", description="d", prompt="", app_spec={"title": "Agents", "description": "d", "widgets": [w("a", "Jobs"), w("b", "Runs")]},
                       source_ids=[str(source.id)], status="active", refresh_seconds=15)
    db.add_all([app, Task(prompt="a", status="failed", agent_ids=[])])
    db.commit()
    tables._live = (0.0, None)
    return app, source


def plan(monkeypatch, *answers):
    left = list(answers)

    async def ask(system, user):
        return left.pop(0)
    monkeypatch.setattr(app_generator, "_ask", ask)


def test_adding_to_a_board_keeps_everything_else_and_repairs_a_broken_query(db, board, monkeypatch):
    app, source = board
    broken = {"type": "metric", "title": "Failures", "source_id": str(source.id), "sql": "SELECT COUNT(*) AS f FROM jobs WHERE nothere = 1", "value_field": "f"}
    plan(monkeypatch, {"add": [broken], "change": [], "remove": [], "title": "", "description": ""},
         {"widgets": [{**broken, "sql": "SELECT COUNT(*) AS f FROM jobs WHERE status = 'failed'", "value_field": "wrong"}]})
    got = asyncio.run(boards.change_board(db, app, "add failures"))
    assert [w["title"] for w in app.app_spec["widgets"]] == ["Jobs", "Runs", "Failures"] and app.app_spec["widgets"][2]["value_field"] == "f"
    assert "added Failures" in got["message"] and app.spec_version == 2


def test_a_change_that_does_nothing_or_empties_the_board_is_refused(db, board, monkeypatch):
    app, _ = board
    for answer in ({"add": [], "change": [], "remove": ["zzz"]}, {"add": [], "change": [], "remove": ["a", "b"]}):
        plan(monkeypatch, answer)
        with pytest.raises(AppGenerationError):
            asyncio.run(boards.change_board(db, app, "x"))
    assert len(app.app_spec["widgets"]) == 2


def test_a_new_board_is_looked_over_with_the_rows_that_came(db, board, monkeypatch):
    """Job offers had been shown from the platform's own jobs, three times under three titles: every query had worked."""
    _, source = board
    w = lambda i, t, sql: {"id": i, "type": "table", "title": t, "source_id": str(source.id), "sql": sql}  # noqa: E731
    seen = []
    answers = [{"title": "Offers", "widgets": [w("o", "Job offers", "SELECT request FROM jobs"), w("s", "Runs by outcome", "SELECT status FROM jobs"), w("d", "All jobs", "SELECT status FROM jobs")]},
               {"look": [], "change": [{"id": "s", "widget": {"title": "Outcomes"}}], "remove": ["o", "d"], "not_there": "Job offers are in none of the sources."}]

    async def ask(system, user):
        seen.append(user)
        return answers.pop(0)
    monkeypatch.setattr(app_generator, "_ask", ask)
    spec = asyncio.run(app_generator.generate("the job offers found, and outcomes", [source], db=db))
    assert [x["title"] for x in spec["widgets"]] == ["Outcomes"] and spec["not_there"].startswith("Job offers")
    assert {"request": "a"} in seen[1]["new_widgets"][0]["first_rows"] and seen[1]["new_widgets"][0]["rows_come_from"] == "what this platform itself did"
    answers[:] = [{"title": "Offers", "widgets": [w("o", "Job offers", "SELECT request FROM jobs")]}, {"remove": ["o"], "not_there": "No offers."}]
    with pytest.raises(AppGenerationError, match="No offers"):
        asyncio.run(app_generator.generate("job offers", [source], db=db))                             # nothing is better than a board that shows something else


def test_the_look_sees_what_was_there_before_and_can_finish_the_change(db, board, monkeypatch):
    """"Every figure only once" had been done for the new figure, and the old ones stayed on the board twice."""
    app, source = board
    added = {"type": "table", "title": "Outcomes", "source_id": str(source.id), "sql": "SELECT status FROM jobs"}
    plan(monkeypatch, {"add": [added]}, {"look": [], "remove": ["b"]})
    asyncio.run(boards.change_board(db, app, "add the outcomes, and every figure only once"))
    assert [w["title"] for w in app.app_spec["widgets"]] == ["Jobs", "Outcomes"]


def test_texts_of_the_persons_database_do_not_leave_it_for_the_look(monkeypatch):
    monkeypatch.setattr(app_generator, "_rows", lambda *a: [{"name": "Anna B.", "total": 12.5}])
    source = type("S", (), {"id": "s1", "kind": "postgresql", "name": "Shop"})()
    seen = app_generator._seen({"id": "a", "type": "table", "title": "t", "source_id": "s1", "sql": "SELECT 1"}, [source], object())
    assert seen["first_rows"] == [{"name": "(a text)", "total": 12.5}] and "Anna" not in str(seen)


def test_every_agent_knows_the_connected_databases(monkeypatch):
    monkeypatch.setattr(tables, "connected", lambda db: [type("S", (), {"name": "Shop orders", "schema_json": {"tables": [{"name": "customers"}, {"name": "orders"}]}})()])
    assert "- Shop orders: customers, orders" in tables.at_hand(None)
    monkeypatch.setattr(tables, "connected", lambda db: [])
    assert tables.at_hand(None) == ""


def reply(refuses=False, new_request=False, agrees=False):
    return {"reply_means": "", "refuses": refuses, "new_request": new_request, "agrees": agrees}


def test_agents_calculate_over_files_without_being_able_to_change_anything(tmp_path, monkeypatch):
    from agentoodle import fsguard
    from agentoodle.tools.gateway import tool_gateway

    (tmp_path / "sales.csv").write_text("region,revenue\nNorth,10\nSouth,5\nNorth,7\n", encoding="utf-8")
    monkeypatch.setattr(tool_gateway, "workspace", tmp_path.resolve())
    call = lambda **a: asyncio.run(tool_gateway._workspace_query({"paths": ["sales.csv"], **a}))  # noqa: E731
    assert "region" in call()["tables"]
    assert call(sql="SELECT region, SUM(revenue) FROM sales GROUP BY 1 ORDER BY 1")["rows"] == [["North", 17], ["South", 5]]
    for bad in ("DROP TABLE sales", "COPY sales TO 'x.csv'", "SELECT * FROM read_csv('C:/secret.csv')", "SELECT 1; DELETE FROM sales"):
        assert call(sql=bad)["ok"] is False
    assert [f.name for f in tmp_path.iterdir()] == ["sales.csv"]
    with pytest.raises(ValueError):
        call(paths=["../outside.csv"])
    assert fsguard.effects("workspace_query", {"paths": ["sales.csv"], "sql": "SELECT 1"}) == []


@pytest.mark.parametrize("answer, same", [({"different": False}, True), ({"different": True}, False), ({}, False), (None, False)])
def test_jobs_with_the_same_words_are_merged_only_when_one_result_serves_both(db, answer, same, monkeypatch):
    from agentoodle.overseer.brain import Brain

    jobs = [Task(prompt="revenue as a pie chart", status="running", agent_ids=[]), Task(prompt="revenue as a line chart", status="queued", agent_ids=[])]
    db.add_all(jobs)
    db.commit()

    async def reply(*a, **k):
        return answer
    brain = Brain.__new__(Brain)
    brain.llm_json = reply
    assert asyncio.run(brain.same_work(db, [str(j.id) for j in jobs])) is same


@pytest.mark.parametrize("works", [True, False])
def test_an_approved_tool_goes_live_only_after_its_trial_run_works(db, works, monkeypatch):
    from agentoodle.approvals.manager import ApprovalManager
    from agentoodle.models import ApprovalRequest, CustomTool
    from agentoodle.tools import custom

    ran = []
    monkeypatch.setattr(custom, "execute", lambda code, args, timeout_seconds=60: ran.append(args) or ({"ok": True, "result": 2} if works else {"ok": False, "stderr": "KeyError: 'text'"}))
    agent, task = Agent(name="Maker", role="engineer", allowed_tools=[]), Task(prompt="count", status="running", agent_ids=[])
    tool = CustomTool(name="word_count", description="counts words", code="def run(text): return len(text.split())")
    db.add_all([agent, task, tool])
    db.flush()
    request = ApprovalRequest(task_id=task.id, agent_id=agent.id, request_type="tool_creation", resource_name="custom__word_count", permission="create",
                              requested_by="Maker", description="", scope_json={"custom_tool_id": str(tool.id), "example": {"text": "two words"}})
    db.add(request)
    db.commit()
    assert not ran                                            # nothing runs before a person approved it
    ApprovalManager().decide(db, request.id, True)
    assert ran == [{"text": "two words"}]
    assert tool.status == ("active" if works else "disabled") and ("custom__word_count" in agent.allowed_tools) is works


@pytest.mark.parametrize("errors, loop", [([], False), (["timeout reading page"], False), (["timeout reading page", "no such table jobs"], False),
                                          (["timeout reading page 1", "timeout reading page 1"], True)])
def test_a_job_that_resumes_after_a_restart_is_not_a_retry_loop(db, errors, loop):
    from agentoodle.overseer.detectors import run_all

    task = Task(prompt="research competitors", status="running", attempts=2, agent_ids=[])
    db.add(task)
    db.flush()
    db.add_all([ExecutionEvent(event_type="task.retrying", message=e, task_id=task.id, details={}) for e in errors])
    db.commit()
    assert ("retry_loop" in [f.detector for f in run_all(db, [])]) is loop


@pytest.fixture()
def shop(db, tmp_path, monkeypatch):
    import sqlite3

    from agentoodle.apps import connectors
    from agentoodle.models import DataSource

    file = tmp_path / "shop.db"
    with sqlite3.connect(file) as con:
        con.executescript("CREATE TABLE orders(id INTEGER, city TEXT, total REAL); INSERT INTO orders VALUES (1,'Pune',10),(2,'Delhi',5),(3,'Pune',7);")
    con.close()
    monkeypatch.setattr(connectors, "get_settings", lambda: NS(workspace_dir=tmp_path, app_max_rows=100, app_query_timeout_seconds=5))
    source = DataSource(name="Shop", kind="sqlite_file", status="active", config_json={"sqlite_path": str(file)})
    source.schema_json = connectors.data_connector_manager.discover_sql_schema(source)
    db.add_all([source, DataSource(name="Old", kind="sqlite_file", status="stopped"), DataSource(name="Notes", kind="json_file", status="active")])
    db.commit()
    return source


def test_a_failed_database_connection_never_repeats_the_password(db, monkeypatch):
    from agentoodle.apps import connectors

    monkeypatch.setattr(connectors, "_encrypt", lambda v: v)
    monkeypatch.setattr(connectors, "_decrypt", lambda v: v)

    def fails(self, source):
        raise RuntimeError(f"bad address {source.encrypted_connection}")
    monkeypatch.setattr(connectors.DataConnectorManager, "discover_sql_schema", fails)
    with pytest.raises(connectors.DataSourceError) as error:
        connectors.data_connector_manager.connect(db, name="Shop", kind="postgresql", connection_url="postgresql://me:s3cretpw@db.test:5432/shop")
    assert "s3cretpw" not in str(error.value) and "Could not connect" in str(error.value)


def test_what_is_installed_is_shown_at_once_and_looked_at_anew_behind_it(monkeypatch):
    import time

    from agentoodle.api.routes import capabilities as page

    looks = []

    def detect(*a, **k):
        looks.append(1)
        time.sleep(0.2)
        return {"x": {"status": "installed", "look": len(looks)}}
    monkeypatch.setattr(page.installer, "detect", detect)
    monkeypatch.setattr(page, "host_call", None, raising=False)
    monkeypatch.setattr(page.get_settings(), "desktop_host_url", "", raising=False)
    monkeypatch.setattr(page, "_cache", {"at": 0.0, "status": {}})
    assert page.statuses()["x"]["look"] == 1                              # nothing is known yet: it is waited for
    page._cache["at"] = time.time() - 100
    began = time.monotonic()
    assert page.statuses()["x"]["look"] == 1 and time.monotonic() - began < 0.1
    for _ in range(40):
        if len(looks) == 2 and not page._looking.locked():
            break
        time.sleep(0.05)
    assert page.statuses()["x"]["look"] == 2 and len(looks) == 2
    page._cache["at"] = 0.0                                              # something was installed
    assert page.statuses()["x"]["look"] == 3
