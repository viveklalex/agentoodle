"""Strict filesystem protection, enforced where tools execute (tools/gateway.py), not by instructions to a model.

Default (FS_PROTECTION=strict): every agent — child agents, skills, workflows and Overseer-run tools included, since
they all execute through the same gateway — may explore, read, search, index and analyse, but may NOT create, edit,
overwrite, rename, move or delete any file or folder, run a command that is not provably read-only, control the
desktop (typing into an app can change files) or install software, unless the owner explicitly permits that exact
operation first. Each tool call is classified by its real effect:

  read     nothing changes                              -> runs
  create / modify / delete / move   on exact paths      -> owner approval of this exact call (paths + change shown)
  execute  a command / script whose effect is unknown   -> owner approval of this exact command
  control  keyboard/mouse on the desktop                -> owner approval once per job
  install  software                                     -> owner approval of this exact install

When the owner has chosen "Free use, supervised" (Access), creating and changing files is not asked about: it is written into the record
(FsDecision), and a file that exists is copied first, so nothing written over is lost. The desktop, scripts in the sandbox and writing to a
place where a file starts something or holds settings are looked at by the supervisor (hitl/supervisor.py): fine -> done and recorded,
suspicious -> blocked and reported to the owner, no job waits for an answer. What the signed constitution keeps for the owner (class C:
deleting, commands on the computer, installs, and moving, which can lose a file) is asked as before.

Approval comes only from the owner (the HITL request in the approvals inbox, or an exact-call approval the engine
already obtained for this same call, or a standing grant the owner created through the API for a folder and
operations). No agent can create grants. A refusal is remembered for the target (path or command): any later attempt
on it — through another tool, the terminal, a script, a child agent or a workflow — is refused without asking again.
"""
from __future__ import annotations

import contextvars
import json
import ntpath
import os
import re
import shlex
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import Boolean, DateTime, JSON, String, Text, Uuid, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from agentoodle.db import Base
from agentoodle.mcp_servers.local_files import each

DENY_HOURS = 24


def _now() -> datetime:
    return datetime.now(timezone.utc)


class FsGrant(Base):
    """A standing permission the OWNER created: these operations are allowed under this folder (until it expires)."""
    __tablename__ = "fs_grants"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    path: Mapped[str] = mapped_column(String(1000))
    ops: Mapped[list[str]] = mapped_column(JSON, default=list)            # read, create, modify, delete, move
    # allow: these operations need no approval under the folder. deny: never, for anyone it applies to (no approval
    # can override a deny rule; the owner removes the rule instead). agent_id None = every agent.
    mode: Mapped[str] = mapped_column(String(8), default="allow")
    agent_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(120), default="owner")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class FsDecision(Base):
    """The owner's answer about one operation: approvals are single-use for the exact call; refusals bind the target."""
    __tablename__ = "fs_decisions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    call_key: Mapped[str] = mapped_column(String(80), index=True)
    op: Mapped[str] = mapped_column(String(20))
    target: Mapped[str] = mapped_column(String(1000), index=True)
    approved: Mapped[bool] = mapped_column(Boolean)
    used: Mapped[bool] = mapped_column(Boolean, default=False)
    task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    agent: Mapped[str] = mapped_column(String(200), default="")
    reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


@dataclass(frozen=True)
class Effect:
    op: str          # create | modify | delete | move | execute | control | install
    target: str      # absolute path, command line, "desktop" or what is installed

    def text(self) -> str:
        return {"create": "create", "modify": "change", "delete": "DELETE", "move": "move/rename",
                "execute": "run", "control": "control the desktop", "install": "install"}.get(self.op, self.op) + f": {self.target}"


def mode() -> str:
    return os.environ.get("FS_PROTECTION", "strict").lower()


