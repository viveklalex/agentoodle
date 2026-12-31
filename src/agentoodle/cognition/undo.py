"""Phase 4 — undo: before a tool changes a file, a copy is kept, so autonomous work can be reversed.

The tool gateway calls `before_tool` for every file-changing call (computer files: write, append, move, delete, copy
onto an existing file; workspace_write, document_write). A snapshot records the file's previous bytes (or that it did not exist).
`restore` puts it back — and first snapshots the current state, so a restore can itself be undone.
Snapshots live in COGNITION_SNAPSHOT_DIR (default: <workspace>/.agentoodle-snapshots) and are pruned after 14 days.
"""
from __future__ import annotations

import os
import shutil
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.cognition.models import Snapshot, Undo, utcnow

MAX_BYTES = 50_000_000
CHANGING = {"write", "write_file", "save", "append", "move", "mv", "rename", "delete", "rm", "remove", "copy", "cp"}


def store_dir() -> Path:
    from agentoodle.config import get_settings

    d = Path(os.environ.get("COGNITION_SNAPSHOT_DIR") or (Path(get_settings().workspace_dir) / ".agentoodle-snapshots"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def snapshot(db: Session, path: str | Path, reason: str = "", task_id: str | None = None) -> Snapshot | None:
    p = Path(path)
    if p.is_dir():
        return None                                   # folders are not copied (they can be large); files are
    stored = None
    if p.exists():
        if p.stat().st_size > MAX_BYTES:
            return None
        target = store_dir() / f"{uuid.uuid4().hex}{p.suffix}"
        shutil.copy2(p, target)
        stored = str(target)
    s = Snapshot(path=str(p), stored_at=stored, reason=reason[:300], task_id=str(task_id) if task_id else None)
    db.add(s)
    db.flush()
    return s


def restore(db: Session, snapshot_id: uuid.UUID) -> dict[str, Any]:
    s = db.get(Snapshot, snapshot_id)
    if s is None:
        return {"ok": False, "error": "unknown snapshot"}
    current = snapshot(db, s.path, reason=f"before restoring snapshot {s.id}")
    p = Path(s.path)
    if s.stored_at:
        p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(s.stored_at, p)
    elif p.exists():
        p.unlink()                                    # it did not exist before the change
    s.restored = True
    return {"ok": True, "path": s.path, "undo_of_restore": str(current.id) if current else None}


def _local(raw: str, write: bool = True) -> Path | None:
    """The real path the computer-files tool would touch (its own resolver, so mapped folders match)."""
    try:
        from agentoodle.mcp_servers.local_files import resolve

        return resolve(raw, write=write)
    except Exception:  # noqa: BLE001 — outside the allowed scope the tool itself refuses; nothing to snapshot
        return None


def before_tool(_caller_db: Session | None, name: str, args: dict[str, Any], task_id=None) -> list[str]:
    """Snapshot what a file-changing tool call is about to change. Returns the snapshot ids (never raises).
    Uses its own session: the caller's transaction is never committed or rolled back from here."""
    from agentoodle.db import PlatformSession

    with PlatformSession() as db:
        return _before_tool(db, name, args, task_id)


def _before_tool(db: Session, name: str, args: dict[str, Any], task_id=None) -> list[str]:
    ids: list[str] = []
    try:
        targets: list[Path] = []
        if name.endswith("computer_files__files") and args.get("pairs"):
            from agentoodle.mcp_servers.local_files import each

            return [i for one in each(args) for i in _before_tool(db, name, one, task_id)]
        if name.endswith("computer_files__files"):
            action = str(args.get("action") or "").lower()
            if action not in CHANGING:
                return []
            from agentoodle.fsguard import host_abs

            if os.name != "nt" and (host_abs(str(args.get("path") or "")) or host_abs(str(args.get("destination") or ""))):
                return []                                         # the disk of the person's computer is not here: `after_files` notes how it is taken back. Until 2026-12-26 it was
            src = _local(str(args.get("path") or ""))             # written down 500 times that no such file had been there, and taking it back would have done nothing
            if src is not None and action not in {"copy", "cp"}:
                targets.append(src)                               # write/append/delete/move change the source
            dest = args.get("destination")
            if dest and action in {"move", "mv", "rename", "copy", "cp"}:
                d = _local(str(dest))
                if d is not None:
                    targets.append(d)                             # overwriting a destination is a change too
        elif name in {"workspace_write", "document_write"}:
            from agentoodle.config import get_settings
            from agentoodle.tools.gateway import ComputerPath, _map_computer_path, what_is_written

            try:
                rel = _map_computer_path(what_is_written(name, args)[0])
            except ComputerPath:                                   # it goes to the disk of the person's computer
                return []
            if rel and not Path(rel).is_absolute():
                targets.append(Path(get_settings().workspace_dir) / rel)
        for t in targets:
            s = snapshot(db, t, reason=f"before {name} {args.get('action') or ''}".strip(), task_id=str(task_id) if task_id else None)
            if s is not None:
                ids.append(str(s.id))
        db.commit()
    except Exception:  # noqa: BLE001 — undo is a safety net; it must never block the action itself
        db.rollback()
    return ids


def before_code(name: str, args: dict[str, Any], task_id=None) -> tuple[list[str], list[str]] | None:
    """(files a program names that are there now and of which a copy is kept, those that could not be copied); None for a tool that runs no program. Every other way of
    writing a file could be undone; a program's could not, so the guard had to fear the worst of a program that saved the very table it was asked for (2026-12-25)."""
    from agentoodle import folders
    from agentoodle.config import get_settings
    from agentoodle.db import PlatformSession
    from agentoodle.fsguard import SANDBOX

    if not name.startswith(SANDBOX):
        return None
    root, said = Path(get_settings().workspace_dir), "\n".join(str(v) for v in args.values())
    there = [p for p in (*root.glob("*"), *folders.files(root / "outputs")) if p.name in said and p.is_file()]
    kept, not_kept = [], []
    with PlatformSession() as db:
        for p in there:
            rel = p.relative_to(root).as_posix()
            try:
                last = db.scalar(select(Snapshot).where(Snapshot.path == str(p), Snapshot.stored_at.is_not(None)).order_by(Snapshot.created_at.desc()).limit(1))
                old = Path(last.stored_at) if last else None
                same = old is not None and old.exists() and (old.stat().st_size, int(old.stat().st_mtime)) == (p.stat().st_size, int(p.stat().st_mtime))
                got = last if same else snapshot(db, p, reason=f"before {name}", task_id=task_id)
                (kept if got is not None and got.stored_at else not_kept).append(rel)
                db.commit()
            except Exception:  # noqa: BLE001 - what could not be copied is said to be so
                db.rollback()
                not_kept.append(rel)
    return kept, not_kept


# ------------------------------------------------------------------------------------------------ what a job changed, and back again
FILES = "mcp__computer_files__files"


def _opened(result: Any) -> dict[str, Any]:
    import json

    content = result.get("content") if isinstance(result, dict) else None
    text = content[0] if isinstance(content, list) and content else content
    try:
        inside = json.loads(text) if isinstance(text, str) else {}
    except ValueError:
        inside = {}
    return {**(result if isinstance(result, dict) else {}), **(inside if isinstance(inside, dict) else {})}


def _note(task_id: Any, rows: list[tuple[str, str, dict[str, Any]]]) -> None:
    from agentoodle.db import PlatformSession

    if not rows or not task_id:
        return
    with PlatformSession() as db:
        db.add_all(Undo(task_id=str(task_id), did=did, path=path, how=how) for did, path, how in rows)
        db.commit()


def after_files(args: dict[str, Any], result: Any, kept: str | None, snapshots: list[str], task_id: Any) -> None:
    """Write down how a call of the files tool that went through is taken back."""
    from agentoodle.fsguard import aside, host_abs

    told, action = _opened(result), str(args.get("action") or "write").lower()
    pairs = told.get("files") if isinstance(told.get("files"), list) else [{"from": told.get("from"), "to": told.get("to")}] if told.get("from") else []
    rows: list[tuple[str, str, dict[str, Any]]] = []
    if action not in CHANGING or not (told.get("ok") or pairs):
        return
    if snapshots:                                                  # files that lie here: the copy knows whether there was one
        from agentoodle.db import PlatformSession

        with PlatformSession() as db:
            for s in (db.get(Snapshot, uuid.UUID(i)) for i in snapshots):
                if s is not None:
                    rows.append(("changed" if s.stored_at else "made", s.path, {"snapshot": str(s.id)}))
    elif action in {"move", "mv", "rename"}:
        rows = [("moved", str(p.get("to")), {"call": {"action": "move", "path": p.get("to"), "destination": p.get("from")}, "from": p.get("from")}) for p in pairs]
    elif action in {"copy", "cp"}:
        old = told.get("old_file_kept_at")
        rows = [("changed", str(p.get("to")), {"call": {"action": "copy", "path": old, "destination": p.get("to"), "overwrite": True}}) if old else
                ("made", str(p.get("to")), {"call": {"action": "move", "path": p.get("to"), "destination": aside(str(p.get("to")))}}) for p in pairs]
    elif action in {"delete", "rm", "remove"}:
        old = told.get("old_file_kept_at")
        rows = [("deleted", str(told.get("deleted") or args.get("path")), {"call": {"action": "move", "path": old, "destination": args.get("path")}} if old else {})]
    else:                                                          # written or added to
        path = str(told.get("path") or args.get("path"))
        if not host_abs(path) and os.name != "nt":
            return
        over = kept is None and (action == "append" or bool(args.get("overwrite")))          # perhaps there was one, and nobody kept it
        rows = [("changed", path, {"call": {"action": "copy", "path": kept, "destination": path, "overwrite": True}} if kept else {}) if kept or over else
                ("made", path, {"call": {"action": "move", "path": path, "destination": aside(path)}})]
    _note(task_id, rows)


def files_there() -> set[str]:
    """The files a program can reach, by their names in the workspace, before it runs."""
    from agentoodle import folders
    from agentoodle.config import get_settings

    root = Path(get_settings().workspace_dir)
    return {p.relative_to(root).as_posix() for p in (*root.glob("*"), *folders.files(root / "outputs")) if p.is_file()}


def after_code(there: set[str], result: Any, task_id: Any) -> None:
    """The same for a program: what it made is set aside, what it wrote over comes back from the copy that was kept before it ran."""
    from agentoodle.config import get_settings
    from agentoodle.db import PlatformSession

    root, rows = Path(get_settings().workspace_dir), []
    changed = [str(c).replace("\\", "/") for c in _opened(result).get("files_changed") or []]
    with PlatformSession() as db:
        for c in changed:
            if "/_work/" in f"/{c}":                               # copies beside the program: what became of them is noted where they are put back
                continue
            path = root / c
            if c not in there:
                rows.append(("made", str(path), {"aside": str(path)}))
                continue
            s = db.scalar(select(Snapshot).where(Snapshot.path == str(path), Snapshot.stored_at.is_not(None)).order_by(Snapshot.created_at.desc()).limit(1))
            rows.append(("changed", str(path), {"snapshot": str(s.id)} if s is not None else {}))
    _note(task_id, rows)


def shown_path(path: str) -> str:
    """The name the person knows the place by."""
    from agentoodle.agents.fundamentals import their_folder
    from agentoodle.config import get_settings

    ours = (Path(get_settings().workspace_dir) / "outputs").as_posix()
    plain = path.replace("\\", "/")
    return their_folder().replace("\\", "/").rstrip("/") + plain[len(ours):] if plain.startswith(ours + "/") else path


def changes_of(db: Session, task_id: Any) -> list[dict[str, Any]]:
    rows = db.scalars(select(Undo).where(Undo.task_id == str(task_id)).order_by(Undo.id))
    return [{"id": r.id, "did": r.did, "path": shown_path(r.path), "from": shown_path(str(r.how.get("from") or "")), "can_undo": bool(r.how) and r.undone_at is None,
             "undone": r.undone_at is not None} for r in rows]


async def take_back(db: Session, task_id: Any, only: list[int] | None = None) -> dict[str, Any]:
    """Take back what a job did to files, the last thing first. Nothing is thrown away: what stands there now is set aside before the earlier version comes back."""
    from agentoodle import fsguard
    from agentoodle.integrations.mcp_bridge import mcp_bridge
    from agentoodle.turns import off_loop

    done, failed = [], []
    for r in list(db.scalars(select(Undo).where(Undo.task_id == str(task_id), Undo.undone_at.is_(None)).order_by(Undo.id.desc()))):
        if only is not None and r.id not in only:
            continue
        name = shown_path(r.path)
        try:
            if call := r.how.get("call"):
                said = _opened(await (fsguard.replace_by_copy(call, mcp_bridge.call) if call.get("overwrite") else mcp_bridge.call(FILES, call)))
            elif r.how.get("snapshot"):
                said = restore(db, uuid.UUID(r.how["snapshot"]))
            elif r.how.get("aside"):
                said = await off_loop(_set_aside, r.how["aside"])
            else:
                said = {"error": "No earlier version was kept."}
        except Exception as exc:  # noqa: BLE001 - the others can still be taken back
            said = {"error": str(exc) or type(exc).__name__}
        if said.get("ok"):
            r.undone_at = utcnow()
            done.append(name)
        else:
            failed.append({"path": name, "why": str(said.get("error") or said.get("content") or "It did not work.")})
        db.commit()
    return {"ok": not failed, "undone": done, "failed": failed}


def _set_aside(path: str) -> dict[str, Any]:
    p = Path(path)
    if not p.exists():
        return {"ok": False, "error": "It is not there any more."}
    shutil.move(str(p), str(store_dir() / f"{uuid.uuid4().hex}{p.suffix}"))
    return {"ok": True}


async def forget_deleted(db: Session, days: int = 14) -> int:
    """What the person had deleted lay aside for two weeks; now it really goes. Only that: earlier versions of files that were changed stay."""
    from agentoodle.integrations.mcp_bridge import mcp_bridge

    n = 0
    for r in list(db.scalars(select(Undo).where(Undo.did == "deleted", Undo.undone_at.is_(None), Undo.created_at < utcnow() - timedelta(days=days)))):
        place = str(((r.how or {}).get("call") or {}).get("path") or "")
        if place.startswith("~/.agentoodle-undo/") and ".." not in place:
            said = _opened(await mcp_bridge.call(FILES, {"action": "delete", "path": place, "recursive": True}))
            if not said.get("ok") and "No such" not in str(said):
                continue
            r.how, n = {}, n + 1
            db.commit()
    return n


def recent(db: Session, limit: int = 50, task_id: str | None = None) -> list[dict[str, Any]]:
    stmt = select(Snapshot).order_by(Snapshot.created_at.desc()).limit(limit)
    if task_id:
        stmt = stmt.where(Snapshot.task_id == task_id)
    return [{"id": str(s.id), "path": s.path, "existed": bool(s.stored_at), "reason": s.reason, "task_id": s.task_id,
             "restored": s.restored, "created_at": s.created_at.isoformat()} for s in db.scalars(stmt)]


def prune(db: Session, days: int = 14) -> int:
    n = 0
    for s in db.scalars(select(Snapshot).where(Snapshot.created_at < utcnow() - timedelta(days=days))):
        if s.stored_at:
            try:
                os.remove(s.stored_at)
            except OSError:
                pass
        for r in db.scalars(select(Undo).where(Undo.undone_at.is_(None), Undo.how["snapshot"].as_string() == str(s.id))):
            r.how = {}                                             # the receipt no longer offers a way back that is gone
        db.delete(s)
        n += 1
    return n
