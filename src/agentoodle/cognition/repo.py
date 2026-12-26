"""Repository intelligence: hierarchical understanding of every project the core watches.

L2  file      what it is, what it defines, what it exposes, what it depends on
L1  folder    what the module is for: its files, key classes, endpoints, which other modules it uses
L0  project   purpose, languages, entry points, modules, dependencies, endpoints, tests/CI, latest work
Structural summaries come from the graph (no model) and are refreshed only for folders whose files changed
(perception marks them dirty), so knowledge follows the code incrementally. Within the background budget the model
adds a narrative (purpose, architecture, risks) on top of the structural L0. Every summary is a fact, so earlier
versions stay in history. Architecture signals (module dependency cycles, oversized files) become episodes that
attention and the investigation system act on.
"""
from __future__ import annotations

import json
import os
from collections import Counter
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.cognition import memory as mem
from agentoodle.cognition.models import Cursor, Entity, Fact
from agentoodle.timeutil import aware

ENTRY_NAMES = {"main.py", "__main__.py", "app.py", "manage.py", "server.py", "cli.py", "wsgi.py", "asgi.py",
               "index.js", "index.ts", "main.ts", "main.js", "server.js", "server.ts", "main.go", "main.rs", "program.cs"}
LARGE_LINES, LARGE_DEFS = 1500, 60


BUILT_FROM = (mem.CONTAINS, mem.DEPENDS_ON, "summary", "problems", "lines")      # what a summary reads; none of it is written while summaries are made
_HELD = "repo.held"


class _Held:
    """The structure of one project, read level by level and kept while its summaries are made. Fetched piece by piece it took tens of thousands of
    queries for every round in which a file had changed (42,577 for entities alone, 2026-12-26)."""

    def __init__(self, db: Session, root: Entity) -> None:
        self.facts: dict[Any, dict[str, list[Any]]] = {}
        self.things: dict[Any, Entity] = {root.id: root}
        level = [root.id]
        while level:
            for i in range(0, len(level), 1000):
                part = level[i:i + 1000]
                for s in part:
                    self.facts[s] = {}
                for f in db.execute(select(Fact.subject_id, Fact.predicate, Fact.object_id, Fact.value).where(
                        Fact.subject_id.in_(part), Fact.predicate.in_(BUILT_FROM), Fact.valid_to.is_(None)).order_by(Fact.recorded_at)):
                    self.facts[f.subject_id].setdefault(f.predicate, []).append(f)
            new = {f.object_id for s in level for p in (mem.CONTAINS, mem.DEPENDS_ON) for f in self.facts[s].get(p, []) if f.object_id} - set(self.things)
            self.things.update(mem.near(db, new))
            # Only what is inside goes on: a file that is used from elsewhere has a project of its own.
            level = [i for i in {f.object_id for s in level for f in self.facts[s].get(mem.CONTAINS, []) if f.object_id}
                     if i in self.things and i not in self.facts and self.things[i].kind in {"file", "directory"}]


def _current(db: Session, subj: Entity, predicate: str) -> list[Any]:
    held = db.info.get(_HELD)
    if held is not None and predicate in BUILT_FROM and subj.id in held.facts:
        return held.facts[subj.id].get(predicate, [])
    return list(db.scalars(select(Fact).where(Fact.subject_id == subj.id, Fact.predicate == predicate,
                                              Fact.valid_to.is_(None))))


def _value(db: Session, subj: Entity, predicate: str, default: Any = None) -> Any:
    f = _current(db, subj, predicate)
    return f[-1].value if f else default


def _objects(db: Session, subj: Entity, predicate: str) -> list[Entity]:
    out = []
    held = db.info.get(_HELD)
    for f in _current(db, subj, predicate):
        if f.object_id:
            e = (held.things.get(f.object_id) if held is not None else None) or db.get(Entity, f.object_id)
            if e is not None and not e.merged_into:
                out.append(e)
    return out


def _lookup(db: Session, kind: str, key: str) -> Entity | None:
    return db.scalar(select(Entity).where(Entity.kind == kind, Entity.key == mem.norm_key(kind, key)))


def project_of(db: Session, directory: Path) -> Entity | None:
    for p in [directory, *directory.parents]:
        e = _lookup(db, "project", str(p))
        if e is not None:
            return e
    return None