# ------------------------------------------------------------------------------------------------ classification
# A command only reads when that is proved: every part begins with a program of this list, with nothing in it that starts another program, and with
# no option that writes. It used to look for forbidden words, and `dir & x.exe`, `echo $(x)`, `env x` or `sort a -o b` passed for reading.
_ANY = re.compile("")
READ_ONLY_CMDS: dict[str, re.Pattern] = {**dict.fromkeys((
    "ls dir cat type head tail more pwd cd echo grep findstr where which whoami wc stat du df uname printenv systeminfo ver get-childitem gci "
    "get-content gc select-string sls test-path get-item gi resolve-path get-location gl get-process ps get-date get-command measure-object "
    "select-object where-object sort-object format-table format-list get-filehash get-itemproperty jq cut diff fc comp tasklist netstat").split(), _ANY),
    # What else each may be given, as one line of its arguments: these can write, run or set something with others.
    "env": re.compile(r"$"), "set": re.compile(r"$"), "hostname": re.compile(r"$"), "date": re.compile(r"(-u|/t|\+\S*)?$"),
    "sed": re.compile(r"-n \d+(,\d+)?p( [^-\s]\S*)*$"), "sort": re.compile(r"(-[bdfghinruzV]+ |-[kt] ?\S+ )*([^-/\s]\S*( |$))*$"),
    "uniq": re.compile(r"(-[cdiu]+ ?)*([^-\s]\S*)?$"), "tree": re.compile(r"(-[adfiL]+ |/[afAF] ?|\d+ )*([^-/\s]\S*)?$"), "file": re.compile(r"[^-\s]\S*$"),
    "rg": re.compile(r"(?!.*--(pre|hostname))"), "nvidia-smi": re.compile(r"(-L|-q|--query\S*|--format\S*| )*$"), "cass": re.compile(r"(?!index|tui|$)"),
}
_VERSION = r"(--version|-v|-V)$"
READ_ONLY_SUB: dict[str, re.Pattern] = {k: re.compile(v) for k, v in {
    "git": r"(?!.*(--o(?!neline|nly)|--ext|--exec|--upl|\s-O))((status|log|diff|show|rev-parse|ls-files|blame|describe|shortlog|grep|cat-file|ls-tree)\b"
           r"|(branch|tag|remote)( (-a|-r|-v|-vv|-l|--list|--all|--remotes|--show-current))*$|worktree list$|reflog( show\b.*)?$|config (--list|-l|--get \S+)$)",
    "pip": r"(list|show|freeze|check|index versions)\b|" + _VERSION, "python": _VERSION, "python3": _VERSION, "py": r"-0$|" + _VERSION, "node": _VERSION,
    "npm": r"(ls|list|view|outdated)\b|config (get|list|ls)\b|" + _VERSION, "docker": r"(ps|images|inspect|logs|version|info|stats)\b",
    "cargo": r"(tree|metadata)\b|" + _VERSION, "go": r"version$|env( [A-Z]+)*$", "dotnet": r"(--info|--list-sdks|--version)$", "ollama": r"(list|ps|show)\b",
    "kubectl": r"(get|describe|logs|version)\b", "conda": r"(list|info)\b|env list$", "winget": r"(list|show|search)\b"}.items()}
_QUIET = re.compile(r"\d?>&\d|\d?>\s*(/dev/null|nul|\$null)(?=[\s;|&]|$)", re.I)      # errors joined or thrown away: nothing is written
# git takes a shortened option too: --outpu=x writes like --output=x.
_STARTS_MORE = re.compile(r"[`^{}\x00]|\$[('{]|[<>]\(|\\\"")                             # in one of the three shells this runs or hides something, quoted or not


def _only_reads(cmd: str) -> bool:
    cmd = _QUIET.sub(" ", cmd)
    if _STARTS_MORE.search(cmd):
        return False
    # Only double quotes quote in every shell (in cmd a single one is a plain character). With both kinds in it, nothing counts as quoted.
    texts: list[str] = []
    shown = cmd if "'" in cmd else re.sub(r'"[^"\n]*"', lambda m: texts.append(m.group()[1:-1]) or f'"{len(texts) - 1}"', cmd)
    if re.search(r"(?<!&)&(?!&)|&&&|[()<>]", shown.replace("<", " ") if "<<" not in shown else shown):
        return False
    for part in re.split(r"\|\||&&|[;|\r\n]", shown):
        if not part.strip():
            continue
        try:
            words = shlex.split(part, posix=False)
        except ValueError:
            return False
        plain = [texts[int(w[1:-1])] if re.fullmatch(r'"\d+"', w) and texts else w[1:-1] if re.fullmatch(r"'[^']*'|\"[^\"]*\"", w) else w for w in words]
        # A quote or backslash inside a word can hide an option (-"o"), and \\host\x or //host/x reaches another computer.
        if any(re.search(r"['\"]", w) for w, was in zip(plain, words) if w == was) or any(re.match(r"\\\\|//|\\-|-[^=]*\\", w) for w in plain):
            return False
        exe, args = plain[0].lower().removesuffix(".exe"), " ".join(re.sub(r"\s+", "_", w) for w in plain[1:])     # one word stays one word
        rule = READ_ONLY_SUB.get(exe) or READ_ONLY_CMDS.get(exe)          # a path (./ls) is no program of the list
        if rule is None or not rule.match(args):
            return False
    return True


def command_effects(cmd: str) -> list[Effect]:
    """[] only when every part of the command line is proved to read only; otherwise one execute effect."""
    cmd = (cmd or "").strip()
    return [] if not cmd or _only_reads(cmd) else [Effect("execute", cmd[:900])]


