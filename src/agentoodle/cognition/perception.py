"""Phase 1 — perception of the person's workspace: folders, files, code and git, incrementally and cheaply.

A scan compares each file's size and modification time with the last scan (FileState) and reads only what changed;
a changed file is hashed, and a new hash is indexed by an indexer for its modality. Results become episodes and
graph facts (project contains file, file defines symbol, file imports module, commit touched project, ...).
No language model runs here; images and recordings are marked for the vision/transcription pass in consolidation.

Watched folders: COGNITION_WATCH_PATHS (separated by ';' or ',') plus folders added through the API.
"""
from __future__ import annotations

import logging
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.cognition import memory as mem
from agentoodle.cognition.fsscan import (MANIFESTS, MAX_READ, MODALITY, PROJECT_MARKERS, SECRET_NAMES, SKIP_DIRS,  # noqa: F401
                                         find_routes, index_code, index_file, index_python, modality, parse_manifest)
from agentoodle.cognition import fsscan

logger = logging.getLogger("agentoodle.cognition")
from agentoodle.cognition.models import Cursor, FileState, utcnow


def roots(db: Session) -> list[str]:
    env = [p.strip() for p in re.split(r"[;,]", os.environ.get("COGNITION_WATCH_PATHS", "")) if p.strip()]
    row = db.get(Cursor, "watch.roots")
    extra = list((row.data or {}).get("roots") or []) if row else []
    return [r for r in outermost(list(dict.fromkeys(env + extra))) if os.path.isdir(r) or _helper_for(r) is not None]


def outermost(paths: list[str]) -> list[str]:
    """Watched folders without nesting: a folder inside another watched folder is already covered by it."""
    keys = {mem.norm_key("directory", p): str(p) for p in paths if str(p).strip()}
    return [p for k, p in keys.items() if not any(k != o and k.startswith(o + "/") for o in keys)]


def _helper_for(root: str):
    """The desktop host helper, for a folder this process cannot see (Agentoodle in a container, folder on the
    person's computer). None when the folder is local or no helper is configured."""
    if os.path.isdir(root):
        return None
    from agentoodle.cognition.histories import remote

    return remote()


def set_roots(db: Session, paths: list[str]) -> list[str]:
    row = db.get(Cursor, "watch.roots") or Cursor(name="watch.roots", position="", data={})
    row.data = {"roots": outermost(paths)}
    db.add(row)
    db.flush()
    return roots(db)


def _mounted(folder: str, mounts: str) -> str | None:
    """Where on the person's computer a folder of this container lies, as Docker tells it."""
    for line in mounts.splitlines():
        about, _, kind = line.partition(" - ")
        fields, source = about.split(" "), kind.split(" ")
        if len(fields) > 4 and fields[4] == folder and len(source) > 1:
            drive = re.match(r"([A-Za-z]:)(?:\\134)?$", source[1])                # Windows: the drive stands in the source, with \134 for the backslash
            return (drive.group(1) if drive else "") + fields[3].replace("\\040", " ")
    return None


@lru_cache(maxsize=1)
def _own_places() -> tuple[str, ...]:
    """The folder in which Agentoodle keeps its own results and records, by every name it has. What it writes there while it works is not news about the person's
    work: 5,298 of 6,649 file changes noted in two days were its own, and one of them was investigated for nine minutes (2026-12-27)."""
    from agentoodle.config import get_settings

    data = get_settings().workspace_dir.resolve().parent / "data"
    places = [str(data)]
    try:
        with open("/proc/self/mountinfo", encoding="utf-8") as f:
            places.append(_mounted(data.as_posix(), f.read()) or "")
    except OSError:                          # not in a container: the first name is the only one
        pass
    return tuple(mem.norm_key("directory", p) + "/" for p in places if p)


def _own(path: str) -> bool:
    return mem.norm_key("file", path).startswith(_own_places())


