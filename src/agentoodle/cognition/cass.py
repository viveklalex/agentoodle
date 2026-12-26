"""CASS (coding_agent_session_search) as a core search engine over every coding agent's local history.

CASS indexes 30+ agents' session stores and answers fast lexical/semantic/hybrid queries. Agentoodle drives it ONLY
through non-interactive robot commands — a bare `cass` opens its interactive TUI, so every call here names an
allow-listed subcommand and passes --robot/--json, with stdin closed, a hard timeout and no shell. Hits are linked
into the world graph (conversation, agent, project) so they become memory, not just search results.

Binary: CASS_BIN or `cass` on PATH. Install (owner's choice): see https://github.com/Dicklesworthstone/coding_agent_session_search
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


class _LazyMemory:
    """The memory module, imported on first use: the file readers also run in the desktop helper, which has no
    database layer installed."""

    def __getattr__(self, name: str):
        from agentoodle.cognition import memory

        return getattr(memory, name)


mem = _LazyMemory()

from agentoodle.cognition.scrub import scrub as _scrub  # noqa: E402

ALLOWED = {"search", "health", "status", "stats", "view", "index", "capabilities", "timeline"}
ROBOT_FLAG = {"search": ["--robot-format", "json"], "health": ["--json"], "status": ["--json"],
              "stats": ["--json"], "view": ["--json"], "index": ["--background", "--json", "--no-progress-events"],
              "capabilities": ["--json"], "timeline": ["--json"]}


class CassUnavailable(RuntimeError):
    pass


def binary() -> str | None:
    b = os.environ.get("CASS_BIN") or shutil.which("cass")
    if not b:
        from agentoodle.cognition.cass_install import installed_binary

        found = installed_binary()
        b = str(found) if found else None
    return b if b and (Path(b).is_file() or shutil.which(b)) else None


def available() -> bool:
    return binary() is not None


def _run(sub: str, args: list[str], timeout: float = 30.0) -> Any:
    if sub not in ALLOWED:
        raise ValueError(f"cass subcommand '{sub}' is not allowed")          # never the bare TUI
    exe = binary()
    if exe is None:
        raise CassUnavailable("CASS is not installed (set CASS_BIN or put `cass` on PATH)")
    cmd = [exe, sub, *args, *ROBOT_FLAG[sub]]
    env = {**os.environ, "TERM": "dumb", "NO_COLOR": "1", "CI": "1"}
    try:
        p = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, env=env,
                           encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"cass {sub} timed out after {timeout:.0f}s") from exc
    out = (p.stdout or "").strip()
    try:
        data = json.loads(out) if out else {}
    except json.JSONDecodeError:
        lines = [json.loads(ln) for ln in out.splitlines() if ln.strip().startswith("{")]
        data = {"hits": lines} if lines else {"raw": out}
    if p.returncode != 0:
        err = data.get("error") if isinstance(data, dict) else None
        kind = (err or {}).get("kind") if isinstance(err, dict) else None
        raise RuntimeError(f"cass {sub} failed (exit {p.returncode}{', ' + kind if kind else ''}): {(p.stderr or out)[:300]}")
    return data


def health() -> dict[str, Any]:
    if not available():
        return {"available": False, "reason": "CASS is not installed (set CASS_BIN or put `cass` on PATH)"}
    try:
        return {"available": True, **(_run("health", [], timeout=20) or {})}
    except Exception as exc:  # noqa: BLE001
        return {"available": True, "healthy": False, "error": str(exc)[:300]}


def _hits(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return [h for h in data if isinstance(h, dict)]
    if isinstance(data, dict):
        for k in ("hits", "results", "matches", "data"):
            if isinstance(data.get(k), list):
                return [h for h in data[k] if isinstance(h, dict)]
    return []


def _when(v: Any) -> Any:
    from datetime import datetime, timezone

    try:
        n = float(v)
    except (TypeError, ValueError):
        return v
    return datetime.fromtimestamp(n / 1000 if n > 1e11 else n, tz=timezone.utc).isoformat()


def normalise(h: dict[str, Any]) -> dict[str, Any]:
    text = str(h.get("snippet") or h.get("content") or h.get("text") or h.get("preview") or "").replace("**", "")
    return {"agent": h.get("agent") or h.get("provider") or h.get("source"),
            "conversation": h.get("conversation_id") or h.get("session_id") or h.get("source_path"),
            "workspace": h.get("workspace") or h.get("cwd") or h.get("project"),
            "title": h.get("title") or "", "when": _when(h.get("created_at") or h.get("timestamp") or h.get("date")),
            "path": h.get("source_path"), "line": h.get("line_number") or h.get("line"),
            "text": _scrub(str(text)), "score": h.get("score"), "source": "cass"}


def search(query: str, limit: int = 10, agent: str | None = None, workspace: str | None = None, days: int | None = None,
           mode: str = "hybrid", timeout_ms: int = 15000, agents: list[str] | None = None) -> list[dict[str, Any]]:
    args = [query, "--limit", str(max(1, min(100, limit * 2))), "--mode", mode,
            "--timeout", str(timeout_ms), "--no-maintenance", "--max-content-length", "1200"]
    for a in ([agent] if agent else agents or []):
        args += ["--agent", a]
    if workspace:
        args += ["--workspace", workspace]
    if days:
        args += ["--days", str(days)]
    try:
        data = _run("search", args, timeout=timeout_ms / 1000 + 10)
    except RuntimeError as exc:
        if "--mode" in args and ("mode" in str(exc).lower() or "semantic" in str(exc).lower()):
            i = args.index("--mode")                    # no semantic index yet: lexical still answers
            args[i + 1] = "lexical"
            data = _run("search", args, timeout=timeout_ms / 1000 + 10)
        else:
            raise
    import re

    skip = os.environ.get("COGNITION_HISTORY_EXCLUDE", r"claude-mem[\\/-]observer|observer-sessions")
    hits = [normalise(h) for h in _hits(data)]
    if skip:   # automated sessions (memory observers etc.) are not the person's work
        hits = [h for h in hits if not re.search(skip, f"{h.get('path') or ''} {h.get('workspace') or ''}", re.I)]
    return hits[:limit]


def view(path: str, line: int, context: int = 8) -> dict[str, Any]:
    data = _run("view", [path, "-n", str(int(line)), "-C", str(max(0, min(50, context)))], timeout=20)
    if isinstance(data, dict):
        for k in ("content", "text", "lines"):
            if isinstance(data.get(k), str):
                data[k] = _scrub(data[k])
    return data


def index(timeout: float = 600.0) -> dict[str, Any]:
    return _run("index", [], timeout=timeout)


def remember(db: Session, query: str, hits: list[dict[str, Any]]) -> int:
    """Link search results into the graph: who discussed it, in which project, and what was found."""
    n = 0
    for h in hits:
        agent_name = str(h.get("agent") or "unknown")
        agent = mem.entity(db, "ai_agent", agent_name.lower().replace(" ", "_"), agent_name, touch=False)
        ents = [agent]
        conv_key = h.get("conversation")
        if conv_key:
            conv = mem.entity(db, "conversation", f"{agent.key}:{conv_key}", (h.get("title") or str(conv_key))[:200],
                              {"agent": agent.key, "path": h.get("path")}, touch=True)
            mem.assert_fact(db, conv, mem.RELATED_TO, agent, source="cass", functional=False)
            ents.append(conv)
            if h.get("workspace"):
                proj = mem.entity(db, "project", os.path.normpath(str(h["workspace"])), Path(str(h["workspace"])).name)
                mem.assert_fact(db, proj, mem.DISCUSSED_IN, conv, source="cass", functional=False)
                ents.append(proj)
        mem.record(db, "cass", "history.hit", f"[{agent_name}] {h.get('title') or ''}: {h.get('text') or ''}"[:3000],
                   {"query": query[:300], "path": h.get("path"), "line": h.get("line"), "agent": agent_name,
                    "conversation": conv_key, "workspace": h.get("workspace")},
                   entities=ents, severity=1, chash=mem.content_hash("cass", h.get("path"), h.get("line"), h.get("text", "")[:200]))
        n += 1
    return n


def _aside(work, db: Session):
    """`work(session)` begun in a thread with a session of its own; the answer is fetched by calling what comes back. One shared connection
    (SQLite in tests) cannot be used by two at once: there the work is done when it is asked for."""
    from concurrent.futures import ThreadPoolExecutor

    from sqlalchemy.orm import Session as _Session

    bind = db.get_bind()
    if bind.dialect.name != "postgresql":
        return lambda: work(db)

    def run():
        with _Session(bind) as own:
            return work(own)

    pool = ThreadPoolExecutor(1, thread_name_prefix="own-history")
    waiting = pool.submit(run)
    pool.shutdown(wait=False)
    return waiting.result


def history_search(db: Session, query: str, limit: int = 10, agent: str | None = None, workspace: str | None = None,
                   days: int | None = None) -> dict[str, Any]:
    """One search over all coding-agent history: CASS when installed (30+ agents, its index), always merged with what
    Agentoodle itself ingested; CASS hits are remembered in the graph."""
    from agentoodle.cognition import histories

    from agentoodle.cognition import sources

    out: dict[str, Any] = {"query": query, "cass": None, "results": []}
    cfg = sources.config(db)
    on = sources.enabled_slugs(db)
    if agent and agent not in on:
        on = []
    rem = None
    if not available():
        from agentoodle.cognition.histories import remote

        rem = remote()
    # Asked at the same time as the own memory: neither waits for the other.
    own = _aside(lambda own_db: histories.search(own_db, query, limit=limit, agent=agent), db)
    if not cfg["cass"] or not on:
        out["cass"] = {"ok": False, "error": "off: switch CASS and at least one agent on in MCP & tools"}
    elif available() or rem is not None:
        try:
            hits = (search(query, limit=limit, agent=agent, workspace=workspace, days=days, agents=on) if rem is None else
                    rem._post("cass_search", {"query": query, "limit": limit, "agent": agent, "workspace": workspace,
                                              "days": days, "agents": on}).get("hits", []))
            remember(db, query, hits)
            out["cass"] = {"ok": True, "hits": len(hits)}
            out["results"] += hits
        except Exception as exc:  # noqa: BLE001
            busy = "index-busy" in str(exc) or "rebuilding" in str(exc)
            out["cass"] = {"ok": False, "busy": busy,
                           "error": "CASS is still building its index; these results come from Agentoodle's own memory"
                           if busy else str(exc)[:300]}
    if out["cass"] is None:
        out["cass"] = {"ok": False, "error": "not installed"}
    local = own()
    seen = {(r.get("agent"), str(r.get("text"))[:80]) for r in out["results"]}
    out["results"] += [r for r in local if (r.get("agent"), str(r.get("text"))[:80]) not in seen]
    out["results"] = out["results"][: limit * 2]
    return out
