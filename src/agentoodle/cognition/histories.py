"""Universal coding-agent memory: the person's sessions with other AI agents become part of the same world graph.

Native readers for the local histories of Claude Code, Codex CLI, Gemini CLI, Google Antigravity, Cursor, Cline
(and Roo / Kilo forks), OpenCode and ChatGPT exports. Each reads its tool's own on-disk format into one model
(conversation -> turns -> tool calls), incrementally (a cursor per source file), and ingests it:

  episode   conversation.turn        what was asked and answered (secrets scrubbed), searchable and consolidated
  entities  ai_agent, conversation, project (the session's workspace = the same project the watcher knows),
            file, decision, error
  relations project DISCUSSED_IN conversation · conversation MODIFIES file · file IMPLEMENTED_BY ai_agent ·
            file DISCUSSED_IN conversation · decision DISCUSSED_IN conversation · error RESOLVED_BY conversation ·
            owner WORKS_ON project · conversation RELATED_TO ai_agent
Decisions come from explicit plans (plan approvals, implementation plans); free-text decisions and facts are
extracted later by consolidation, which reads conversation.turn episodes like any other text.
CASS (cognition/cass.py) is used alongside for its 30+ providers and its search index; these readers keep the
platform working without it. Run on the host with: python -m agentoodle.cognition.histories
"""
from __future__ import annotations

import glob
import hashlib
import json
import logging
import os
import re
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from typing import TYPE_CHECKING

import numpy as np

from agentoodle.cognition.cass import _LazyMemory
from agentoodle.evomind.texts import Texts

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


mem = _LazyMemory()
logger = logging.getLogger("agentoodle.cognition.histories")

def home() -> Path:
    return Path(os.environ.get("COGNITION_HISTORY_HOME") or Path.home())
IDLE_SECONDS = 1800                  # a session file untouched this long is complete (its last turn is final)
MODIFY_WORDS = ("edit", "write", "patch", "create", "replace", "delete", "remove", "move", "rename", "insert", "apply")
READ_WORDS = ("read", "view", "open", "cat", "grep", "search", "glob", "list", "find")
_ERR = re.compile(r"(Traceback \(most recent call last\)[\s\S]{0,2000}?\n(\w[\w.]*(?:Error|Exception)\b[^\n]*)|"
                  r"^\s*(\w[\w.]*(?:Error|Exception)\b: [^\n]{3,200})|^(error(?:\[E\d+\])?: [^\n]{3,200})|"
                  r"^(npm ERR! [^\n]{3,200})|^(FAILED [^\n]{3,200}))", re.M)


@dataclass
class ToolCall:
    name: str
    args: dict[str, Any] = field(default_factory=dict)
    output: str = ""
    error: bool = False


@dataclass
class Turn:
    role: str                         # user | assistant
    text: str = ""
    ts: datetime | None = None
    tools: list[ToolCall] = field(default_factory=list)


@dataclass
class Conversation:
    agent: str
    id: str
    workspace: str | None = None
    title: str = ""
    turns: list[Turn] = field(default_factory=list)
    decisions: list[dict[str, str]] = field(default_factory=list)
    complete: bool = True


def _ts(v: Any) -> datetime | None:
    if v is None or v == "":
        return None
    try:
        if isinstance(v, (int, float)):
            return datetime.fromtimestamp(v / 1000 if v > 1e11 else v, tz=timezone.utc)
        s = str(v).replace("Z", "+00:00")
        d = datetime.fromisoformat(s)
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (ValueError, OSError, OverflowError):
        return None


