"""Every widget has an id of its own, and a code example that nothing showed is not passed on as a finding."""
from __future__ import annotations

import asyncio
import json

from agentoodle.apps.generator import app_generator, own_ids
from agentoodle.db import SessionLocal
from agentoodle.models import DataSource, GeneratedApp
from agentoodle.orchestration import critic
from agentoodle.orchestration.proof import unshown_code


def _w(i, title, sql="SELECT 1 AS value"):
    return {"id": i, "type": "metric", "title": title, "sql": sql}


def test_ids_are_made_different_and_good_ones_stay():
    assert [w["id"] for w in own_ids([_w("a", "1"), _w("a", "2"), _w("a-2", "3"), _w("", "4"), _w("a", "5")])] == ["a", "a-3", "a-2", "widget", "a-4"]
    fine = [_w("x", "1"), _w("y", "2")]
    assert own_ids(fine) == fine and len({w["id"] for w in own_ids([_w("i" * 90, str(n)) for n in range(12)])}) == 12


def test_removing_one_of_eight_alike_removes_one(monkeypatch):
    monkeypatch.setattr(app_generator, "_sort_out", lambda widgets, *_: (list(widgets or []), []))
    monkeypatch.setattr(app_generator, "validate_spec", lambda spec, _s: spec)
    app = GeneratedApp(name="B", prompt="p", app_spec={"title": "B", "widgets": [_w("widget-1", f"T{n}") for n in range(8)]})

    async def ask(_system, user):
        ids = {w["title"]: w["id"] for w in user["board"]["widgets"]}
        return {"remove": [ids["T3"]], "add": [_w("widget-1", "T5"), _w("widget-1", "New")]}          # T5 is there already

    monkeypatch.setattr(app_generator, "_ask", ask)
    got = asyncio.run(app_generator.update("remove T3, add New", app, []))["widgets"]
    assert [w["title"] for w in got] == ["T0", "T1", "T2", "T4", "T5", "T6", "T7", "New"] and len({w["id"] for w in got}) == 8


def test_boards_from_before_are_put_right_once():
    from agentoodle.apps.service import repair_board_ids

    with SessionLocal() as db:
        db.add(DataSource(name="s", kind="platform", status="active"))
        db.add(GeneratedApp(name="B", prompt="p", app_spec={"title": "B", "storage": {"x": 1}, "widgets": [_w("widget-1", "a"), _w("widget-1", "b")]}))
        db.commit()
        assert repair_board_ids(db) == 1 and repair_board_ids(db) == 0
        spec = db.query(GeneratedApp).one().app_spec
    assert [w["id"] for w in spec["widgets"]] == ["widget-1", "widget-1-2"] and spec["storage"] == {"x": 1}


PAGE = {"name": "web_fetch", "arguments": {"url": "https://docs.example.org/3.12"},
        "result": {"ok": True, "url": "https://docs.example.org/3.12", "text": "New syntax:\ndef max[T](args: Iterable[T]) -> T:\n    ...\ntype Point = tuple[float, float]\n"}}
GOOD = "New:\n```python\ndef max[T](args: Iterable[T]) -> T:\n    ...\n```"
OLD = "New:\n```python\n# the new way\nT = TypeVar('T')\ndef first(items: list[T]) -> T:\n    return items[0]\n```"


def test_an_example_from_the_page_or_one_that_ran_is_fine():
    assert unshown_code(GOOD, "", [PAGE]) == [] and unshown_code(GOOD.replace("[T](args", "[ T ]( args"), "", [PAGE]) == []
    assert unshown_code(OLD, "", [PAGE]) == ["T = TypeVar('T')"]
    code = "T = TypeVar('T')\ndef first(items: list[T]) -> T:\n    return items[0]"
    assert unshown_code(OLD, "", [PAGE, {"name": "run_python", "arguments": {"code": code}, "result": {"ok": True}}]) == []
    assert unshown_code(OLD, "", [PAGE, {"name": "run_python", "arguments": {"code": code}, "result": {"ok": False}}])               # it failed
    assert unshown_code(OLD, "", [PAGE, {"name": "document_write", "arguments": {"text": code}, "result": {"ok": True}}])              # saving proves nothing
    assert unshown_code(OLD, code, [PAGE]) == [] and unshown_code(OLD, "", []) == [] and unshown_code("```\n}\n```", "", [PAGE]) == []


def test_it_is_asked_for_once_and_then_said(monkeypatch):
    class Model:
        async def chat(self, *_a, **_k):
            return {"content": json.dumps({"parts": [], "verdict": "pass", "problems": [], "fix": "", "steps": [], "pairs": []})}

    async def nothing(_used):
        return []

    monkeypatch.setattr("agentoodle.orchestration.proof.rest_of_pages", nothing)
    first = asyncio.run(critic.review(Model(), "What is new?", OLD, [PAGE]))
    assert first["verdict"] == "revise" and "TypeVar" in first["problems"][0] and "Look these up" not in first["fix"]
    second = asyncio.run(critic.review(Model(), "What is new?", OLD, [PAGE], again=True))
    assert second["verdict"] == "pass" and "were not run" in critic.from_memory_note(second)
    assert asyncio.run(critic.review(Model(), "What is new?", GOOD, [PAGE]))["verdict"] == "pass"
