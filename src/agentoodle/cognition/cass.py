"""CASS (coding_agent_session_search) as a core search engine over every coding agent's local history.

CASS indexes 30+ agents' session stores and answers fast lexical/semantic/hybrid queries. Agentoodle drives it ONLY
through non-interactive robot commands — a bare `cass` opens its interactive TUI, so every call here names an
allow-listed subcommand and passes --robot/--json, with stdin closed, a hard timeout and no shell. Hits are linked
into the world graph (conversation, agent, project) so they become memory, not just search results.

Binary: CASS_BIN or `cass` on PATH. Install (owner's choice): see https://github.com/Dicklesworthstone/coding_agent_session_search
"""
from __future__ import annotations

import html
import json
import logging
import os
import shutil
import subprocess
import time
from pathlib import Path
from threading import Lock, Thread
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

logger = logging.getLogger("agentoodle.cognition.cass")
ALLOWED = {"serve", "search", "health", "status", "stats", "view", "index", "capabilities", "timeline"}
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


class _Reader:
    """CASS kept open (`cass serve`). It finds the same in some thousandths of a second; to start the program anew for every question took two to four seconds (2026-12-26).
    It ends by itself with the program that started it, because its input closes."""

    def __init__(self, exe: str, data: str) -> None:
        self.exe, self.data, self.mark, self.lock = exe, data, _index_mark(data), Lock()
        self.proc = subprocess.Popen([exe, "serve", "--stdio", "--data-dir", data], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                     errors="replace", env={**os.environ, "TERM": "dumb", "NO_COLOR": "1", "CI": "1"})

    def ask(self, **wanted: Any) -> dict[str, Any]:
        with self.lock:
            self.proc.stdin.write(json.dumps({"id": 1, **wanted}) + "\n")
            self.proc.stdin.flush()
            line = self.proc.stdout.readline()                   # it ends itself when a question takes longer than thirty seconds: then nothing comes
        said = json.loads(line) if line else {}
        if not said.get("ok"):
            raise RuntimeError(f"cass serve: {str(said.get('error') or 'it ended')[:300]}")
        return said["result"]

    def close(self) -> None:
        with self.lock:
            self.proc.stdin.close()
            self.proc.terminate()


_reader: _Reader | None = None
_reader_lock = Lock()
_renewing = False
_not_before = 0.0            # after a failure the old way answers for a while


def _index_mark(data: str) -> int:
    """Changes when CASS has published a newer index."""
    return max((p.stat().st_mtime_ns for p in (Path(data) / "index").iterdir()), default=0)


def _renew(old: _Reader) -> None:
    """A newer index is opened beside the old one, which answers until the new one is ready."""
    global _reader, _renewing
    try:
        new = _Reader(old.exe, old.data)
        new.ask(op="search", query="index", limit=1)
        with _reader_lock:
            _reader = new
        old.close()
    except Exception as exc:  # noqa: BLE001 - the old one goes on
        logger.warning("CASS: the newer index could not be opened: %s", str(exc)[:200])
    finally:
        _renewing = False


def _kept(**wanted: Any) -> dict[str, Any]:
    global _reader, _renewing, _not_before
    if time.monotonic() < _not_before:
        raise RuntimeError("the kept reader rests")
    try:
        with _reader_lock:
            # To look for the program on the PATH takes five times as long as the search itself: only when there is no reader.
            if _reader is None or os.environ.get("CASS_BIN", _reader.exe) != _reader.exe or _reader.proc.poll() is not None:
                _reader = _Reader(binary() or "", str(_run("status", [], timeout=20)["data_dir"]))
            elif not _renewing and _reader.mark != _index_mark(_reader.data):
                _renewing = True
                Thread(target=_renew, args=(_reader,), daemon=True, name="cass-newer-index").start()
            reader = _reader
        return reader.ask(**wanted)
    except Exception:
        _not_before = time.monotonic() + 300
        raise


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
    text = html.unescape(str(h.get("snippet") or h.get("content") or h.get("text") or h.get("preview") or "").replace("**", ""))
    return {"agent": h.get("agent") or h.get("provider") or h.get("source"),
            "conversation": h.get("conversation_id") or h.get("session_id") or h.get("source_path"),
            "workspace": h.get("workspace") or h.get("cwd") or h.get("project"),
            "title": h.get("title") or "", "when": _when(h.get("created_at") or h.get("timestamp") or h.get("date")),
            "path": h.get("source_path"), "line": next((h[k] for k in ("line_number", "line", "message_index") if h.get(k) is not None), None),
            "text": _scrub(str(text)), "score": h.get("score"), "source": "cass"}


