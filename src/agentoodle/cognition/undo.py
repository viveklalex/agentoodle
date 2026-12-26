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

from agentoodle.cognition.models import Snapshot, utcnow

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
    from agentoodle.db import SessionLocal

    with SessionLocal() as db:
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
            src = _local(str(args.get("path") or ""))
            if src is not None and action not in {"copy", "cp"}:
                targets.append(src)                               # write/append/delete/move change the source
            dest = args.get("destination")
            if dest and action in {"move", "mv", "rename", "copy", "cp"}:
                d = _local(str(dest))
                if d is not None:
                    targets.append(d)                             # overwriting a destination is a change too
        elif name in {"workspace_write", "document_write"}:
            from agentoodle.config import get_settings
            from agentoodle.tools.gateway import what_is_written

            rel = what_is_written(name, args)[0]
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
    from agentoodle.db import SessionLocal
    from agentoodle.fsguard import SANDBOX

    if not name.startswith(SANDBOX):
        return None
    root, said = Path(get_settings().workspace_dir), "\n".join(str(v) for v in args.values())
    there = [p for p in (*root.glob("*"), *folders.files(root / "outputs")) if p.name in said and p.is_file()]
    kept, not_kept = [], []
    with SessionLocal() as db:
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
        db.delete(s)
        n += 1
    return n