def _text(content: Any) -> str:
    """Text from the many content shapes (str, list of parts, dict)."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        for k in ("text", "content", "output", "value"):
            if isinstance(content.get(k), (str, list)):
                return _text(content[k])
        return ""
    if isinstance(content, list):
        skip = {"thinking", "redacted_thinking", "image", "tool_use"}
        parts = (_text(c) for c in content if not (isinstance(c, dict) and c.get("type") in skip))
        return "\n".join(t for t in parts if t)
    return str(content)


class Builder:
    """Turns events (user / assistant text, tool calls and results) into turns: a turn opens with each real request."""

    def __init__(self) -> None:
        self.turns: list[Turn] = []
        self.pending: dict[str, ToolCall] = {}

    def user(self, text: str, ts: datetime | None) -> None:
        text = (text or "").strip()
        if not text:
            return
        self.turns.append(Turn("user", text, ts))

    def assistant(self, text: str, ts: datetime | None) -> None:
        text = (text or "").strip()
        if not text:
            return
        cur = self._assistant(ts)
        cur.text = (cur.text + "\n" + text).strip()

    def tool(self, name: str, args: Any, ts: datetime | None, call_id: str | None = None, output: str = "",
             error: bool = False) -> None:
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except (json.JSONDecodeError, ValueError):
                args = {"raw": args}
        call = ToolCall(str(name or "tool"), args if isinstance(args, dict) else {"value": args}, output or "", error)
        self._assistant(ts).tools.append(call)
        if call_id:
            self.pending[call_id] = call

    def result(self, call_id: str | None, output: str, error: bool = False) -> None:
        call = self.pending.get(call_id or "")
        if call is None and self.turns and self.turns[-1].tools:
            call = self.turns[-1].tools[-1]
        if call is not None:
            call.output = (call.output + "\n" + (output or "")).strip()[:4000]
            call.error = call.error or error

    def _assistant(self, ts: datetime | None) -> Turn:
        if not self.turns or self.turns[-1].role != "assistant":
            self.turns.append(Turn("assistant", "", ts))
        return self.turns[-1]


# ------------------------------------------------------------------------------------------------ connectors
class Connector:
    name = "base"
    label = "Base"

    def sources(self) -> list[Path]:
        return []

    def read(self, path: Path, state: dict[str, Any]) -> tuple[list[Conversation], dict[str, Any]]:
        raise NotImplementedError


def _jsonl(path: Path, offset: int) -> Iterator[tuple[int, int, dict[str, Any]]]:
    """(line_start, line_end, obj) for complete lines from `offset`."""
    with open(path, "rb") as fh:
        fh.seek(offset)
        pos = offset
        for raw in fh:
            start, pos = pos, pos + len(raw)
            if not raw.endswith(b"\n"):
                break                                   # being written: next time
            try:
                obj = json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if isinstance(obj, dict):
                yield start, pos, obj


def _idle(path: Path) -> bool:
    try:
        return time.time() - path.stat().st_mtime > IDLE_SECONDS
    except OSError:
        return True


class JsonlConnector(Connector):
    """Append-only session logs: read from the byte offset of the last open turn; a turn is ingested once closed."""

    def handle(self, obj: dict[str, Any], b: Builder, conv: Conversation) -> bool:
        """Feed one line; return True when it started a new user turn."""
        raise NotImplementedError

    def read(self, path: Path, state: dict[str, Any]) -> tuple[list[Conversation], dict[str, Any]]:
        offset = int(state.get("offset") or 0)
        try:
            if path.stat().st_size < offset:
                offset = 0                                   # rewritten file: start again (turns dedupe by hash)
        except OSError:
            return [], state
        conv = Conversation(self.name, state.get("conv_id") or path.stem, state.get("workspace"), state.get("title") or "")
        b = Builder()
        open_turn_start = offset
        last_end = offset
        for start, end, obj in _jsonl(path, offset):
            if self.handle(obj, b, conv):
                open_turn_start = start
            last_end = end
        complete = _idle(path)
        if not complete:
            # keep the last (still open) user turn for next time; everything before it is final
            idx = max((i for i, t in enumerate(b.turns) if t.role == "user"), default=None)
            if idx is not None and idx > 0:
                b.turns = b.turns[:idx]
                last_end = open_turn_start
            elif idx == 0:
                b.turns, last_end = [], offset
        conv.turns = b.turns
        conv.complete = complete
        new_state = {**state, "offset": last_end, "conv_id": conv.id, "workspace": conv.workspace, "title": conv.title}
        return ([conv] if conv.turns or conv.decisions else []), new_state


class ClaudeCode(JsonlConnector):
    name, label = "claude_code", "Claude Code"

    def sources(self) -> list[Path]:
        return [Path(p) for p in glob.glob(str(home() / ".claude" / "projects" / "*" / "*.jsonl"))]

    def handle(self, obj: dict[str, Any], b: Builder, conv: Conversation) -> bool:
        conv.id = obj.get("sessionId") or conv.id
        conv.workspace = obj.get("cwd") or conv.workspace
        if obj.get("type") == "summary" and obj.get("summary"):
            conv.title = conv.title or str(obj["summary"])[:200]
            return False
        if obj.get("isMeta") or obj.get("type") not in {"user", "assistant"}:
            return False
        ts = _ts(obj.get("timestamp"))
        msg = obj.get("message") or {}
        content = msg.get("content")
        if obj["type"] == "user":
            if isinstance(content, list) and any(isinstance(c, dict) and c.get("type") == "tool_result" for c in content):
                for c in content:
                    if isinstance(c, dict) and c.get("type") == "tool_result":
                        b.result(c.get("tool_use_id"), _text(c.get("content"))[:4000], bool(c.get("is_error")))
                return False
            text = _text(content)
            if text.startswith("<") and ("<command-" in text[:40] or "<local-command" in text[:40] or "<system-reminder>" in text[:40]):
                return False
            before = len(b.turns)
            b.user(text, ts)
            if not conv.title and text:
                conv.title = text.strip().splitlines()[0][:120]
            return len(b.turns) > before
        for c in content if isinstance(content, list) else [content]:
            if isinstance(c, dict) and c.get("type") == "tool_use":
                b.tool(c.get("name"), c.get("input") or {}, ts, c.get("id"))
                if c.get("name") == "ExitPlanMode" and isinstance(c.get("input"), dict) and c["input"].get("plan"):
                    conv.decisions.append({"title": str(c["input"]["plan"]).strip().splitlines()[0][:200],
                                           "text": str(c["input"]["plan"])[:4000], "kind": "plan"})
            elif isinstance(c, dict) and c.get("type") == "text":
                b.assistant(c.get("text") or "", ts)
            elif isinstance(c, str):
                b.assistant(c, ts)
        return False


class Codex(JsonlConnector):
    name, label = "codex", "Codex CLI"

    def sources(self) -> list[Path]:
        base = Path(os.environ.get("CODEX_HOME") or home() / ".codex")
        return [Path(p) for p in glob.glob(str(base / "sessions" / "**" / "*.jsonl"), recursive=True)]

    def handle(self, obj: dict[str, Any], b: Builder, conv: Conversation) -> bool:
        p = obj.get("payload") if isinstance(obj.get("payload"), dict) else obj
        ts = _ts(obj.get("timestamp"))
        kind = obj.get("type")
        if kind == "session_meta" or (p.get("cwd") and p.get("id") and "instructions" in p):
            conv.id = str(p.get("id") or conv.id)
            conv.workspace = p.get("cwd") or conv.workspace
            return False
        if kind == "turn_context" and p.get("cwd"):
            conv.workspace = conv.workspace or p["cwd"]
            return False
        t = p.get("type")
        if t == "message":
            text = _text(p.get("content"))
            if p.get("role") == "user":
                if text.lstrip().startswith(("<environment_context>", "<user_instructions>", "# AGENTS.md")):
                    return False
                before = len(b.turns)
                b.user(text, ts)
                conv.title = conv.title or text.strip().splitlines()[0][:120] if text.strip() else conv.title
                return len(b.turns) > before
            if p.get("role") == "assistant":
                b.assistant(text, ts)
        elif t in {"function_call", "custom_tool_call", "local_shell_call"}:
            b.tool(p.get("name") or t, p.get("arguments") or p.get("input") or p.get("action") or {}, ts, p.get("call_id"))
        elif t in {"function_call_output", "custom_tool_call_output"}:
            out = p.get("output")
            text = _text(out) if not isinstance(out, str) else out
            try:
                parsed = json.loads(text) if isinstance(text, str) and text.startswith("{") else None
            except json.JSONDecodeError:
                parsed = None
            code = (parsed or {}).get("metadata", {}).get("exit_code") if isinstance(parsed, dict) else None
            b.result(p.get("call_id"), (parsed or {}).get("output", text) if isinstance(parsed, dict) else text,
                     bool(code not in (None, 0)))
        return False


class GeminiCli(Connector):
    name, label = "gemini_cli", "Gemini CLI"

    def sources(self) -> list[Path]:
        return [Path(p) for p in glob.glob(str(home() / ".gemini" / "tmp" / "*" / "chats" / "*.json"))]

    def read(self, path: Path, state: dict[str, Any]) -> tuple[list[Conversation], dict[str, Any]]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return [], state
        conv = Conversation(self.name, str(data.get("sessionId") or path.stem))
        b = Builder()
        for m in data.get("messages") or []:
            ts = _ts(m.get("timestamp"))
            text = _text(m.get("content"))
            if m.get("type") == "user":
                b.user(text, ts)
                conv.title = conv.title or text.strip().splitlines()[0][:120] if text.strip() else conv.title
            elif m.get("type") in {"gemini", "model", "assistant"}:
                b.assistant(text, ts)
                for tc in m.get("toolCalls") or []:
                    b.tool(tc.get("name"), tc.get("args") or {}, ts, output=_text(tc.get("result"))[:4000],
                           error=str(tc.get("status") or "").lower() in {"error", "failed"})
        conv.turns, conv.complete = b.turns, _idle(path)
        return [conv], {"mtime": path.stat().st_mtime}


class Antigravity(JsonlConnector):
    """Google Antigravity, its CLI and its IDE each have a folder of their own. A conversation keeps its working documents (plans, task lists,
    walkthroughs) as markdown in its brain folder, where plans are the decisions, and what was said and done as a log of lines beside them."""
    name, label = "antigravity", "Google Antigravity"
    DOCS = {"implementation_plan.md": "plan", "task.md": "task list", "walkthrough.md": "walkthrough"}

    HOMES = ("antigravity", "antigravity-cli", "antigravity-ide")

    def sources(self) -> list[Path]:
        brains = [Path(p) for h in self.HOMES for p in glob.glob(str(home() / ".gemini" / h / "brain" / "*")) if os.path.isdir(p)]
        logs = (next((f for n in ("transcript_full.jsonl", "transcript.jsonl") if (f := b / ".system_generated" / "logs" / n).is_file()), None) for b in brains)
        return [b for b in brains if any((b / n).is_file() for n in self.DOCS)] + [f for f in logs if f]

    def handle(self, obj: dict[str, Any], b: Builder, conv: Conversation) -> bool:
        ts, kind, text = _ts(obj.get("created_at")), obj.get("type"), _text(obj.get("content"))
        if kind == "USER_INPUT":
            asked = re.search(r"<USER_REQUEST>(.*?)</USER_REQUEST>", text, re.S)
            text = (asked.group(1) if asked else text).strip()
            before = len(b.turns)
            b.user(text, ts)
            conv.title = conv.title or (text.splitlines()[0][:120] if text else "")
            return len(b.turns) > before
        if obj.get("source") != "MODEL":                         # what the program says to its own model, and what the person did by hand
            return False
        if kind == "PLANNER_RESPONSE":
            b.assistant(text, ts)
            for call in obj.get("tool_calls") or []:
                args = call.get("args") or {}
                conv.workspace = conv.workspace or (args.get("Cwd") if isinstance(args, dict) else None)
                b.tool(call.get("name"), args, ts)
        else:
            b.result(None, text[:4000], bool(obj.get("exit_code") or obj.get("error")))
        return False

    def read(self, path: Path, state: dict[str, Any]) -> tuple[list[Conversation], dict[str, Any]]:
        if path.suffix == ".jsonl":
            return super().read(path, {"conv_id": path.parents[2].name, **state})
        conv = Conversation(self.name, path.name)
        b = Builder()
        for fname, kind in self.DOCS.items():
            f = path / fname
            if not f.is_file():
                continue
            text = f.read_text(encoding="utf-8", errors="replace")[:20000]
            ts = datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc)
            title = next((ln.lstrip("# ").strip() for ln in text.splitlines() if ln.strip().startswith("#")), fname)
            conv.title = conv.title or title[:200]
            b.user(f"[{kind}] {title}", ts)
            b.assistant(text, ts)
            if kind == "plan":
                conv.decisions.append({"title": title[:200], "text": text[:4000], "kind": "implementation plan"})
            for m in re.finditer(r"file:///([A-Za-z]:/[^)\s#]+|/[^)\s#]+)", text):
                b.turns[-1].tools.append(ToolCall("mentions", {"path": m.group(1)}))
        conv.turns = b.turns
        return ([conv] if conv.turns else []), {"mtime": max((p.stat().st_mtime for p in path.iterdir()), default=0)}


class Cline(Connector):
    name, label = "cline", "Cline / Roo / Kilo"
    EXT = ("saoudrizwan.claude-dev", "rooveterinaryinc.roo-cline", "kilocode.kilo-code")

    def sources(self) -> list[Path]:
        bases = [home() / "AppData" / "Roaming", home() / ".config", home() / "Library" / "Application Support"]
        out = []
        for base in bases:
            for app in ("Code", "Cursor", "Windsurf", "VSCodium", "Code - Insiders"):
                for ext in self.EXT:
                    out += [Path(p) for p in glob.glob(str(base / app / "User" / "globalStorage" / ext / "tasks" / "*"))]
        return [p for p in out if (p / "api_conversation_history.json").is_file()]

    def read(self, path: Path, state: dict[str, Any]) -> tuple[list[Conversation], dict[str, Any]]:
        try:
            msgs = json.loads((path / "api_conversation_history.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return [], state
        conv = Conversation(self.name, path.name)
        b = Builder()
        ts = _ts(int(path.name)) if path.name.isdigit() else None
        for m in msgs:
            content = m.get("content")
            parts = content if isinstance(content, list) else [{"type": "text", "text": _text(content)}]
            if m.get("role") == "user":
                results = [p for p in parts if isinstance(p, dict) and p.get("type") == "tool_result"]
                for r in results:
                    b.result(r.get("tool_use_id"), _text(r.get("content")), bool(r.get("is_error")))
                text = "\n".join(_text(p) for p in parts if isinstance(p, dict) and p.get("type") == "text")
                text = re.sub(r"<environment_details>[\s\S]*?</environment_details>", "", text).strip()
                if text and not results:
                    b.user(text, ts)
                    conv.title = conv.title or re.sub(r"</?task>", "", text).strip().splitlines()[0][:120]
            else:
                for p in parts:
                    if isinstance(p, dict) and p.get("type") == "tool_use":
                        b.tool(p.get("name"), p.get("input") or {}, ts, p.get("id"))
                    elif isinstance(p, dict) and p.get("type") == "text":
                        b.assistant(p.get("text") or "", ts)
        conv.turns, conv.complete = b.turns, _idle(path / "api_conversation_history.json")
        return [conv], {"mtime": (path / "api_conversation_history.json").stat().st_mtime}


class OpenCode(Connector):
    name, label = "opencode", "OpenCode"

    def _storage(self) -> Path:
        return Path(os.environ.get("OPENCODE_DATA") or home() / ".local" / "share" / "opencode") / "storage"

    def sources(self) -> list[Path]:
        return [Path(p) for p in glob.glob(str(self._storage() / "message" / "*")) if os.path.isdir(p)]

    def read(self, path: Path, state: dict[str, Any]) -> tuple[list[Conversation], dict[str, Any]]:
        sid = path.name
        st = self._storage()
        info = {}
        for cand in glob.glob(str(st / "session" / "**" / f"{sid}.json"), recursive=True):
            try:
                info = json.loads(Path(cand).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                pass
        conv = Conversation(self.name, sid, info.get("directory"), str(info.get("title") or ""))
        msgs = []
        for f in path.glob("*.json"):
            try:
                msgs.append(json.loads(f.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError):
                continue
        msgs.sort(key=lambda m: ((m.get("time") or {}).get("created") or 0))
        b = Builder()
        for m in msgs:
            ts = _ts((m.get("time") or {}).get("created"))
            conv.workspace = conv.workspace or (m.get("path") or {}).get("cwd")
            parts = []
            for pf in sorted(glob.glob(str(st / "part" / str(m.get("id")) / "*.json"))):
                try:
                    parts.append(json.loads(Path(pf).read_text(encoding="utf-8")))
                except (OSError, json.JSONDecodeError):
                    continue
            text = "\n".join(p.get("text") or "" for p in parts if p.get("type") == "text")
            if m.get("role") == "user":
                b.user(text, ts)
            else:
                b.assistant(text, ts)
                for p in parts:
                    if p.get("type") == "tool":
                        s = p.get("state") or {}
                        b.tool(p.get("tool"), s.get("input") or {}, ts, output=_text(s.get("output"))[:4000],
                               error=s.get("status") == "error")
        conv.turns = b.turns
        conv.title = conv.title or next((t.text.splitlines()[0][:120] for t in b.turns if t.role == "user"), "")
        return ([conv] if conv.turns else []), {"mtime": max((f.stat().st_mtime for f in path.glob("*.json")), default=0)}


class Cursor_(Connector):
    name, label = "cursor", "Cursor"

    def sources(self) -> list[Path]:
        bases = [home() / "AppData" / "Roaming" / "Cursor", home() / ".config" / "Cursor", home() / "Library" / "Application Support" / "Cursor"]
        return [b / "User" / "globalStorage" / "state.vscdb" for b in bases if (b / "User" / "globalStorage" / "state.vscdb").is_file()]

    def read(self, path: Path, state: dict[str, Any]) -> tuple[list[Conversation], dict[str, Any]]:
        seen: dict[str, Any] = dict(state.get("composers") or {})
        try:
            con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro&immutable=1", uri=True, timeout=5)
        except sqlite3.Error:
            return [], state
        convs = []
        try:
            for key, value in con.execute("select key, value from cursorDiskKV where key like 'composerData:%'"):
                try:
                    d = json.loads(value)
                except (TypeError, json.JSONDecodeError):
                    continue
                cid = d.get("composerId") or key.split(":", 1)[1]
                stamp = d.get("lastUpdatedAt") or d.get("createdAt") or 0
                if seen.get(cid) == stamp:
                    continue
                bubbles = d.get("conversation") or []
                if not bubbles and d.get("fullConversationHeadersOnly"):
                    for h in d["fullConversationHeadersOnly"]:
                        row = con.execute("select value from cursorDiskKV where key = ?",
                                          (f"bubbleId:{cid}:{h.get('bubbleId')}",)).fetchone()
                        if row:
                            try:
                                bubbles.append(json.loads(row[0]))
                            except (TypeError, json.JSONDecodeError):
                                pass
                conv = Conversation(self.name, cid, None, str(d.get("name") or ""))
                b = Builder()
                for bub in bubbles:
                    ts = _ts(bub.get("createdAt") or d.get("createdAt"))
                    if bub.get("type") == 1:
                        b.user(bub.get("text") or "", ts)
                        conv.title = conv.title or (bub.get("text") or "").strip().splitlines()[0][:120] if (bub.get("text") or "").strip() else conv.title
                    elif bub.get("type") == 2:
                        b.assistant(bub.get("text") or "", ts)
                        tf = bub.get("toolFormerData") or {}
                        if tf.get("name"):
                            b.tool(tf.get("name"), tf.get("params") or tf.get("rawArgs") or {}, ts,
                                   output=_text(tf.get("result"))[:4000], error=str(tf.get("status") or "") == "error")
                    for rf in (bub.get("relevantFiles") or [])[:20]:
                        if isinstance(rf, str) and b.turns:
                            b.turns[-1].tools.append(ToolCall("mentions", {"path": rf}))
                conv.turns = b.turns
                if conv.turns:
                    convs.append(conv)
                seen[cid] = stamp
        except sqlite3.Error:
            pass
        finally:
            con.close()
        return convs, {"composers": seen}


class ChatGPTExport(Connector):
    """ChatGPT has no local history: point COGNITION_HISTORY_IMPORTS at the conversations.json of a data export."""
    name, label = "chatgpt", "ChatGPT (export)"

    def sources(self) -> list[Path]:
        paths = [p.strip() for p in re.split(r"[;,]", os.environ.get("COGNITION_HISTORY_IMPORTS", "")) if p.strip()]
        return [Path(p) for p in paths if Path(p).is_file() and Path(p).name.lower().startswith("conversations")]

    def read(self, path: Path, state: dict[str, Any]) -> tuple[list[Conversation], dict[str, Any]]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return [], state
        convs = []
        for c in data if isinstance(data, list) else []:
            conv = Conversation(self.name, str(c.get("id") or c.get("conversation_id") or c.get("title")), None, str(c.get("title") or ""))
            nodes = [n.get("message") for n in (c.get("mapping") or {}).values() if isinstance(n, dict) and n.get("message")]
            nodes.sort(key=lambda m: m.get("create_time") or 0)
            b = Builder()
            for m in nodes:
                role = (m.get("author") or {}).get("role")
                text = "\n".join(str(p) for p in ((m.get("content") or {}).get("parts") or []) if isinstance(p, str))
                if role == "user":
                    b.user(text, _ts(m.get("create_time")))
                elif role == "assistant":
                    b.assistant(text, _ts(m.get("create_time")))
            conv.turns = b.turns
            if conv.turns:
                convs.append(conv)
        return convs, {"mtime": path.stat().st_mtime}


def to_json(conv: Conversation) -> dict[str, Any]:
    from dataclasses import asdict

    def enc(v: Any) -> Any:
        if isinstance(v, datetime):
            return v.isoformat()
        if isinstance(v, dict):
            return {k: enc(x) for k, x in v.items()}
        if isinstance(v, list):
            return [enc(x) for x in v]
        return v

    return enc(asdict(conv))


def from_json(d: dict[str, Any]) -> Conversation:
    turns = [Turn(t["role"], t.get("text") or "", _ts(t.get("ts")),
                  [ToolCall(c["name"], c.get("args") or {}, c.get("output") or "", bool(c.get("error"))) for c in t.get("tools") or []])
             for t in d.get("turns") or []]
    return Conversation(d["agent"], d["id"], d.get("workspace"), d.get("title") or "", turns, list(d.get("decisions") or []),
                        bool(d.get("complete", True)))


class Remote:
    """The same connectors, run by the desktop host helper on the person's computer (containers cannot see it)."""

    def __init__(self, url: str, token: str) -> None:
        self.url, self.token = url.rstrip("/"), token

    def fs(self, op: str, body: dict[str, Any], timeout: float = 120) -> dict[str, Any]:
        """Read-only folder work on the person's computer (scan, git, dirs), within the computer-files scope."""
        return self._post(op, body, timeout=timeout, base="fs")

    def _post(self, op: str, body: dict[str, Any], timeout: float = 60, base: str = "history") -> dict[str, Any]:
        from agentoodle import net

        r = net.post(f"{self.url}/{base}/{op}", json=body, headers={"Authorization": f"Bearer {self.token}"}, timeout=timeout)
        if r.status_code >= 400:
            try:
                why = r.json().get("error") or r.text
            except ValueError:
                why = r.text
            raise RuntimeError(f"desktop helper {op}: {str(why)[:300]}")
        return r.json()

    def ask_files(self, tool: str, arguments: dict[str, Any], timeout: float = 60) -> dict[str, Any]:
        """A tool of the helper's own file server, which is renewed with every update."""
        from agentoodle import net

        said = net.post(f"{self.url}/files/mcp/", timeout=timeout, headers={"Authorization": f"Bearer {self.token}", "Accept": "application/json, text/event-stream"},
                        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}).json()["result"]
        if said.get("isError"):
            raise RuntimeError(str(said.get("content"))[:300])
        return said.get("structuredContent") or json.loads(said["content"][0]["text"])

    def past_chats(self, wanted: dict[str, Any]) -> list[dict[str, Any]]:
        """What CASS finds. Its kept reader lives in the helper's own file server; an older one is asked as before."""
        try:
            return self.ask_files("past_chats", {k: v for k, v in wanted.items() if v is not None})["hits"]
        except Exception as exc:  # noqa: BLE001
            logger.warning("past chats through the file server: %s", str(exc)[:200])
            return self._post("cass_search", wanted).get("hits", [])

    def discover(self) -> list[dict[str, Any]]:
        return self._post("discover", {})["agents"]

    def sources(self, agent: str) -> list[str]:
        return [m["path"] for m in self.sources_meta(agent)]

    def sources_meta(self, agent: str) -> list[dict[str, Any]]:
        return self._post("sources", {"agent": agent}, timeout=120)["sources"]

    def read(self, agent: str, path: str, state: dict[str, Any]) -> tuple[list[Conversation], dict[str, Any], bool]:
        d = self._post("read", {"agent": agent, "path": path, "state": state}, timeout=120)
        return [from_json(c) for c in d["conversations"]], d["state"], bool(d.get("changed", True))