# ---------------------------------------------------------------------------------------------------------- L2
def l2(db: Session, f: Entity) -> str:
    inner = _objects(db, f, mem.CONTAINS)
    classes = [e.name for e in inner if e.kind in {"class", "interface", "struct", "enum", "trait"}]
    funcs = [e.name for e in inner if e.kind == "function"]
    apis = [e.name for e in inner if e.kind == "api"]
    deps = _objects(db, f, mem.DEPENDS_ON)
    internal = [e.name for e in deps if e.kind == "file"]
    external = [e.name for e in deps if e.kind != "file"]
    parts = [f"{(f.attrs or {}).get('rel') or f.name}: {_value(db, f, 'summary', '') or ''}".strip()]
    if classes:
        parts.append("classes " + ", ".join(classes[:12]))
    if funcs:
        parts.append(f"{len(funcs)} functions (" + ", ".join(funcs[:10]) + ")")
    if apis:
        parts.append("endpoints " + ", ".join(apis[:10]))
    if internal:
        parts.append("uses project files " + ", ".join(internal[:8]))
    if external:
        parts.append("depends on " + ", ".join(sorted(set(external))[:10]))
    probs = _value(db, f, "problems") or []
    if probs:
        parts.append("problems: " + "; ".join(map(str, probs))[:200])
    return ". ".join(parts)[:1200]


# ---------------------------------------------------------------------------------------------------------- L1
def _files_under(db: Session, container: Entity, depth: int = 0) -> list[Entity]:
    files = []
    for e in _objects(db, container, mem.CONTAINS):
        if e.kind == "file":
            files.append(e)
        elif e.kind == "directory" and depth < 12:
            files += _files_under(db, e, depth + 1)
    return files


def _dir_of(file: Entity) -> str:
    return str(Path(file.key).parent)


def l1(db: Session, d: Entity) -> tuple[str, dict[str, Any]]:
    direct = [e for e in _objects(db, d, mem.CONTAINS) if e.kind == "file"]
    subdirs = [e for e in _objects(db, d, mem.CONTAINS) if e.kind == "directory"]
    all_files = _files_under(db, d)
    exts = Counter(Path(f.key).suffix or "(none)" for f in all_files)
    classes, apis, ext_deps, int_dirs = [], [], Counter(), Counter()
    mine = mem.norm_key("directory", d.key)
    for f in direct:
        for e in _objects(db, f, mem.CONTAINS):
            if e.kind == "class":
                classes.append(e.name)
            elif e.kind == "api":
                apis.append(e.name)
        for dep in _objects(db, f, mem.DEPENDS_ON):
            if dep.kind == "file":
                other = _dir_of(dep)
                if other != mine:
                    int_dirs[other] += 1
            else:
                ext_deps[dep.name] += 1
    text = (f"{d.name}/: {len(direct)} files here, {len(all_files)} in total ("
            + ", ".join(f"{n} {x}" for x, n in exts.most_common(4)) + ")")
    if subdirs:
        text += ". Sub-modules: " + ", ".join(s.name for s in subdirs[:12])
    if classes:
        text += ". Key classes: " + ", ".join(classes[:12])
    if apis:
        text += f". Endpoints ({len(apis)}): " + ", ".join(apis[:8])
    if int_dirs:
        text += ". Uses modules: " + ", ".join(Path(k).name for k, _ in int_dirs.most_common(6))
    if ext_deps:
        text += ". External: " + ", ".join(k for k, _ in ext_deps.most_common(8))
    heads = [l2(db, f).split(". ")[0] for f in direct[:6]]
    if heads:
        text += ". Files: " + " | ".join(heads)
    return text[:2000], {"uses_dirs": list(int_dirs), "files": len(all_files)}


# ---------------------------------------------------------------------------------------------------------- L0
def _readme_intro(project_dir: str) -> str:
    from agentoodle.cognition.fsscan import readme_intro

    return readme_intro(project_dir)


