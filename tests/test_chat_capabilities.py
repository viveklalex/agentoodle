"""The chat picks charts, networks, diagrams, pictures, boards and agents by facts, and checks what it shows."""
import asyncio
import importlib
import json
from types import SimpleNamespace as NS

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from agentoodle import chatcaps
from agentoodle.apps.generator import AppGenerationError, app_generator
from agentoodle.apps.service import platform_source
from agentoodle.chatcaps import boards, images, tables, visuals
from agentoodle.chatcaps.understand import Request
from agentoodle.db import Base
from agentoodle.models import Agent, ChatMessage, ChatSession, ExecutionEvent, GeneratedApp, Task

understand = importlib.import_module("agentoodle.chatcaps.understand")      # the package exports the function of the same name


@pytest.fixture()
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine, expire_on_commit=False)() as s:
        yield s


def says(monkeypatch, *replies):
    left = list(replies)

    class Model:
        async def chat(self, messages, **kwargs):
            item = left.pop(0) if len(left) > 1 else left[0]
            return {"content": item if isinstance(item, str) else json.dumps(item)}

    for module in (understand, visuals, images):
        monkeypatch.setattr(module, "OllamaClient", Model)


def facts(**more):
    return {"wants": "", "gets": "answer", "chart_kind": "unspecified", "operation": "none", "board": "none", "agent": "none", "database": "none", "data_from": "no_data",
            "about_numbers": False, "changes_records": False, "when": "now", "also": "", **more}


@pytest.mark.parametrize("r, want", [
    (dict(show_as="chart", data_from="attached_file"), "visual"), (dict(show_as="chart", data_from="the_web"), None),
    (dict(show_as="chart", data_from="this_platform", later=True), None), (dict(show_as="chart", data_from="this_platform", also="email it"), None),
    (dict(show_as="diagram"), "visual"), (dict(show_as="picture"), "picture"), (dict(about_numbers=True, data_from="this_platform"), "visual"),
    (dict(), None), (dict(thing="board", operation="create"), None), (dict(thing="board", operation="delete", board_id="x"), "board"),
    (dict(thing="agent", operation="create"), "agent"), (dict(agent="Reviewer"), "give_work"), (dict(confirms=False), "confirmed")])
def test_code_picks_the_capability_from_the_facts(r, want):
    assert chatcaps.pick(Request(text="x", **r)) == want


def test_a_file_sent_with_the_message_is_its_source_and_a_named_board_is_the_one_deleted(db, monkeypatch):
    db.add(GeneratedApp(name="Sales", description="", prompt="", app_spec={}, status="active"))
    db.commit()
    says(monkeypatch, facts(gets="chart", data_from="my_other_files"))
    r = asyncio.run(understand.understand(db, "chart it", [], attachments=[NS(filename="a.csv", category="structured", rel_path="a.csv")]))
    assert r.data_from == "attached_file"
    says(monkeypatch, facts(gets="work_done", operation="delete", board="Sales"))
    r = asyncio.run(understand.understand(db, "Delete the sales board", []))
    assert (r.thing, r.operation) == ("board", "delete") and r.board_id


@pytest.mark.parametrize("operation, text, where, want", [
    ("create", "Add a line chart to Sales", "on_this_board", ("board", "change", True)), ("create", "Create a board from the shop database", None, ("board", "create", False)),
    ("change", "I want a tracker for my travels", "new_board", ("board", "create", False)), ("change", "Rename Sales to Income", None, ("board", "change", True))])
def test_an_existing_board_is_changed_only_when_the_message_is_about_it(db, monkeypatch, operation, text, where, want):
    db.add(GeneratedApp(name="Sales", description="", prompt="", app_spec={}, status="active"))
    db.commit()
    says(monkeypatch, facts(gets="board", operation=operation, board="Sales"))

    async def which(system, asked, answers, model):
        assert where, "asked although the board is named"
        return where
    monkeypatch.setattr(understand, "_which", which)
    r = asyncio.run(understand.understand(db, text, []))
    assert (r.thing, r.operation, bool(r.board_id)) == want


def test_an_unanswered_model_leaves_the_chat_as_it_was(db, monkeypatch):
    says(monkeypatch, "no json")
    assert chatcaps.pick(asyncio.run(understand.understand(db, "show a chart", []))) is None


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