def remote() -> Remote | None:
    """The host helper, when this process cannot see a home folder with histories (e.g. inside a container)."""
    from agentoodle.config import get_settings

    url = get_settings().desktop_host_url
    token = os.environ.get("DESKTOP_HOST_TOKEN", "")
    if not url or not token or os.environ.get("COGNITION_HISTORY_LOCAL", "").lower() in {"1", "true", "yes"}:
        return None
    if not Path("/.dockerenv").exists() and os.environ.get("COGNITION_HISTORY_REMOTE", "").lower() not in {"1", "true", "yes"}:
        return None
    return Remote(url, token)


CONNECTORS: dict[str, Connector] = {c.name: c for c in (ClaudeCode(), Codex(), GeminiCli(), Antigravity(), Cursor_(),
                                                         Cline(), OpenCode(), ChatGPTExport())}


def _excluded(conv: Conversation, path: Path) -> bool:
    pattern = os.environ.get("COGNITION_HISTORY_EXCLUDE", r"claude-mem[\\/-]observer|observer-sessions")
    return bool(pattern) and bool(re.search(pattern, f"{path} {conv.workspace or ''}", re.I))


# ------------------------------------------------------------------------------------------------ ingestion
def _file_ref(raw: Any, workspace: str | None) -> str | None:
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 400 or "\n" in raw:
        return None
    p = raw.strip().strip("'\"")
    if p.startswith("file://"):
        p = p[7:].lstrip("/") if re.match(r"file:///[A-Za-z]:", raw) else p[7:]
    if not re.search(r"[\\/]|\.\w{1,6}$", p):
        return None
    if not os.path.isabs(p) and workspace:
        p = os.path.join(workspace, p)
    return os.path.normpath(p)