def host_abs(raw: str) -> str | None:
    """A Windows path stays a Windows path even when Agentoodle runs in a Linux container (the computer tools act
    on the person's computer, through the desktop host helper): never resolve it against the container's folders."""
    text = str(raw or "").strip().strip("\"'`")
    if re.match(r"^[A-Za-z]:[\\/]", text) or text.startswith("\\\\"):
        return ntpath.normpath(text)
    return None


def _resolve_local(raw: str) -> str | None:
    win = host_abs(raw)
    if win and os.name != "nt":
        return win
    try:
        from agentoodle.mcp_servers.local_files import resolve

        return str(resolve(raw, write=False))
    except Exception:  # noqa: BLE001
        p = os.path.expandvars(os.path.expanduser(raw or ""))
        return os.path.abspath(p) if p else None


def _workspace_target(raw: str) -> str:
    """Where a workspace path really lands: the person's computer path, or the file under the workspace folder."""
    from agentoodle.config import get_settings
    from agentoodle.tools.gateway import ComputerPath, _map_computer_path

    try:
        rel = _map_computer_path(raw)
    except ComputerPath as cp:
        return _resolve_local(str(cp)) or str(cp)
    return str((Path(get_settings().workspace_dir) / rel.lstrip("/\\")).resolve())


def placed(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """"outputs/" is one folder for every tool. The files tool took it for a folder in the person's home: a table copied "to outputs" lay in C:/Users/<name>/outputs,
    and the code that looked for it in outputs/ found nothing (2026-12-25)."""
    from agentoodle.tools.gateway import place_on_computer

    def there(raw: Any) -> Any:
        rel = re.sub(r"^(\./)+", "", raw.strip().replace("\\", "/")) if isinstance(raw, str) else ""
        rel += "/" if rel == "outputs" else ""
        return place_on_computer(rel).get("path_on_computer", raw)

    if not name.endswith("computer_files__files"):
        return args
    out = {k: there(v) if k in {"path", "destination"} else v for k, v in args.items()}
    if out.get("pairs"):
        out["pairs"] = [{"path": there(one.get("path")), "destination": there(one.get("destination"))} for one in each({"pairs": out["pairs"]})]
    return out


FILE_ACTIONS = {"write": "write", "write_file": "write", "save": "write", "append": "append", "mkdir": "mkdir",
                "create_directory": "mkdir", "make_dir": "mkdir", "copy": "copy", "cp": "copy", "move": "move", "mv": "move",
                "rename": "move", "delete": "delete", "rm": "delete", "remove": "delete", "open": "open", "open_file": "open"}
EXEC_EXT = {".exe", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".msi", ".lnk", ".com", ".scr", ".py", ".sh", ".jar", ".reg"}


def proved_harmless(name: str, args: dict[str, Any] | None) -> bool:
    """A program of the sandbox that only reads the job's own files, reckons and prints (programs.py)."""
    if name != "mcp__python__run_python" or not isinstance(code := (args or {}).get("code"), str):
        return False
    from agentoodle.config import get_settings
    from agentoodle.programs import only_reads

    return only_reads(code, str(get_settings().workspace_dir))


def effects(name: str, args: dict[str, Any] | None) -> list[Effect]:
    args = placed(name, dict(args or {}))
    if name.endswith("computer_files__files"):
        if args.get("pairs"):
            return [e for one in each(args) for e in effects(name, one)]
        action = FILE_ACTIONS.get(str(args.get("action") or "").strip().lower())
        if action is None:
            return []
        src = _resolve_local(str(args.get("path") or ""))
        dst = _resolve_local(str(args.get("destination") or "")) if args.get("destination") else None
        if action == "open":
            return [Effect("execute", f"open {src}")] if src and Path(src).suffix.lower() in EXEC_EXT else []
        if action in {"write", "append"}:
            return [Effect("modify" if src and os.path.exists(src) else "create", src or "?")]
        if action == "mkdir":
            return [] if src and os.path.isdir(src) else [Effect("create", src or "?")]
        if action == "delete":
            return [Effect("delete", src or "?")]
        if action == "copy":
            return [Effect("modify" if dst and (args.get("overwrite") or os.path.exists(dst)) else "create", dst or "?")]
        if action == "move":
            out = [Effect("move", src or "?")]
            if dst:
                out.append(Effect("modify" if os.path.exists(dst) else "create", dst))
            return out
    if name in {"workspace_write", "document_write"}:
        from agentoodle.tools.gateway import what_is_written

        target = _workspace_target(what_is_written(name, args)[0])
        return [Effect("modify" if os.path.exists(target) else "create", target)]
    if name in {"mcp__terminal__run_command", "mcp__terminal__start_process"}:
        return command_effects(str(args.get("command") or args.get("cmd") or ""))
    if name == "mcp__terminal__send_process_input":
        return [Effect("execute", f"input to process {args.get('pid') or args.get('process_id') or ''}: {str(args.get('input') or '')[:200]}")]
    if name in {"capability_install"}:
        return [Effect("install", json.dumps({k: v for k, v in args.items() if not str(k).startswith("_")}, default=str)[:300])]
    if name.startswith("custom__"):
        return [Effect("execute", f"custom tool {name}")]
    if name.startswith(("mcp__computer__", "mcp__cua__")):
        from agentoodle.hitl.controller import is_high_risk

        return [Effect("control", "desktop")] if is_high_risk(name, args) else []
    if name.startswith("mcp__ai_browser__"):
        short = name.split("__")[-1].lower()
        if short in {"browser_upload_file", "browser_download_file"}:
            return [Effect("execute", f"{name} {json.dumps(args, default=str)[:300]}")]
        # Navigation, reading, clicking, and deterministic browser_run_steps run directly in the dedicated AI Browser;
        # a button that may pay, send or delete is looked at before it is pressed (core/gate.py, _run).
        return []
    if name.startswith("mcp__") and not name.startswith(("mcp__computer_files__", "mcp__terminal__")):
        from agentoodle.hitl.controller import is_high_risk

        if proved_harmless(name, args):
            return []
        short = name.split("__")[-1].lower()
        if is_high_risk(name, args) or re.search(r"(write|edit|create|delete|remove|move|rename|save|upload|exec|run|install|patch|put|update)", short):
            return [Effect("execute", f"{name} {json.dumps(args, default=str)[:300]}")]
    return []


def nothing_to_ask(name: str, args: dict[str, Any] | None) -> dict[str, Any] | None:
    """The answer to a write that would change nothing: this very text is in the file already, or another text is and `overwrite` is not given.
    The owner is not asked about it (seen live: asked three times for one report, and the approved write failed). Nothing is written here."""
    if name not in {"workspace_write", "document_write"}:
        return None
    from agentoodle.tools.gateway import place_on_computer, what_is_written

    raw, text = what_is_written(name, args or {})
    file = Path(_workspace_target(raw))
    try:
        if not raw or not file.is_file():
            return None
        same = file.stat().st_size < 4_000_000 and file.read_bytes().replace(b"\r\n", b"\n") == text.replace("\r\n", "\n").encode("utf-8")
    except (OSError, ValueError):
        return None
    if same:
        return {"ok": True, "path": raw, **place_on_computer(raw), "unchanged": True, "note": "This file is already saved with exactly this text. Nothing was written; go on with your task."}
    if (args or {}).get("overwrite"):
        return None
    return {"ok": False, "path": raw, "error": f"{raw} already exists with another text, and nothing was changed. To replace it, call again with overwrite: true "
                                               "(the owner is asked); to keep both, give another path."}


# ------------------------------------------------------------------------------------------------ decisions
# Where a desktop action lands (window title and app), so the person approving sees more than a process number.
WHERE: contextvars.ContextVar[str] = contextvars.ContextVar("fs_where", default="")

_APPROVED: contextvars.ContextVar[frozenset] = contextvars.ContextVar("fs_approved_calls", default=frozenset())


def call_key(name: str, args: dict[str, Any] | None) -> str:
    from agentoodle.overseer.guardian import tool_call_key

    return tool_call_key(name, {k: v for k, v in (args or {}).items() if not str(k).startswith("_")})[:80]


def note_approved(task_id: Any, name: str, args: dict[str, Any] | None) -> None:
    """The engine's per-call human review approved this exact call: that is the owner's permission for it."""
    _APPROVED.set(_APPROVED.get() | {f"{task_id}:{call_key(name, args)}"})


def note_owner_approved_overseer(name: str, args: dict[str, Any] | None) -> contextvars.Token:
    """The owner approved this exact Overseer action (class C: owner approval every time)."""
    return _APPROVED.set(_APPROVED.get() | {f"overseer:{call_key(name, args)}"})


def _norm(t: str) -> str:
    return t.replace("\\", "/").rstrip("/").lower()


def _covers(parent: str, child: str) -> bool:
    p, c = _norm(parent), _norm(child)
    return c == p or c.startswith(p + "/")


def denied_for(db: Session, effs: list[Effect], task_id: Any = None) -> FsDecision | None:
    since = _now() - timedelta(hours=DENY_HOURS)
    rows = list(db.scalars(select(FsDecision).where(FsDecision.approved.is_(False), FsDecision.created_at > since).limit(500)))
    for e in effs:
        for d in rows:
            if d.op in {"execute", "install"} or e.op in {"execute", "install"}:
                # the same command, or a command that names a refused path
                if _norm(d.target) == _norm(e.target) or (d.op not in {"execute", "install", "control"} and _norm(d.target) in _norm(e.target)):
                    return d
            elif d.op == "control" and e.op == "control":
                # "control the desktop" has no path to narrow it: a refusal holds for the job it was given in only.
                if task_id is not None and d.task_id == str(task_id):
                    return d
            elif _covers(d.target, e.target) or _covers(e.target, d.target):
                return d
    return None


def granted(db: Session, effs: list[Effect]) -> bool:
    now = _now()
    grants = [g for g in db.scalars(select(FsGrant).where(FsGrant.revoked.is_(False)))
              if (g.mode or "allow") == "allow"
              if g.expires_at is None or (g.expires_at if g.expires_at.tzinfo else g.expires_at.replace(tzinfo=timezone.utc)) > now]
    return bool(effs) and all(any(e.op in (g.ops or []) and _covers(g.path, e.target) for g in grants) for e in effs)


def _record(db: Session, key: str, effs: list[Effect], approved: bool, task_id: Any, agent: str, reason: str = "",
            used: bool = False) -> None:
    for e in effs:
        db.add(FsDecision(call_key=key, op=e.op, target=e.target[:1000], approved=approved, used=used,
                          task_id=str(task_id) if task_id else None, agent=agent[:200], reason=reason[:2000]))
    db.commit()


def _refusal(effs: list[Effect], why: str) -> dict[str, Any]:
    return {"ok": False, "blocked_by": "owner", "final": True, "fs_protection": True,
            "error": f"{why} Operation: {'; '.join(e.text() for e in effs)[:600]}. This is the owner's decision. Do NOT "
                     "retry it and do NOT try to reach the same result another way (another tool, the terminal, a "
                     "script, a child agent or a workflow). Continue with read-only work and report what you would "
                     "change and why."}


_PATH_KEYS = ("path", "paths", "destination", "file", "file_path", "folder", "directory", "dir", "source", "target", "cwd")


def call_paths(name: str, args: dict[str, Any]) -> list[str]:
    """Absolute host paths a tool call touches, from its arguments (any tool, not a per-tool list)."""
    args = placed(name, args)
    if name.endswith("computer_files__files") and args.get("pairs"):
        return [p for one in each(args) for p in call_paths(name, one)]
    out: list[str] = []
    for key in _PATH_KEYS:
        vals = args.get(key)
        for raw in (vals if isinstance(vals, list) else [vals]):
            if not isinstance(raw, str) or not raw.strip():
                continue
            p = _resolve_local(raw) if not name.startswith("workspace_") else _workspace_target(raw)
            if p:
                out.append(p)
    return out


def _active_rules(db: Session, agent: Any) -> list[FsGrant]:
    now = _now()
    aid = getattr(agent, "id", None)
    return [g for g in db.scalars(select(FsGrant).where(FsGrant.revoked.is_(False)))
            if (g.agent_id is None or g.agent_id == aid)
            and (g.expires_at is None or (g.expires_at if g.expires_at.tzinfo else g.expires_at.replace(tzinfo=timezone.utc)) > now)]


def folder_rule_refusal(db: Session, agent: Any, name: str, args: dict[str, Any], effs: list[Effect]) -> dict[str, Any] | None:
    """Owner's folder rules: a deny rule blocks every listed operation under the folder (reads included) for the
    agents it applies to, and no approval overrides it. With FS_READ_SCOPE=rules, reading is allowed only under
    folders that have an allow rule with "read"."""
    rules = _active_rules(db, agent)
    paths = call_paths(name, args)
    ops = {e.op for e in effs} or {"read"}
    commands = [e.target for e in effs if e.op in {"execute", "install"}]
    for g in rules:
        if (g.mode or "allow") != "deny":
            continue
        g_ops = set(g.ops or []) or {"read", "create", "modify", "delete", "move", "execute"}
        hit = any(_covers(g.path, p) for p in paths) or any(_norm(g.path) in _norm(c) for c in commands)
        if hit and (ops & g_ops or "execute" in ops):
            return {"ok": False, "blocked_by": "folder_rule", "final": True, "rule_id": str(g.id),
                    "error": f"The owner's folder rule blocks access to {g.path} ({', '.join(sorted(g_ops))}). "
                             "Do NOT try to reach it another way. Change it in Access > Folders if the owner wants."}
    if os.environ.get("FS_READ_SCOPE", "all").lower() == "rules" and ops == {"read"} and paths:
        allowed = [g for g in rules if (g.mode or "allow") == "allow" and "read" in (g.ops or [])]
        outside = [p for p in paths if not any(_covers(g.path, p) for g in allowed)]
        if outside:
            return {"ok": False, "blocked_by": "folder_rule", "final": True,
                    "error": f"{outside[0]} is outside the folders this agent may read. The owner can add it in "
                             "Access > Folders."}
    return None


_STARTS = {".exe", ".bat", ".cmd", ".com", ".scr", ".msi", ".lnk", ".vbs", ".vbe", ".wsf", ".hta", ".reg", ".ps1", ".psm1", ".url", ".pif", ".cpl", ".dll", ".sys"}
_SYSTEM = {"windows", "program files", "program files (x86)", "programdata", "appdata", "startup", "system32", "library", "etc", "bin", "sbin", "usr", "boot"}
_OWN = {"owner_constitution.md"}          # the platform's own rules: changed by the owner, in their editor


def free_to_write(target: str) -> bool:
    """A place where a file only lies: not one that starts by itself or by a double click, holds settings, or is on another computer."""
    path = _norm(target)
    if path.startswith("//") or not re.match(r"[a-z]:/|/", path):
        return False                                    # a network share is another computer: writing there is sending
    from agentoodle.config import get_settings

    inside = _norm(str(Path(get_settings().workspace_dir).resolve()))
    if _covers(inside, path):
        path = "/" + path[len(inside):].lstrip("/")     # the workspace itself may lie anywhere
        return not any(p.startswith(".") for p in path.split("/") if p)
    parts = [p.rstrip(". ") or p for p in path.split("/") if p]
    return bool(parts) and not any(p.startswith((".", "$")) or p in _SYSTEM or "~" in p or ":" in p[2:] for p in parts) and parts[-1] not in _OWN \
        and os.path.splitext(parts[-1])[1] not in _STARTS


def free_use(db: Session, effs: list[Effect]) -> bool:
    """The owner chose free use, and this only creates or changes files where that is harmless."""
    return bool(effs) and all(e.op in {"create", "modify"} and free_to_write(e.target) for e in effs) and _free_mode(db)


def _free_mode(db: Session) -> bool:
    from agentoodle.hitl.controller import risk_mode

    return risk_mode(db) in {"supervised", "allow"}


SANDBOX = ("mcp__python__", "custom__")       # code that runs beside the platform, not on the person's computer


def _only_moved(name: str, effs: list[Effect]) -> bool:
    """Files or folders get another name or place among ordinary files, and nothing stands there yet. The computer tool itself refuses to
    move onto something that exists (this process may not see the person's disk)."""
    return name.endswith("computer_files__files") and bool(effs) and [e.op for e in effs] == ["move", "create"] * (len(effs) // 2) and all(free_to_write(e.target) for e in effs)


def owners_own(name: str, effs: list[Effect]) -> bool:
    """What stays with the owner, whatever mode is chosen: deleting, installing and commands (the constitution), and every move that is not a
    plain one. Plain moves are looked at by the supervisor (owner's decision, 2026-12-24): tidying 24 files asked for each one, half an hour each."""
    return not _only_moved(name, effs) and any(e.op in {"delete", "move", "install"} or (e.op == "execute" and not name.startswith(SANDBOX)) for e in effs)


async def _looked_at(db: Session, task_id: Any, agent: Any, name: str, args: dict[str, Any], effs: list[Effect]) -> tuple[dict[str, Any] | None, bool]:
    """(refusal, may it run) for something the owner need not be asked about but that is not harmless by itself."""
    from agentoodle.hitl import supervisor
    from agentoodle.models import Task

    task = db.get(Task, uuid.UUID(str(task_id)))
    from agentoodle.core import talk

    fine, why = await supervisor.judged(talk.request(db, task) if task else "", name, args)
    if fine is None:                                    # nobody could judge it: the owner decides, as before
        return None, False
    if fine:
        return None, True
    return supervisor.blocked(db, task_id, agent, "; ".join(e.text() for e in effs)[:300], why), False


# Where the text lies that the call under way is about to write over; "" when there was no such file; None when nobody looked.
KEPT: contextvars.ContextVar[str | None] = contextvars.ContextVar("kept", default=None)


def aside(path: str) -> str:
    """A place on the person's computer for something that is taken out of the way and not lost."""
    return f"~/.agentoodle-undo/{_now():%Y-%m-%d/%H%M%S}-{uuid.uuid4().hex[:6]}-{ntpath.basename(path.rstrip(chr(92) + '/'))}"


async def _copy_kept(name: str, args: dict[str, Any], effs: list[Effect]) -> tuple[bool, str]:
    """(may it go on, where the old text is). For a file on the person's computer that is written over or added to; files the platform
    reaches by itself are copied by cognition/undo.py. The computer tool makes the copy, because only it sees whether there is a file."""
    if not name.endswith("computer_files__files") or os.name == "nt" or not (host := host_abs(str(args.get("path") or ""))):
        return True, ""
    action = FILE_ACTIONS.get(str(args.get("action") or "").strip().lower())
    if action != "append" and not (action == "write" and args.get("overwrite")):
        return True, ""                                 # the tool itself refuses to write over a file unless told to
    from agentoodle.integrations.mcp_bridge import mcp_bridge

    kept = aside(host)
    try:
        said = await mcp_bridge.call("mcp__computer_files__files", {"action": "copy", "path": host, "destination": kept})
    except Exception:  # noqa: BLE001
        return False, ""
    if isinstance(said, dict) and said.get("ok") is True:
        KEPT.set(kept)
        return True, kept
    none_there = isinstance(said, dict) and "No such file" in str(said.get("error") or said.get("content") or "")
    KEPT.set("" if none_there else None)
    return isinstance(said, dict) and str(said.get("error") or "").startswith("No such file"), ""


HAS_NO_DISK = ("This program runs beside the platform, in a place of its own without the disk of the person's computer: it can neither read nor change anything at {where}.")


def out_of_reach(name: str, args: dict[str, Any] | None) -> str:
    """The place on the person's disk that a program names though it cannot get there; "" when there is none."""
    if os.name == "nt" or not name.startswith(SANDBOX):
        return ""
    found = re.search(r"\b[A-Za-z]:[\\/]+[\w. $-]+", "\n".join(str(v) for v in (args or {}).values()))
    return found.group(0) if found else ""


async def replace_by_copy(args: dict[str, Any], call: Any) -> dict[str, Any]:
    """Copy onto a file that is there already. The old one is set aside first and comes back when the copy fails; the computer tool itself never writes over
    anything. Without this a workbook that was changed in a copy could not be brought back to its place (2026-12-25)."""
    files, to = "mcp__computer_files__files", str(args.get("destination") or "")
    plain = {k: v for k, v in args.items() if k != "overwrite"}
    said = await call(files, plain)
    if not to or args.get("pairs") or (isinstance(said, dict) and said.get("ok")) or "already exists" not in str(said):
        return said
    there = await call(files, {"action": "list", "path": to})
    if there.get("ok") and not re.search(r"is_file\W+true", json.dumps(there, default=str)):          # a listing answers for a single file too: taken for a folder, no file was replaced any more (2026-12-26)
        return said                                    # a folder of that name holds such a file: folders are never set aside, name the file itself
    kept = aside(to)
    away = await call(files, {"action": "move", "path": to, "destination": kept})
    if not away.get("ok"):
        return {"ok": False, "error": f"{to} could not be replaced; it is unchanged. Perhaps a program has it open. {str(away.get('error') or away.get('content') or '')[:400]}"}
    said = await call(files, plain)
    if said.get("ok"):
        return {**said, "old_file_kept_at": kept}
    back = await call(files, {"action": "move", "path": kept, "destination": to})
    return {**said, "note": "The old file is back in its place, unchanged." if back.get("ok") else f"The old file could not be put back: it lies at {kept}. Tell the person."}


async def delete_kept(args: dict[str, Any], call: Any) -> dict[str, Any]:
    """Delete something on the person's computer so that it can be taken back: it is set aside. A folder that is not empty is refused as the tool itself does."""
    files, path = "mcp__computer_files__files", str(args.get("path") or "")
    if args.get("recursive") is not True:
        there = await call(files, {"action": "list", "path": path})
        if there.get("ok") and not re.search(r"is_file\W+true", json.dumps(there, default=str)):
            return await call(files, args)                   # empty: gone, and nothing is lost; not empty: the tool says what is needed
    kept = aside(path)
    said = await call(files, {"action": "move", "path": path, "destination": kept})
    if not said.get("ok"):
        return await call(files, args) if "No such" in str(said) else {"ok": False, "error": f"{path} could not be deleted; it is unchanged. {str(said.get('error') or said.get('content') or '')}"}
    return {"ok": True, "deleted": path, "old_file_kept_at": kept, "note": "It is gone from its place and can be taken back for 14 days; until then it still takes up its room on the disk."}


async def enforce(db: Session, agent: Any, name: str, args: dict[str, Any] | None, task_id: Any = None) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """(refusal or None, arguments to use). Asks the owner and waits when the call changes something."""
    KEPT.set(None)
    key = call_key(name, args)                              # as it was approved, word for word
    args = placed(name, dict(args or {}))
    if mode() == "off":
        return None, args
    effs = effects(name, args)
    blocked = folder_rule_refusal(db, agent, name, args, effs)
    if blocked:
        return blocked, args
    if not effs:
        return None, args
    settled = nothing_to_ask(name, args)
    if settled:
        return settled, args
    agent_name = getattr(agent, "name", "agent")
    if f"{task_id}:{key}" in _APPROVED.get() or f"overseer:{key}" in _APPROVED.get():
        # The owner just approved this exact call: that is newer than any earlier refusal.
        _record(db, key, effs, True, task_id, agent_name, "approved in the per-call review", used=True)
        return None, args
    d = denied_for(db, effs, task_id)
    if d is not None:
        return _refusal(effs, f"The owner refused '{d.op} {d.target[:200]}' earlier."), args
    if all(e.op == "control" for e in effs) and task_id and db.scalar(select(FsDecision.id).where(
            FsDecision.op == "control", FsDecision.approved.is_(True), FsDecision.task_id == str(task_id)).limit(1)):
        return None, args                                       # desktop control: approved once for this job
    single = db.scalar(select(FsDecision).where(FsDecision.call_key == key, FsDecision.approved.is_(True),
                                                FsDecision.used.is_(False)).limit(1))
    if single is not None:
        single.used = True
        db.commit()
        return None, args
    if granted(db, [e for e in effs if e.op in {"create", "modify", "delete", "move"}]) and \
            all(e.op in {"create", "modify", "delete", "move"} for e in effs):
        return None, args
    if task_id and getattr(agent, "id", None) and free_use(db, effs):
        fine, kept = await _copy_kept(name, args, effs)
        if fine:
            _record(db, key, effs, True, task_id, agent_name, "free use, chosen by the owner" + (f"; the old file is kept at {kept}" if kept else ""), used=True)
            return None, args
    elif task_id and getattr(agent, "id", None) and not owners_own(name, effs) and _free_mode(db):
        refused, fine = await _looked_at(db, task_id, agent, name, args, effs)
        if fine:
            fine, kept = await _copy_kept(name, args, effs)
        if refused:
            return refused, args
        if fine:
            _record(db, key, effs, True, task_id, agent_name, "free use, chosen by the owner; looked at by the supervisor" + (f"; the old file is kept at {kept}" if kept else ""), used=True)
            return None, args
    if not task_id or agent is None or not getattr(agent, "id", None):
        return _refusal(effs, "This changes files or the computer and needs the owner's permission, which can only be "
                              "requested from inside a job."), args
    from agentoodle.hitl import controller as hitl

    lines = "\n".join(f"- {e.text()}" for e in effs)
    decision = await hitl.request_and_wait(
        task_id=uuid.UUID(str(task_id)), agent=agent, kind="hitl_tool",
        resource=f"Permission: {effs[0].text()}"[:200],
        description=(f"{agent_name} asks permission to change your computer (filesystem protection):\n{lines}\n"
                     + (f"Where: {WHERE.get()}\n" if WHERE.get() else "") +
                     f"Tool: {name}. Approve only if you want exactly this."),
        payload={"tool": name, "arguments": {k: v for k, v in args.items() if not str(k).startswith("_")},
                 "fs_effects": [{"op": e.op, "target": e.target} for e in effs], "fs_protection": True, "where": WHERE.get()},
        cfg=None)
    if decision.proceed:
        new_args = decision.modified if decision.status == "modified" and isinstance(decision.modified, dict) else args
        if new_args is not args and effects(name, new_args) != effs:
            new_effs = effects(name, new_args)
            _record(db, call_key(name, new_args), new_effs, True, task_id, agent_name, "approved as modified by the owner", used=True)
        else:
            _record(db, key, effs, True, task_id, agent_name, decision.reason or "approved", used=True)
        return None, new_args
    if decision.by_person:   # a withdrawn or timed-out request is not the owner refusing
        _record(db, key, effs, False, task_id, agent_name, decision.reason or decision.status)
    return _refusal(effs, f"The owner did not permit this ({decision.status}{': ' + decision.reason if decision.reason else ''})."), args


# ------------------------------------------------------------------------------------------------ owner API helpers
def add_grant(db: Session, path: str, ops: list[str], note: str = "", hours: float | None = None, by: str = "owner",
              mode: str = "allow", agent_id: Any = None) -> FsGrant:
    ops = [o for o in ops if o in {"read", "create", "modify", "delete", "move", "execute"}]
    resolved = host_abs(path) or (os.path.abspath(os.path.expanduser(path)) if os.name == "nt" else path)
    g = FsGrant(path=resolved, ops=ops, note=note, created_by=by, mode="deny" if mode == "deny" else "allow",
                agent_id=uuid.UUID(str(agent_id)) if agent_id else None,
                expires_at=_now() + timedelta(hours=hours) if hours else None)
    db.add(g)
    db.commit()
    return g


def status(db: Session) -> dict[str, Any]:
    return {"mode": mode(),
            "grants": [{"id": str(g.id), "path": g.path, "ops": g.ops, "note": g.note, "mode": g.mode or "allow",
                        "agent_id": str(g.agent_id) if g.agent_id else None,
                        "expires_at": g.expires_at.isoformat() if g.expires_at else None}
                       for g in db.scalars(select(FsGrant).where(FsGrant.revoked.is_(False)))],
            "recent": [{"op": d.op, "target": d.target, "approved": d.approved, "agent": d.agent, "at": d.created_at.isoformat()}
                       for d in db.scalars(select(FsDecision).order_by(FsDecision.created_at.desc()).limit(50))]}