def result(columns, rows):
    return {"columns": columns, "rows": rows, "row_count": len(rows)}


def test_a_result_that_cannot_be_drawn_as_asked_says_why():
    net = result(["source", "target", "weight"], [["a", "b", 2]])
    assert visuals.chart_spec(net, "network")[0]["to"] == "target"
    assert "two text columns" in visuals.chart_spec(result(["a", "n"], [["x", 1]]), "network")[1]
    assert visuals.chart_spec(result(["who", "x", "y"], [["a", 1, 2], ["b", 2, 3]]), "scatter")[0]["label"] == "who"
    assert visuals.chart_spec(result(["c", "n"], [["a", 5], ["b", -1]]), "pie")[0]["type"] == "bar"          # not shares of a whole
    assert visuals.chart_spec(result(["c", "n"], [["a", 5], ["b", 1]]), "pie")[0]["type"] == "pie"
    assert "no rows" in visuals.chart_spec(result(["c", "n"], []), "bar")[1]


def test_numbers_given_in_the_message_are_copied_not_invented(monkeypatch):
    r = Request(text="Chart this: Mon 12, Tue 18", show_as="chart", data_from="the_message")
    says(monkeypatch, {"title": "Week", "columns": ["item", "value"], "rows": [["Mon", 12], ["Tue", 18]]})
    got = asyncio.run(visuals.show(None, r))
    assert got["analysis"]["result"]["chart"]["type"] == "bar" and got["analysis"]["result"]["rows"][1] == ["Tue", 18]
    says(monkeypatch, {"title": "Week", "columns": ["item", "value"], "rows": [["Mon", 12], ["Tue", 99]]})
    assert asyncio.run(visuals.show(None, r)) is None


def test_every_box_of_a_diagram_is_connected(monkeypatch):
    n = lambda i: {"id": i, "label": i.upper(), "group": "service"}  # noqa: E731
    loose = {"title": "T", "nodes": [n("a"), n("b"), n("c")], "edges": [{"from": "a", "to": "b", "label": ""}, {"from": "a", "to": "zzz", "label": ""}]}
    good = {**loose, "edges": [{"from": "a", "to": "b", "label": "calls"}, {"from": "b", "to": "c", "label": ""}]}
    says(monkeypatch, loose, good)
    got = asyncio.run(visuals.show(None, Request(text="draw", show_as="diagram")))
    assert got["analysis"]["result"]["rows"] == [["A", "B", "calls"], ["B", "C", ""]]


def test_a_drawing_holds_shapes_only():
    svg = images.clean_svg('Here: <svg width="10" height="10"><script>x()</script><rect onclick="x()" fill="url(#g)"/><circle fill="url(http://x)"/>'
                           '<path d="M0,0"/><image href="http://x"/><use href="http://x#a"/></svg>')
    assert svg and not any(w in svg for w in ("script", "onclick", "http://x", "image")) and "url(#g)" in svg and 'viewBox="0 0 10 10"' in svg
    assert images.clean_svg("<svg><rect/></svg>") is None and images.clean_svg("no drawing") is None
    assert images.clean_svg('<!DOCTYPE x [<!ENTITY a "b">]><svg><rect/><rect/><rect/></svg>') is None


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


def reply(refuses=False, new_request=False, agrees=False):
    return {"reply_means": "", "refuses": refuses, "new_request": new_request, "agrees": agrees}


@pytest.mark.parametrize("replies, want", [
    ([reply(agrees=True), reply(agrees=True)], True), ([reply(agrees=True), reply()], None), ([reply(agrees=True), reply(refuses=True)], None),
    ([reply(agrees=True, refuses=True)], None), ([reply(agrees=True, new_request=True)], None), ([reply(refuses=True)], False), ([reply()], None), (["no json"], None)])
def test_only_a_plain_yes_read_twice_confirms_what_cannot_be_undone(monkeypatch, replies, want):
    says(monkeypatch, *replies)
    assert asyncio.run(understand.answered("Delete the board?", "x", None)) is want