# ------------------------------------------------------------------------------------------------------ scanning
def scan(db: Session, root: str, max_index: int = 300, budget_seconds: float = 20.0) -> dict[str, int]:
    """One incremental pass over a folder. Indexes at most `max_index` changed files (the rest next time).
    The file-system work runs where the files are (here, or on the person's computer through the helper)."""
    rows = {fs.path: fs for fs in db.scalars(select(FileState).where(FileState.root == str(root)))}
    known = {k: [fs.size, fs.mtime, fs.content_hash, bool(fs.deleted)] for k, fs in rows.items()}
    helper = _helper_for(root)
    if helper is not None:
        res = helper.fs("scan", {"root": root, "known": known, "max_index": max_index, "budget": budget_seconds},
                        timeout=budget_seconds + 180)
    else:
        res = fsscan.plan(root, known, max_index=max_index, budget_seconds=budget_seconds)
    for t in res.get("touched") or []:
        fs = rows.get(t["path"])
        if fs is not None:
            fs.mtime, fs.size = t["mtime"], t["size"]
    for rec in res.get("changes") or []:
        if _own(rec["path"]):
            _seen(db, root, rec, rows.get(rec["path"]))
        else:
            _apply(db, root, rec, rows.get(rec["path"]))
    for path in res.get("left") or []:
        if path in rows:
            db.delete(rows[path])
    for d in res.get("deleted") or []:
        fs = rows.get(d["path"])
        if fs is None:
            continue
        fs.deleted = True
        if _own(d["path"]):
            continue
        f_ent = mem.entity(db, "file", d["path"], d["name"])
        ep = mem.record(db, "workspace", "file.deleted", f"Deleted {d['path']}", {"path": d["path"]}, entities=[f_ent],
                        severity=2, chash=mem.content_hash("del", d["path"], fs.content_hash))
        mem.assert_fact(db, f_ent, "exists", value=False, source="perception", episode=ep)
        mem.close_all(db, f_ent)                     # its symbols, dependencies, containment end now
        _mark_dirty(db, d["parent"], d["project"])
    db.flush()
    return {"seen": res.get("seen", 0), "indexed": len(res.get("changes") or []), "deleted": len(res.get("deleted") or []),
            "skipped": res.get("skipped", 0), "more": int(res.get("more") or 0), "via": "host helper" if helper else "local"}


def _apply(db: Session, root: str, rec: dict[str, Any], fs: FileState | None) -> None:
    """Write one described file into memory: episode, containment, symbols, APIs, dependencies, packages."""
    path, mod, info = rec["path"], rec["mod"], rec["info"]
    project = mem.entity(db, "project", rec["project"], rec["project_name"])
    f_ent = mem.entity(db, "file", path, rec["name"], {"modality": mod, "rel": rec["rel"]})
    created = rec.get("created", fs is None or fs.deleted)
    summary = f"{'New' if created else 'Changed'} {mod} file {rec['name']} in {rec['project_name']}: {info['summary']}"[:900]
    ep = mem.record(db, "workspace", "file.created" if created else "file.changed", summary,
                    {"path": path, "modality": mod, "todos": info["todos"], "problems": info["problems"],
                     "needs": info["needs"], "size": rec["size"]},
                    entities=[f_ent, project], severity=3 if info["problems"] else 1, chash=mem.content_hash("file", path, rec["digest"]))
    parent_ent = project                    # containment: project CONTAINS directory CONTAINS ... CONTAINS file
    for key, name in rec.get("chain") or []:
        d_ent = mem.entity(db, "directory", key, name, touch=False)
        mem.assert_fact(db, parent_ent, mem.CONTAINS, d_ent, source="perception", functional=False)
        parent_ent = d_ent
    mem.assert_fact(db, parent_ent, mem.CONTAINS, f_ent, source="perception", episode=ep, functional=False)
    mem.assert_fact(db, f_ent, "exists", value=True, source="perception", episode=ep)
    mem.assert_fact(db, f_ent, "summary", value=info["summary"][:400], source="perception", episode=ep)
    mem.assert_fact(db, f_ent, "todo_count", value=info["todos"], source="perception", episode=ep)
    mem.assert_fact(db, f_ent, "problems", value=info["problems"], source="perception", episode=ep)
    if info.get("lines"):
        mem.assert_fact(db, f_ent, "lines", value=info["lines"], source="perception", episode=ep)
    if rec.get("readme_intro") is not None:
        mem.assert_fact(db, project, "readme_intro", value=rec["readme_intro"][:800], source="perception", episode=ep)
    inner = []                              # what the file contains and depends on NOW (old relations closed, history kept)
    for sym in info["symbols"][:150]:
        kind = sym.get("kind") if sym.get("kind") in {"class", "function", "interface", "struct", "enum", "trait"} else "symbol"
        kind = "function" if kind == "symbol" and sym.get("kind") in {"func", "fn", "def"} else kind
        inner.append(mem.entity(db, kind, f"{path}::{sym['name']}", sym["name"],
                                {"line": sym.get("line"), "file": path, "doc": sym.get("doc", "")}, touch=False))
    for r in info.get("routes") or []:
        inner.append(mem.entity(db, "api", f"{path}::{r['method']} {r['path']}", f"{r['method']} {r['path']}",
                                {"line": r["line"], "file": path}, touch=False))
    mem.replace_relations(db, f_ent, mem.CONTAINS, inner, source="perception", episode=ep)
    deps = [mem.entity(db, d["kind"], d["key"], d["name"], touch=False) for d in rec.get("deps") or []]
    mem.replace_relations(db, f_ent, mem.DEPENDS_ON, deps, source="perception", episode=ep)
    if info.get("packages") is not None:
        manifest = rec["name"].lower()
        pkgs = [mem.entity(db, "package", f"{p['eco']}:{p['name']}", p["name"], {"ecosystem": p["eco"]}, touch=False)
                for p in info["packages"]]
        mem.replace_relations(db, project, mem.DEPENDS_ON, pkgs, source=f"manifest:{manifest}", episode=ep)
        for p, e in zip(info["packages"], pkgs):
            if p.get("version"):
                mem.assert_fact(db, e, f"version_in_{rec['project_name']}"[:80], value=p["version"], source=f"manifest:{manifest}")
    _mark_dirty(db, rec["parent"], rec["project"])
    _seen(db, root, rec, fs)