def _paths_in(call: ToolCall, workspace: str | None) -> list[str]:
    out = []
    for k, v in (call.args or {}).items():
        if k.lower() in {"file_path", "path", "filepath", "file", "target_file", "notebook_path", "filename", "relative_workspace_path", "absolutepath", "targetfile"}:
            ref = _file_ref(v, workspace)
            if ref:
                out.append(ref)
    patch = (call.args or {}).get("input") or (call.args or {}).get("patch")
    if isinstance(patch, str):
        for m in re.finditer(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", patch, re.M):
            ref = _file_ref(m.group(1), workspace)
            if ref:
                out.append(ref)
    return list(dict.fromkeys(out))[:20]


def error_signature(text: str) -> str | None:
    m = _ERR.search(text or "")
    if not m:
        return None
    line = next(g for g in m.groups()[1:] if g) if any(m.groups()[1:]) else m.group(0)
    line = re.sub(r"(?:[A-Za-z]:)?[\\/][^\s:'\"]+", "<path>", line.strip())
    line = re.sub(r"'[^']{0,80}'|\"[^\"]{0,80}\"", "<x>", line)
    line = re.sub(r"\b0x[0-9a-f]+\b|\b\d+\b", "<n>", line)
    return line[:200]


def ingest(db: Session, conv: Conversation, start: int = 0, skip: int = 0, hold_last: bool = False) -> dict[str, int]:
    """Put a conversation's turns into the episodic log and the graph.
    start: index of the first pair in `conv.turns` within the whole conversation (append-only logs pass only new turns);
    skip: pairs already ingested (whole-file formats re-read everything); hold_last: the last pair may still be
    changing (session active), so it waits. Returns stats with "pairs": how many pairs are now done."""
    label = CONNECTORS[conv.agent].label if conv.agent in CONNECTORS else conv.agent
    agent = mem.entity(db, "ai_agent", conv.agent, label, touch=False)
    title = mem.scrub(conv.title or f"{label} session")[:200]
    c_ent = mem.entity(db, "conversation", f"{conv.agent}:{conv.id}", title, {"agent": conv.agent}, touch=True)
    mem.assert_fact(db, c_ent, mem.RELATED_TO, agent, source=f"history:{conv.agent}", functional=False)
    project = None
    if conv.workspace:
        ws = os.path.normpath(conv.workspace)
        project = mem.entity(db, "project", ws, Path(ws).name or ws, touch=True)
        mem.assert_fact(db, project, mem.DISCUSSED_IN, c_ent, source=f"history:{conv.agent}", functional=False)
        mem.assert_fact(db, ("person", "owner", "You (owner)"), mem.WORKS_ON, project, source=f"history:{conv.agent}", functional=False)
    ents = [c_ent, agent] + ([project] if project else [])
    stats = {"turns": 0, "files": 0, "errors": 0, "decisions": 0, "pairs": 0}
    turns = conv.turns
    # pair each request with the work and answer that followed it
    pairs: list[tuple[Turn | None, Turn | None]] = []
    i = 0
    while i < len(turns):
        if turns[i].role == "user":
            nxt = turns[i + 1] if i + 1 < len(turns) and turns[i + 1].role == "assistant" else None
            pairs.append((turns[i], nxt))
            i += 2 if nxt else 1
        else:
            pairs.append((None, turns[i]))
            i += 1
    if hold_last and pairs:
        pairs = pairs[:-1]
    stats["pairs"] = len(pairs)
    open_errors: list[tuple[str, Any]] = []
    for n, (u, a) in enumerate(pairs):
        if n < skip:
            continue
        idx = start + n
        req = mem.scrub(u.text if u else "")
        ans = mem.scrub(a.text if a else "")
        tools = a.tools if a else []
        modified, read = [], []
        for call in tools:
            low = call.name.lower()
            for path in _paths_in(call, conv.workspace):
                (modified if any(w in low for w in MODIFY_WORDS) else read).append(path)
        errors = []
        for call in tools:
            if call.error or call.output:
                sig = error_signature(call.output) if (call.error or "error" in call.output.lower()[:4000]) else None
                if sig:
                    errors.append(sig)
        summary = (f"[{label}] {title}\nRequest: {req}" if req else f"[{label}] {title}") + (f"\nAnswer: {ans}" if ans else "")
        if tools:
            summary += "\nTools: " + ", ".join(dict.fromkeys(c.name for c in tools))[:300]
        ep = mem.record(db, f"history:{conv.agent}", "conversation.turn", summary,
                        {"agent": conv.agent, "conversation": conv.id, "index": idx, "workspace": conv.workspace,
                         "modified": modified[:20], "read": read[:20], "errors": errors[:5], "tools": len(tools),
                         "problems": errors[:3]},
                        entities=ents, severity=2 if errors else 1, ts=(u.ts if u and u.ts else (a.ts if a else None)),
                        chash=mem.content_hash("turn", conv.agent, conv.id, idx))
        stats["turns"] += 1
        for path in dict.fromkeys(modified):
            f = mem.entity(db, "file", path, Path(path).name, touch=True)
            mem.assert_fact(db, c_ent, mem.MODIFIES, f, source=f"history:{conv.agent}", episode=ep, functional=False)
            mem.assert_fact(db, f, mem.IMPLEMENTED_BY, agent, source=f"history:{conv.agent}", episode=ep, functional=False)
            if project is not None and path.lower().startswith(os.path.normpath(conv.workspace or "").lower()):
                mem.assert_fact(db, project, mem.CONTAINS, f, source=f"history:{conv.agent}", functional=False, confidence=0.6)
            stats["files"] += 1
        for path in dict.fromkeys(read):
            f = mem.entity(db, "file", path, Path(path).name, touch=False)
            mem.assert_fact(db, f, mem.DISCUSSED_IN, c_ent, source=f"history:{conv.agent}", episode=ep, functional=False)
        # an error is resolved when later work in the same conversation no longer hits it
        for sig in errors:
            e_ent = mem.entity(db, "error", sig, sig, touch=True)
            mem.assert_fact(db, e_ent, mem.DISCUSSED_IN, c_ent, source=f"history:{conv.agent}", episode=ep, functional=False)
            open_errors.append((sig, e_ent))
            stats["errors"] += 1
        if open_errors and not errors and (modified or ans):
            for sig, e_ent in open_errors:
                mem.assert_fact(db, e_ent, mem.RESOLVED_BY, c_ent, source=f"history:{conv.agent}", episode=ep, functional=False)
                mem.assert_fact(db, e_ent, "solution", value=mem.scrub((ans or req)[:800]), source=f"history:{conv.agent}",
                                episode=ep, functional=False, confidence=0.6)
            open_errors = []
    for d in conv.decisions:
        text = mem.scrub(d.get("text") or "")
        dec = mem.entity(db, "decision", hashlib.sha1(text.encode()).hexdigest()[:24], mem.scrub(d.get("title") or "decision")[:200],
                         {"kind": d.get("kind")}, touch=True)
        ep = mem.record(db, f"history:{conv.agent}", "decision.recorded", f"Decision ({label}, {d.get('kind')}): {text}",
                        {"agent": conv.agent, "conversation": conv.id}, entities=[dec, c_ent] + ([project] if project else []),
                        severity=2, chash=mem.content_hash("decision", conv.agent, conv.id, text[:500]))
        mem.assert_fact(db, dec, mem.DISCUSSED_IN, c_ent, source=f"history:{conv.agent}", episode=ep, functional=False)
        mem.assert_fact(db, dec, mem.IMPLEMENTED_BY, agent, source=f"history:{conv.agent}", episode=ep, functional=False)
        if project is not None:
            mem.assert_fact(db, project, mem.RELATED_TO, dec, source=f"history:{conv.agent}", episode=ep, functional=False)
        stats["decisions"] += 1
    return stats


def _cursor_name(connector: str, path: Path) -> str:
    return f"hist:{connector}:{hashlib.sha1(str(path).encode()).hexdigest()[:20]}"


def _cursors(db: Session, connector: str) -> dict[str, Any]:
    from sqlalchemy import select

    from agentoodle.cognition.models import Cursor

    return {c.name: c for c in db.scalars(select(Cursor).where(Cursor.name.like(f"hist:{connector}:%")))}


def source_meta(c: Connector) -> list[dict[str, Any]]:
    """Every source with its size and modification time, newest first."""
    out = []
    for p in c.sources():
        try:
            st = p.stat()
        except OSError:
            continue
        if p.is_dir():   # folder-shaped sources (Antigravity, Cline, OpenCode): their newest file counts
            times = [f.stat().st_mtime for f in p.iterdir() if f.is_file()] or [st.st_mtime]
            out.append({"path": str(p), "mtime": max(times), "size": 0, "dir": True})
        else:
            out.append({"path": str(p), "mtime": st.st_mtime, "size": st.st_size})
    return sorted(out, key=lambda m: m["mtime"], reverse=True)


def _changed_meta(meta: dict[str, Any], state: dict[str, Any]) -> bool:
    if not state:
        return True
    if "offset" in state:
        return int(meta.get("size") or 0) != int(state.get("offset") or 0) or not state.get("final")
    if str(meta.get("path", "")).endswith(".vscdb"):
        return True
    seen = state.get("meta_mtime", state.get("mtime"))
    return float(meta.get("mtime") or 0) != float(seen if seen is not None else -1) or not state.get("final", True)


def _cursor(db: Session, connector: str, path: Path):
    from agentoodle.cognition.models import Cursor

    name = _cursor_name(connector, path)
    row = db.get(Cursor, name)
    if row is None:
        row = Cursor(name=name, position="", data={})
        db.add(row)
        db.flush()
    return row


def _changed(path: Path, state: dict[str, Any]) -> bool:
    try:
        st = path.stat()
    except OSError:
        return False
    if "offset" in state:
        return st.st_size != int(state.get("offset") or 0) or not state.get("final")
    return st.st_mtime != state.get("mtime") or path.suffix == ".vscdb"


def discover() -> list[dict[str, Any]]:
    """Which coding agents have history on this computer (and how much)."""
    out = []
    for c in CONNECTORS.values():
        try:
            srcs = c.sources()
        except Exception:  # noqa: BLE001
            srcs = []
        out.append({"agent": c.name, "label": c.label, "sources": len(srcs), "available": bool(srcs)})
    return out


def sync(db: Session, agents: list[str] | None = None, budget_seconds: float = 20.0, max_turns: int = 400) -> dict[str, Any]:
    """Incremental pass over every connector's sources, within a time and size budget (the rest next time).
    Reads locally, or through the desktop host helper when this process runs in a container."""
    rem = remote()
    report: dict[str, Any] = {"via": "host helper" if rem else "local"}
    total_turns = 0
    chosen = [n for n in CONNECTORS if not agents or n in agents]
    share = max(5.0, budget_seconds / max(1, len(chosen)))      # each agent gets its part: one never starves the rest
    for name in chosen:
        c = CONNECTORS[name]
        r = {"sources": 0, "read": 0, "turns": 0, "decisions": 0, "errors": 0, "files": 0, "failed": 0, "pending": 0}
        try:   # newest first, with size and time, so unchanged files are skipped without opening them
            metas = rem.sources_meta(name) if rem else source_meta(c)
        except Exception as exc:  # noqa: BLE001
            metas = []
            r["error"] = str(exc)[:200]
        r["sources"] = len(metas)
        started = time.monotonic()                               # the budget is for reading, not for listing
        cursors = _cursors(db, name)
        for meta in metas:
            path = Path(meta["path"])
            cur = cursors.get(_cursor_name(name, path))
            state = dict(cur.data or {}) if cur is not None else {}
            if not _changed_meta(meta, state):
                continue
            if time.monotonic() - started > share or total_turns >= max_turns:
                r["pending"] += 1
                continue
            cur = cur or _cursor(db, name, path)
            try:
                if rem:
                    convs, new_state, changed = rem.read(name, str(path), state)
                    if not changed:
                        continue
                else:
                    convs, new_state = c.read(path, state)
            except Exception as exc:  # noqa: BLE001 — one unreadable file never stops the sync
                r["failed"] += 1
                cur.position = f"error: {str(exc)[:150]}"
                continue
            appended = "offset" in new_state
            done: dict[str, int] = dict(state.get("pairs_by_conv") or {})
            ingested = 0
            for conv in convs:
                if _excluded(conv, path):
                    continue
                if appended:      # only new turns were read; they continue the numbering
                    st = ingest(db, conv, start=int(state.get("pairs") or 0))
                    new_state["pairs"] = int(state.get("pairs") or 0) + st["pairs"]
                else:             # the whole conversation was read again: skip what is already in memory
                    st = ingest(db, conv, skip=done.get(conv.id, 0), hold_last=not conv.complete)
                    done[conv.id] = max(done.get(conv.id, 0), st["pairs"])
                ingested += st["turns"]
                for k in ("turns", "decisions", "errors", "files"):
                    r[k] += st[k]
            if not appended:
                new_state["pairs_by_conv"] = done
            new_state["final"] = all(cv.complete for cv in convs) if convs else True
            new_state["meta_mtime"] = meta.get("mtime")
            cur.data, cur.position = new_state, datetime.now(timezone.utc).isoformat()
            r["read"] += 1
            total_turns += ingested
            db.flush()
        report[name] = r
    return report


_TURNS = Texts()


def search(db: Session, query: str, limit: int = 10, agent: str | None = None) -> list[dict[str, Any]]:
    """Local search over ingested sessions (used with or without CASS): meaning when embeddings are on, else words."""
    from sqlalchemy import select, text

    from agentoodle.cognition.models import Episode
    from agentoodle.llm import embeddings
    from agentoodle.evomind.listed import listed

    words = [w for w in re.findall(r"\w{3,}", query.lower())]
    # written out and not given as values: so the database knows that its index of just these (db.py) answers this
    stmt = select(Episode.id).where(text("cog_episodes.kind IN ('conversation.turn', 'decision.recorded')")).order_by(Episode.ts.desc())
    if agent:
        stmt = stmt.where(Episode.data["agent"].as_string() == agent)
    ids = listed(db, ("turns", agent), stmt)
    said = lambda missing: ((str(i), s) for i, s in db.execute(select(Episode.id, Episode.summary).where(Episode.id.in_([uuid.UUID(i) for i in missing]))))  # noqa: E731
    worth = _TURNS.row(ids, _TURNS.asks(set(words), query.lower()), said) if query else np.full(len(ids), 0.5)
    qv = embeddings.question(query) if embeddings.model() else None
    alike = embeddings.nearness("episode", qv[0], ids, lambda missing: embeddings.stored(db, Episode, missing)) if qv else None
    if alike is not None:
        worth = np.where(np.isnan(alike), worth, worth * 0.3 + alike)
    best = np.argsort(-worth, kind="stable")
    best = best[worth[best] > 0]
    out, seen, whole = [], set(), {}
    for n, place in enumerate(best):
        s, eid = float(worth[place]), ids[place]
        if eid not in whole:
            page = {uuid.UUID(ids[k]): ids[k] for k in best[n:n + 2 * limit]}
            whole = {page[e.id]: e for e in db.scalars(select(Episode).where(Episode.id.in_(list(page))))}
            if eid not in whole:                         # deleted meanwhile
                continue
        e = whole[eid]
        key = " ".join(e.summary.lower().split())
        if key in seen:                                   # the same turn stored twice is one result
            continue
        snippet = focus(e.summary, words)
        if snippet in seen:
            continue
        seen.update({key, snippet})
        out.append({"agent": (e.data or {}).get("agent"), "conversation": (e.data or {}).get("conversation"),
                    "workspace": (e.data or {}).get("workspace"), "when": e.ts.isoformat(), "kind": e.kind,
                    "text": snippet, "score": round(s, 3), "source": "agentoodle"})
        if len(out) >= limit:
            break
    return out


def embed_pending(db: Session, batch: int = 48, rounds: int = 4) -> int:
    """Give synced turns an embedding (a few batches per call), so history search works by meaning, not only words."""
    from sqlalchemy import select, text

    from agentoodle.cognition.models import Episode
    from agentoodle.llm import embeddings

    if not embeddings.model():
        return 0
    done = 0
    for _ in range(rounds):
        # written out and not given as values: only so the database knows that its index of those without a vector (db.py) answers this
        rows = list(db.scalars(select(Episode).where(text("cog_episodes.kind IN ('conversation.turn', 'decision.recorded')"),
                                                     Episode.embedding.is_(None)).order_by(Episode.ts.desc()).limit(batch)))
        if not rows:
            break
        vecs = embeddings.embed_many([r.summary[:2000] for r in rows])
        if not vecs or len(vecs) != len(rows):
            break
        for r, v in zip(rows, vecs):
            r.embedding = v
        db.flush()
        done += len(rows)
    return done


def focus(text: str, words: list[str], width: int = 900) -> str:
    """The part of a long turn that matches the question (a window with the most distinct query words)."""
    if len(text) <= width or not words:
        return text[:width]
    low, best, best_at = text.lower(), -1, 0
    for at in range(0, len(text) - width + 1, max(50, width // 6)):
        window = low[at:at + width]
        hits = sum(1 for w in set(words) if w in window)
        if hits > best:
            best, best_at = hits, at
    head = text[:160].split(" Request:")[0]               # keep who/what the turn is about
    piece = text[best_at:best_at + width]
    return piece if best_at == 0 else f"{head} … {piece}"


def main() -> None:
    """Host-side sync (histories live in the person's home folder, which containers do not see)."""
    import argparse

    from agentoodle.db import PlatformSession, init_db

    ap = argparse.ArgumentParser(description="Ingest coding-agent histories into Agentoodle memory")
    ap.add_argument("--agent", action="append")
    ap.add_argument("--budget", type=float, default=120.0)
    ap.add_argument("--max-turns", type=int, default=5000)
    ap.add_argument("--discover", action="store_true")
    args = ap.parse_args()
    if args.discover:
        print(json.dumps(discover(), indent=2))
        return
    init_db()
    with PlatformSession() as db:
        print(json.dumps(sync(db, args.agent, args.budget, args.max_turns), indent=2))
        db.commit()


if __name__ == "__main__":
    main()