def test_deleting_a_board_asks_first_and_only_a_yes_deletes(db, board, monkeypatch):
    app, _ = board
    app_id = str(app.id)
    asked = asyncio.run(boards.edit(db, Request(text="delete it", thing="board", operation="delete", board_id=app_id)))
    assert asked["kind"] == "confirm" and db.get(GeneratedApp, app.id)
    session = ChatSession(title="t")
    db.add(session)
    db.flush()
    db.add(ChatMessage(session_id=session.id, role="assistant", content="", payload=asked))
    db.commit()
    says(monkeypatch, reply(refuses=True))
    r = asyncio.run(understand.reply(db, "no", [], session.id, None))
    assert "stays" in asyncio.run(chatcaps.run(db, r))["message"] and db.get(GeneratedApp, app.id)
    says(monkeypatch, reply(agrees=True))
    r = asyncio.run(understand.reply(db, "yes", [], session.id, None))
    assert "Deleted" in asyncio.run(chatcaps.run(db, r))["message"]
    assert not [a for a in db.query(GeneratedApp) if str(a.id) == app_id]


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


def test_a_result_about_something_else_is_not_shown(db, monkeypatch):
    got = {"sql": "SELECT COUNT(*) AS job_count FROM jobs", "result": result(["job_count"], [[169]])}
    ask = lambda: asyncio.run(visuals.measures_what_was_asked("monthly revenue", got, "jobs"))  # noqa: E731
    verdict = lambda same: {"asked_about": "revenue", "shown": "jobs", "same": same}  # noqa: E731
    says(monkeypatch, verdict(False), verdict(False))
    assert ask() is False
    says(monkeypatch, verdict(False), verdict(True))
    assert ask() is True
    says(monkeypatch, "no json")
    assert ask() is True


def test_a_network_is_described_by_counting_it():
    r = result(["source", "target", "weight"], [["Asha", "Ben", 3], ["Asha", "Cara", 1], [None, "Dev", 1]])
    assert visuals.network_text(r, {"x": "source", "to": "target"}) == "3 points and 2 connections. Most connected: Asha (2)."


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


@pytest.mark.parametrize("statuses, said", [(["approved", "timed_out"], "not answered in time"), (["rejected", "timed_out"], "the owner refused"), (["rejected"], "the owner refused")])
def test_an_unanswered_permission_is_not_called_a_refusal(db, statuses, said, monkeypatch):
    from agentoodle.models import ApprovalRequest
    from agentoodle.orchestration import execution_manager as em

    agent, task = Agent(name="A", role="r"), Task(prompt="x", status="running", agent_ids=[])
    db.add_all([agent, task])
    db.flush()
    db.add_all([ApprovalRequest(task_id=task.id, agent_id=agent.id, request_type="hitl_tool", resource_name="t", permission="review", requested_by="A", description="", status=s) for s in statuses])
    db.commit()
    monkeypatch.setattr(em, "SessionLocal", sessionmaker(bind=db.get_bind(), expire_on_commit=False))
    manager = em.AgentExecutionManager.__new__(em.AgentExecutionManager)
    manager.task = task
    assert said in manager._why_not_allowed()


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


def test_the_chat_reads_a_connected_database_and_cannot_change_it(db, shop, monkeypatch):
    says(monkeypatch, facts(gets="chart", chart_kind="bar", data_from="database", database="Shop"))
    r = asyncio.run(understand.understand(db, "revenue per city", []))
    assert [s.name for s in tables.connected(db)] == ["Shop"] and "city" in tables.outline(shop)
    assert r.source is shop and chatcaps.pick(r) == "visual"
    t = tables.Connected(shop)
    assert t.query('SELECT "city", SUM("total") AS revenue FROM "orders" GROUP BY "city" ORDER BY 2 DESC')["rows"] == [["Pune", 17.0], ["Delhi", 5.0]]
    for bad in ("DELETE FROM orders", "SELECT * FROM sqlite_master", "SELECT 1; DROP TABLE orders"):
        with pytest.raises(ValueError):
            t.query(bad)
    says(monkeypatch, facts(gets="chart", data_from="database", database="none"))
    assert chatcaps.pick(asyncio.run(understand.understand(db, "revenue per city", []))) is None