_RECENCY_RE = r"\b(?:last|latest|recent|most\s+recent|newest|previous|earlier|yesterday|today)\b"
_FILLER_WORDS = {
    "what", "was", "were", "is", "are", "our", "my", "the", "a", "an", "in", "on", "with", "from", "of", "for", "to", "i",
    "did", "do", "does", "sent", "send", "said", "say", "tell", "show", "me", "give",
    "last", "latest", "recent", "most", "newest", "previous", "earlier", "conversation", "conversations",
    "convversation", "convo", "chat", "chats", "message", "messages", "session", "sessions", "history",
    "discussed", "talked", "about", "code", "coding", "agent", "agents", "assistant", "google", "googel", "ai",
}
_AGENT_PHRASES = (
    (r"\banti[\s-]+gravity\b", "antigravity"),
    (r"\bclaude[\s-]+code\b", "claude_code"),
    (r"\bopen[\s-]+code\b", "opencode"),
)
_KNOWN_AGENTS = {
    "antigravity": "antigravity",
    "claude": "claude_code",
    "claude-code": "claude_code",
    "claude_code": "claude_code",
    "codex": "codex",
    "cursor": "cursor",
    "gemini": "gemini",
    "copilot": "copilot",
    "aider": "aider",
    "opencode": "opencode",
}


def _rewrite_recency_query(query: str, agent: str | None) -> tuple[str, str | None, bool]:
    """Detect recency queries like 'last conversation in antigravity' and sort by timestamp DESC."""
    import re

    raw = (query or "").strip()
    normalized = raw.lower()
    for pat, repl in _AGENT_PHRASES:
        normalized = re.sub(pat, repl, normalized)
    is_recent = bool(re.search(_RECENCY_RE, normalized, re.I)) or not raw
    inferred_agent = agent
    tokens = re.findall(r"[a-zA-Z0-9_-]+", normalized)
    if not inferred_agent:
        for tok in tokens:
            if tok in _KNOWN_AGENTS:
                inferred_agent = _KNOWN_AGENTS[tok]
                break
    meaningful = [
        t for t in tokens
        if t not in _FILLER_WORDS
        and t != (inferred_agent or "").lower()
        and _KNOWN_AGENTS.get(t) != inferred_agent
    ]
    if is_recent and inferred_agent and not meaningful:
        # Pure "last conversation in <agent>" — query by agent wildcard with recency sort.
        return "*", inferred_agent, True
    if is_recent and meaningful and len(meaningful) < len(tokens):
        return " ".join(meaningful), inferred_agent, True
    return raw or "*", inferred_agent, is_recent


def _timeline_recent(agent: str | None = None, limit: int = 10, days: int | None = None) -> list[dict[str, Any]]:
    """Fetch most recent sessions via ``cass timeline`` (since ``cass search '*'`` returns 0 hits)."""
    from datetime import datetime, timedelta, timezone

    windows = [days] if days else [7, 30, 365]
    want_agent = (agent or "").strip().lower()
    for d in windows:
        since = (datetime.now(timezone.utc) - timedelta(days=int(d))).strftime("%Y-%m-%d")
        try:
            data = _run("timeline", ["--since", since], timeout=20.0)
        except Exception as exc:  # noqa: BLE001
            logger.info("cass timeline failed: %s", str(exc)[:200])
            return []
        groups = (data or {}).get("groups") if isinstance(data, dict) else None
        if not isinstance(groups, dict):
            continue
        items: list[dict[str, Any]] = []
        for entries in groups.values():
            if not isinstance(entries, list):
                continue
            for e in entries:
                if not isinstance(e, dict):
                    continue
                e_agent = str(e.get("agent") or "").lower()
                if want_agent and e_agent != want_agent:
                    continue
                ts = e.get("ended_at") or e.get("started_at")
                items.append({
                    "agent": e.get("agent"),
                    "conversation": e.get("id") or e.get("source_path"),
                    "workspace": e.get("workspace") or e.get("cwd"),
                    "title": str(e.get("title") or ""),
                    "when": _when(ts),
                    "path": e.get("source_path"),
                    "line": 1,
                    "text": _scrub(str(e.get("title") or "")),
                    "score": None,
                    "source": "cass",
                    "_ts": float(ts or 0) if ts is not None else 0.0,
                })
        if items:
            items.sort(key=lambda x: x.pop("_ts", 0.0), reverse=True)
            for it in items:
                it.pop("_ts", None)
            return items[:limit]
    return []