def l0(db: Session, project: Entity) -> str:
    files = _files_under(db, project)
    exts = Counter(Path(f.key).suffix for f in files if Path(f.key).suffix)
    top = [e for e in _objects(db, project, mem.CONTAINS) if e.kind == "directory"]
    entries = [f.attrs.get("rel") or f.name for f in files if f.name.lower() in ENTRY_NAMES][:8]
    pkgs = [e for e in _objects(db, project, mem.DEPENDS_ON) if e.kind == "package"]
    api_ents = [e for f in files for e in _objects(db, f, mem.CONTAINS) if e.kind == "api"]
    apis = len(api_ents)
    tests = sum(1 for f in files if "test" in f.name.lower())
    intro = str(_value(db, project, "readme_intro", "") or "") or (_readme_intro(project.key) if os.path.isdir(project.key) else "")
    parts = [f"Project {project.name}"]
    if intro:
        parts.append(intro)
    parts.append(f"{len(files)} files; languages: " + ", ".join(f"{x} ({n})" for x, n in exts.most_common(5)))
    if entries:
        parts.append("entry points: " + ", ".join(entries))
    if top:
        parts.append("modules: " + "; ".join(f"{d.name} — {str(_value(db, d, 'summary_l1', '') or '')[:120]}" for d in top[:10]))
    if pkgs:
        parts.append(f"{len(pkgs)} declared dependencies (" + ", ".join(p.name for p in pkgs[:15]) + ")")
    if apis:
        parts.append(f"{apis} HTTP endpoints (" + ", ".join(e.name for e in api_ents[:12]) + ")")
    parts.append(f"{tests} test files" if tests else "no test files found")
    lc = _value(db, project, "last_commit")
    if isinstance(lc, dict):
        parts.append(f"last commit: {lc.get('subject')}")
    dirty = _value(db, project, "uncommitted_changes")
    if dirty:
        parts.append(f"{dirty} uncommitted changes")
    return ". ".join(parts)[:4000]


# ---------------------------------------------------------------------------------------------------------- signals
def signals(db: Session, project: Entity) -> list[dict[str, Any]]:
    out = []
    uses: dict[str, set[str]] = {}
    for d in [e for e in db.scalars(select(Entity).where(Entity.kind == "directory", Entity.key.like(project.key + "/%")))]:
        meta = (d.attrs or {}).get("l1_meta") or {}
        uses[mem.norm_key("directory", d.key)] = {mem.norm_key("directory", u) for u in meta.get("uses_dirs") or []}
    for a, targets in uses.items():
        for b in targets:
            if a < b and a in uses.get(b, set()):
                out.append({"signal": "dependency_cycle", "between": [a, b]})
    for f in _files_under(db, project):
        lines = _value(db, f, "lines") or 0
        defs = sum(1 for e in _objects(db, f, mem.CONTAINS) if e.kind in {"function", "class"})
        if lines > LARGE_LINES or defs > LARGE_DEFS:
            out.append({"signal": "large_file", "file": f.key, "lines": lines, "definitions": defs})
    return out[:30]


# ---------------------------------------------------------------------------------------------------------- refresh
def refresh(db: Session, max_dirs: int = 60) -> dict[str, int]:
    """Recompute structural summaries for changed folders, their parents and their projects."""
    try:
        return _refresh(db, max_dirs)
    finally:
        db.info.pop(_HELD, None)


def _hold(db: Session, proj: Entity) -> None:
    held = db.info.get(_HELD)
    if held is None or proj.id not in held.facts:
        db.info[_HELD] = _Held(db, proj)