def test_comparisons_come_from_the_rows_and_not_from_the_model():
    from agentoodle.knowledge.planner import engine

    result = {"columns": ["name", "units", "revenue"], "rows": [["Chitra", 5, 3359], ["Bilal", 45, 3272], ["Farid", 49, 4760], ["Dev", 59, 1600], ["Asha", 28, 990]]}
    facts = engine.facts(result)
    assert "units: highest 59 (Dev), lowest 5 (Chitra)" in facts and "revenue: highest 4,760 (Farid), lowest 990 (Asha)" in facts and "no clear relation" in facts
    assert visuals.scatter_text(result).startswith("5 points.")
    assert engine.facts({"columns": ["a", "b"], "rows": []}) == "- none" and "rise together" in engine.facts({"columns": ["a", "b"], "rows": [[i, i * 2] for i in range(6)]})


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


def test_a_tool_asked_for_in_the_chat_is_shown_tried_and_only_then_added(db, monkeypatch):
    from agentoodle.chatcaps import toolmaker
    from agentoodle.models import CustomTool
    from agentoodle.tools import custom, gateway

    monkeypatch.setattr(gateway, "SessionLocal", sessionmaker(bind=db.get_bind()))
    monkeypatch.setattr(gateway.tool_gateway, "refresh_custom_tools", lambda *a: None)
    db.add_all([Agent(name="Main Orchestrator", is_system=True), Agent(name="Code Reviewer", metadata_json={"made_in": "chat"})])
    db.commit()
    says(monkeypatch, facts(gets="tool", operation="create", agent="Code Reviewer", also="use it to convert 37"))
    r = asyncio.run(understand.understand(db, "Create a tool for my agents that converts Celsius to Fahrenheit, then convert 37", []))
    assert chatcaps.pick(r) == "tool" and r.agent == ""

    ran, works = [], [True]
    monkeypatch.setattr(custom, "execute", lambda code, args, timeout=60: ran.append(args) or ({"ok": True, "result": 98.6} if works[0] else {"ok": False, "stderr": "Traceback\nValueError: broken"}))

    def written(name):
        reply = {"name": name, "description": "Converts Celsius to Fahrenheit", "code": "def run(celsius: float):\n    return celsius * 9 / 5 + 32\n", "example": '{"celsius": 37}', "already": "none"}

        async def chat(self, *a, **k):
            return {"content": json.dumps(reply)}
        monkeypatch.setattr(toolmaker.OllamaClient, "chat", chat)
        shown = asyncio.run(toolmaker.create(db, r))
        assert shown["kind"] == "confirm" and "def run" in shown["message"] and not ran
        return shown["confirm"]

    def answer(ask, yes):
        done = asyncio.run(toolmaker.confirmed(db, Request(text="", asked=ask, confirms=yes)))
        return done["message"], db.query(CustomTool).filter_by(name=ask["name"].removeprefix("custom__")).one().status

    assert answer(written("c_to_f_no"), False)[1] == "rejected" and not ran
    message, status = answer(written("c_to_f"), True)
    assert status == "active" and ran == [{"celsius": 37}] and "98.6" in message
    assert "custom__c_to_f" in db.query(Agent).filter_by(name="Main Orchestrator").one().allowed_tools
    ran.clear()
    works[0] = False
    message, status = answer(written("c_to_f_bad"), True)
    assert status == "disabled" and "broken" in message


def test_a_wish_to_change_a_read_only_database_is_not_answered_with_a_count(db, shop, monkeypatch):
    says(monkeypatch, facts(gets="work_done", data_from="database", database="Shop", about_numbers=True, changes_records=True))
    r = asyncio.run(understand.understand(db, "Delete the orders from Delhi", []))
    assert chatcaps.pick(r) == "read_only" and "changed nothing" in asyncio.run(chatcaps.run(db, r))["message"]
    says(monkeypatch, facts(gets="answer", data_from="this_platform", about_numbers=True, changes_records=True))
    assert chatcaps.pick(asyncio.run(understand.understand(db, "Delete all failed jobs", []))) is None


@pytest.mark.parametrize("gets, made, want", [("answer", "tool", "tool"), ("agent", "tool", "tool"), ("work_done", "file_or_text", None),
                                              ("tool", "file_or_text", None), ("agent", "agent", "agent"), ("tool", "", "tool"), ("tool", "something_else", "tool")])
def test_what_is_made_is_asked_on_its_own(db, monkeypatch, gets, made, want):
    says(monkeypatch, facts(gets=gets, operation="create"), {"made": made})
    assert chatcaps.pick(asyncio.run(understand.understand(db, "Make me a thing", []))) == want