def _seen(db: Session, root: str, rec: dict[str, Any], fs: FileState | None) -> None:
    """Remember that this state of the file has been looked at, so it is not looked at again."""
    path = rec["path"]
    if fs is None:
        fs = db.get(FileState, path)         # already known through another watched folder that contains this one
    if fs is None:
        fs = FileState(path=path, root=str(root))
        db.add(fs)
    fs.size, fs.mtime, fs.content_hash, fs.modality = rec["size"], rec["mtime"], rec["digest"], rec["mod"]
    fs.summary, fs.indexed_at, fs.deleted = rec["info"]["summary"][:2000], utcnow(), False


def _mark_dirty(db: Session, directory: Path, project: Path | None) -> None:
    """Remember which folders changed, so their summaries (L1) and the project's (L0) are refreshed."""
    row = db.get(Cursor, "repo.dirty") or Cursor(name="repo.dirty", position="", data={})
    data = dict(row.data or {})
    dirs = set(data.get("dirs") or [])
    dirs.add(str(directory))
    data["dirs"] = sorted(dirs)[-5000:]
    if project is not None:
        data["projects"] = sorted(set(data.get("projects") or []) | {str(project)})[-500:]
    row.data = data
    db.add(row)
    db.flush()                       # sessions do not autoflush: make the row visible to the next lookup


def scan_git(db: Session, root: str, limit: int = 20) -> int:
    """Recent commits and uncommitted work of every git repository directly under (or at) the root."""
    helper = _helper_for(root)
    repos = helper.fs("git", {"root": root, "limit": limit}, timeout=120)["repos"] if helper else fsscan.git_info(root, limit)
    n = 0
    for info in repos:
        repo, log, dirty = info["repo"], info["log"], info["dirty"]
        from datetime import datetime, timezone

        project = mem.entity(db, "project", repo, info["name"])
        for i, line in enumerate(log.splitlines()):
            parts = line.split("\x1f")
            if len(parts) != 4:
                continue
            sha, author, at, subject = parts
            ep = mem.record(db, "workspace", "git.commit", f"{info['name']}: {subject[:200]} ({author})",
                            {"sha": sha, "author": author, "repo": repo}, entities=[project],
                            chash=mem.content_hash("commit", sha), ts=datetime.fromtimestamp(int(at), tz=timezone.utc))
            if i == 0:   # the newest commit is the project's last commit
                mem.assert_fact(db, project, "last_commit", value={"sha": sha[:12], "subject": subject[:200], "at": int(at)},
                                source="git", episode=ep)
            n += 1
        mem.assert_fact(db, project, "uncommitted_changes", value=dirty, source="git")
    db.flush()
    return n


def perceive(db: Session, max_index: int = 300) -> dict[str, Any]:
    """Scan every watched folder once (the kernel calls this on its perception cadence)."""
    from agentoodle.cognition import vitals

    report: dict[str, Any] = {}
    watched = roots(db)
    db.commit()
    for r in watched:
        try:
            c = scan(db, r, max_index=max_index)
            c["commits"] = scan_git(db, r)
            vitals.worked(db, f"watching {r}")
            db.commit()
            report[r] = c
        except Exception as exc:  # noqa: BLE001 - one folder that cannot be read never stops the others
            db.rollback()
            logger.warning("watching %s failed: %s", r, str(exc)[:300])
            report[r] = {"error": str(exc)[:200]}
            vitals.failed(db, f"watching {r}", getattr(exc, "orig", None) or exc)
            db.commit()
    return report