def _refresh(db: Session, max_dirs: int) -> dict[str, int]:
    row = db.get(Cursor, "repo.dirty")
    if row is None:
        return {"dirs": 0, "projects": 0}
    data = dict(row.data or {})
    dirs = list(data.get("dirs") or [])
    take, rest = dirs[:max_dirs], dirs[max_dirs:]
    projects = set(data.get("projects") or [])
    done_dirs, made = 0, set()
    for dpath in take:
        p = Path(dpath)
        proj = project_of(db, p)
        if proj is None:
            continue
        projects.add(proj.key)
        _hold(db, proj)
        # the folder and every parent up to the project
        for cur in [p, *p.parents]:
            if mem.norm_key("directory", str(cur)) == proj.key:
                break
            d = _lookup(db, "directory", str(cur))
            if d is None:
                continue
            if d.id in made:                                  # a parent of several changed folders is written once
                continue
            made.add(d.id)
            for f in [e for e in _objects(db, d, mem.CONTAINS) if e.kind == "file"]:
                mem.assert_fact(db, f, "summary_l2", value=l2(db, f), source="repo.structure")
            text, meta = l1(db, d)
            d.attrs = {**(d.attrs or {}), "l1_meta": meta}
            mem.assert_fact(db, d, "summary_l1", value=text, source="repo.structure")
            done_dirs += 1
        if p == Path(proj.key) or mem.norm_key("directory", str(p)) == proj.key:
            for f in [e for e in _objects(db, proj, mem.CONTAINS) if e.kind == "file"]:
                mem.assert_fact(db, f, "summary_l2", value=l2(db, f), source="repo.structure")
    n_proj = 0
    for key in sorted(projects):
        proj = _lookup(db, "project", key)
        if proj is None:
            continue
        _hold(db, proj)
        mem.assert_fact(db, proj, "summary_l0", value=l0(db, proj), source="repo.structure")
        for sig in signals(db, proj):
            what = (f"Modules depend on each other in a cycle: {Path(sig['between'][0]).name} <-> {Path(sig['between'][1]).name}"
                    if sig["signal"] == "dependency_cycle" else
                    f"Very large file {Path(sig['file']).name}: {sig['lines']} lines, {sig['definitions']} definitions")
            mem.record(db, "repo", "repo.signal", f"{proj.name}: {what}", {**sig, "project": proj.key, "problems": [what]},
                       entities=[proj], severity=2, chash=mem.content_hash("signal", proj.key, sig))
        n_proj += 1
    data["dirs"], data["projects"] = rest, []
    row.data = data
    db.flush()
    return {"dirs": done_dirs, "projects": n_proj}


NARRATE = """You are reading the structural summary of a software project the person works on. Explain it for an
engineer who has never seen it. Reply JSON only: {"purpose": "...", "architecture": "how the parts fit together",
"key_components": ["..."], "risks": ["specific weaknesses visible in the structure"], "open_questions": ["..."]}
Use only what the summary shows; say "unknown" rather than guessing."""


_NARRATIVE = {"type": "object", "additionalProperties": False, "required": ["purpose", "architecture", "key_components", "risks", "open_questions"], "properties": {
    "purpose": {"type": "string"}, "architecture": {"type": "string"},
    **{k: {"type": "array", "maxItems": 6, "items": {"type": "string"}} for k in ("key_components", "risks", "open_questions")}}}


async def narrate(db: Session, chat, limit: int = 1) -> int:
    """Model narrative (purpose, architecture, risks) for projects whose structural L0 is newer than their narrative; the latest changed first."""
    due = []
    for proj in db.scalars(select(Entity).where(Entity.kind == "project", Entity.merged_into.is_(None))):
        s0, nar = _current(db, proj, "summary_l0"), _current(db, proj, "narrative_l0")
        if s0 and not (nar and nar[-1].valid_from >= s0[-1].valid_from):
            due.append((aware(s0[-1].valid_from), proj, str(s0[-1].value)[:6000]))
    done = 0
    for _, proj, shown in sorted(due, key=lambda x: x[0], reverse=True)[:limit]:
        try:
            r = await chat([{"role": "system", "content": NARRATE}, {"role": "user", "content": shown}], _NARRATIVE)
            data = json.loads(r.get("content") or "{}")
        except Exception:  # noqa: BLE001 - next round again
            continue
        if data.get("purpose") and data.get("architecture"):
            mem.assert_fact(db, proj, "narrative_l0", value=data, source="repo.model", confidence=0.7)
            done += 1
    return done


def summary(db: Session, path: str) -> dict[str, Any]:
    """The hierarchy for a project, folder or file path."""
    for kind in ("project", "directory", "file"):
        e = _lookup(db, kind, path)
        if e is None:
            continue
        out: dict[str, Any] = {"kind": kind, "name": e.name, "path": e.key}
        if kind == "project":
            out["L0"] = _value(db, e, "summary_l0")
            out["narrative"] = _value(db, e, "narrative_l0")
            out["modules"] = [{"name": d.name, "L1": _value(db, d, "summary_l1")}
                              for d in _objects(db, e, mem.CONTAINS) if d.kind == "directory"]
        elif kind == "directory":
            out["L1"] = _value(db, e, "summary_l1")
            out["files"] = [{"name": f.name, "L2": _value(db, f, "summary_l2")}
                            for f in _objects(db, e, mem.CONTAINS) if f.kind == "file"]
        else:
            out["L2"] = _value(db, e, "summary_l2") or l2(db, e)
        return out
    return {}
