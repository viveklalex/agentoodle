"""An AI Board says where each number comes from: source, tables, columns, query; and never a password."""
import json

from agentoodle.apps.sources import describe, used_columns
from agentoodle.db import SessionLocal
from agentoodle.models import DataSource, ExecutionEvent, GeneratedApp, Task

SCHEMA = {"tables": [{"name": "orders", "columns": [{"name": "id", "type": "INTEGER"}, {"name": "amount", "type": "NUMERIC", "description": "in rupees"}, {"name": "status", "type": "TEXT"}, {"name": "city", "type": "TEXT"}]},
                     {"name": "customers", "columns": [{"name": "id", "type": "INTEGER"}]}]}


def test_only_columns_the_query_names_are_shown():
    got = used_columns("SELECT status, sum(amount) FROM shop.orders WHERE note <> 'city hall' -- id\nGROUP BY status", SCHEMA)
    assert [t["table"] for t in got] == ["orders"] and [c["name"] for c in got[0]["columns"]] == ["amount", "status"]
    assert used_columns("SELECT count(*) FROM orders", SCHEMA)[0] == {"table": "orders", "all_columns": False, "columns": []}
    assert used_columns("SELECT * FROM orders", SCHEMA)[0]["all_columns"] is True


def test_a_board_names_its_sources_columns_sql_and_web_pages():
    with SessionLocal() as db:
        s = DataSource(name="Shop", kind="postgresql", encrypted_connection="SECRET-STRING", config_json={"read_only": True, "headers": {"Authorization": "SECRET-STRING"}}, schema_json=SCHEMA)
        t = Task(prompt="make a board", agent_ids=[], status="completed")
        db.add_all([s, t])
        db.flush()
        db.add_all([ExecutionEvent(event_type="tool.completed", message="x", task_id=t.id, details={"tool": "web_search", "arguments": {"query": "gold price"}}),
                    ExecutionEvent(event_type="tool.completed", message="x", task_id=t.id, details={"tool": "web_fetch", "arguments": {"url": "https://example.com/gold"}})])
        app = GeneratedApp(name="Sales", prompt="sales by status", source_ids=[str(s.id)], created_by_task_id=t.id, app_spec={"widgets": [
            {"id": "a", "type": "bar", "title": "By status", "source_id": str(s.id), "sql": "SELECT status, sum(amount) AS total FROM orders GROUP BY status"},
            {"id": "b", "type": "metric", "title": "Orders", "source_id": str(s.id), "sql": "SELECT count(*) FROM orders"}]})
        db.add(app)
        db.commit()
        d = describe(db, app)
    assert d["sources"][0]["kind_label"] == "PostgreSQL database" and d["sources"][0]["widgets"] == 2
    assert [c["name"] for c in d["sources"][0]["tables"][0]["columns"]] == ["amount", "status"]
    assert d["widgets"][0]["sql"].startswith("SELECT status") and {w["text"] for w in d["web"]} == {"gold price", "https://example.com/gold"}
    assert "SECRET-STRING" not in json.dumps(d)


def test_a_board_reads_the_connected_database_it_is_about_and_never_another_boards_store(monkeypatch):
    import asyncio
    import json

    from agentoodle.apps import service
    from agentoodle.db import SessionLocal
    from agentoodle.llm.ollama import OllamaClient
    from agentoodle.models import DataSource

    seen = {}

    async def chat(self, messages, **k):
        seen["names"] = k["response_format"]["properties"]["place"]["enum"]
        return {"content": json.dumps(seen["answer"])}
    monkeypatch.setattr(OllamaClient, "chat", chat)
    with SessionLocal() as db:
        db.add_all([DataSource(name="Shop", kind="postgresql", status="active", schema_json={"tables": [{"name": "orders", "columns": [{"name": "id"}]}]}, config_json={}),
                    DataSource(name="Old board data", kind="mysql", status="active", schema_json={}, config_json={"managed_app_data": True})])
        db.commit()
        seen["answer"] = {"one_row_is": "an order", "place": "connected_1"}
        assert asyncio.run(service._existing_source("a board of my shop orders", db)).name == "Shop" and [n for n in seen["names"] if n.startswith("connected")] == ["connected_1"]
        seen["answer"] = {"one_row_is": "an expense", "place": "entered_from_now_on"}
        assert asyncio.run(service._existing_source("an expense tracker", db)) is None
        seen["answer"] = {"one_row_is": "a job", "place": "own_activity"}
        assert asyncio.run(service._existing_source("a board of my jobs", db)).kind == "platform"
