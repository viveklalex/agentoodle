"""Validation tests for EvoMind Zero-LLM Compiled Fast-Path Engine."""
from __future__ import annotations

import asyncio
import time

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from agentoodle.evomind import fast_path
from agentoodle.evomind.storage import ensure_schema


def _db():
    eng = create_engine("sqlite:///:memory:", future=True)
    ensure_schema(eng, enable_pgvector=False)
    return sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)()


def test_fast_path_register_match_execute_and_speed():
    db = _db()
    reg = fast_path.register_fast_path(
        db,
        name="open_site",
        intent_template="open {site} in edge",
        steps=[{"tool": "mcp__computer_files__open_app", "args": {"name": "Microsoft Edge", "address": "https://www.{site}.com"}}],
        os_family="windows",
        postcondition="window_visible",
        validate_immediately=True,
    )
    assert reg["ok"] and reg["status"] == "validated"

    # OS isolation: windows fast path must NOT match linux
    assert fast_path.match_fast_path(db, goal="open instagram in edge", os_family="linux") is None

    # Compound multi-clause requests must NOT be hijacked by a single-step template
    assert fast_path.match_fast_path(db, goal="open instagram and find pankaj in edge", os_family="windows") is None
    assert fast_path.match_fast_path(db, goal="open instagram; check messages in edge", os_family="windows") is None

    # Hot match latency check (< 50ms)
    t0 = time.perf_counter()
    hit = fast_path.match_fast_path(db, goal="open instagram in edge", os_family="windows")
    dt_ms = (time.perf_counter() - t0) * 1000
    assert hit is not None and hit["params"]["site"] == "instagram" and dt_ms < 50.0

    called = []

    async def fake_runner(tool, args):
        called.append((tool, args))
        return {"ok": True, "opened": args["address"]}

    res = asyncio.run(fast_path.execute_fast_path(hit, fake_runner))
    assert res["ok"] and res["fallback_to_llm"] is False
    assert called == [("mcp__computer_files__open_app", {"name": "Microsoft Edge", "address": "https://www.instagram.com"})]

    # Step failure cleanly falls back to LLM
    async def fail_runner(tool, args):
        return {"ok": False, "error": "app_not_found"}

    fres = asyncio.run(fast_path.execute_fast_path(hit, fail_runner))
    assert fres["ok"] is False and fres["fallback_to_llm"] is True


def test_fast_path_blocks_irreversible_and_fragile_pixel_traces():
    db = _db()
    bad = fast_path.register_fast_path(
        db,
        name="send_mail",
        intent_template="send mail to {who}",
        steps=[{"tool": "email__send_message", "args": {"to": "{who}"}}],
        os_family="any",
    )
    assert bad["ok"] is False and "irreversible" in bad["error"]

    # Fragile pixel coordinates must NOT auto-compile into a fast-path
    assert fast_path.compile_from_verified_trace(
        db,
        goal="click button",
        tools_used=[{"name": "mcp__cua__click", "ok": True, "args": {"x": 500, "y": 300}}],
        os_family="windows",
    ) is None

    # Clean safe sequence DOES auto-compile to shadow fast-path
    ok_comp = fast_path.compile_from_verified_trace(
        db,
        goal="list open desktop windows",
        tools_used=[{"name": "mcp__cua__list_windows", "ok": True, "args": {}}],
        os_family="windows",
    )
    assert ok_comp is not None and ok_comp["ok"] is True
    listed = fast_path.list_fast_paths(db)
    assert len(listed) == 1 and listed[0]["status"] == "shadow"