def search(query: str, limit: int = 10, agent: str | None = None, workspace: str | None = None, days: int | None = None,
           mode: str = "hybrid", timeout_ms: int = 15000, agents: list[str] | None = None) -> list[dict[str, Any]]:
    query, agent, sort_recent = _rewrite_recency_query(query, agent)
    if sort_recent and query == "*":
        recent = _timeline_recent(agent=agent or (agents[0] if agents else None), limit=limit, days=days)
        if recent:
            return recent
    fetch_limit = max(limit * 4, 40) if sort_recent else max(1, min(100, limit * 2))
    fetch_limit = min(100, fetch_limit)
    args = [query, "--limit", str(fetch_limit), "--mode", mode,
            "--timeout", str(timeout_ms), "--no-maintenance", "--max-content-length", "1200"]
    for a in ([agent] if agent else agents or []):
        args += ["--agent", a]
    if workspace:
        args += ["--workspace", workspace]
    if days:
        args += ["--days", str(days)]
    only = {"agents": [agent] if agent else agents or [], "workspaces": [workspace] if workspace else [], "created_from": int((time.time() - days * 86400) * 1000) if days else None}
    try:
        data = _kept(op="search", query=query, limit=fetch_limit, filters={k: v for k, v in only.items() if v})
    except Exception as exc:  # noqa: BLE001 - then as one program for this one question
        logger.info("CASS is asked the slow way: %s", str(exc)[:200])
        data = None
    try:
        data = data or _run("search", args, timeout=timeout_ms / 1000 + 10)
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
    if sort_recent:
        hits.sort(key=lambda h: str(h.get("when") or ""), reverse=True)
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


def _later(work, db: Session) -> None:
    """Done after the answer, with a session of its own; at once where there is only one connection."""
    if db.get_bind().dialect.name != "postgresql":
        work(db)
        return

    def run(own: Session) -> None:
        try:
            work(own)
            own.commit()
        except Exception as exc:  # noqa: BLE001 - what was found is in the answer; it is written down the next time
            logger.warning("what CASS found was not written down: %s: %s", type(exc).__name__, str(exc)[:200])
    _aside(run, db)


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
    rewritten_q, inferred_agent, _is_rec = _rewrite_recency_query(query, agent)
    if inferred_agent and not agent:
        agent = inferred_agent
    cfg = sources.config(db)
    on = sources.enabled_slugs(db)
    if agent and agent not in on:
        on = []
    rem = None
    if not available():
        from agentoodle.cognition.histories import remote

        rem = remote()
    # Asked at the same time as the own memory: neither waits for the other.
    local_query = "" if rewritten_q == "*" else rewritten_q
    own = _aside(lambda own_db: histories.search(own_db, local_query, limit=limit, agent=agent), db)
    if not cfg["cass"] or not on:
        out["cass"] = {"ok": False, "error": "off: switch CASS and at least one agent on in MCP & tools"}
    elif available() or rem is not None:
        try:
            wanted = {"query": query, "limit": limit, "agent": agent, "workspace": workspace, "days": days, "agents": on}
            hits = search(**wanted) if rem is None else rem.past_chats(wanted)
            _later(lambda own_db: remember(own_db, query, hits), db)            # nobody waits until it is written down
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
