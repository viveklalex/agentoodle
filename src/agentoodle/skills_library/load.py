"""Read the SKILL.md library and seed it into the skills table (every install, every start)."""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

LIBRARY = Path(__file__).resolve().parent / "library"
CREATED_BY = "agentoodle-library"


def _list(value: str) -> list[str]:
    value = value.strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    return [v.strip() for v in value.split(",") if v.strip()]


def parse(text: str) -> dict[str, Any]:
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n(.*)$", text.strip(), re.S)
    if not m:
        raise ValueError("SKILL.md has no front matter")
    meta: dict[str, Any] = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    for k in ("capabilities", "preferred_tools", "fallback_tools", "triggers"):
        meta[k] = _list(meta.get(k, ""))
    meta["body"] = m.group(2).strip()
    return meta


@lru_cache(maxsize=1)
def library() -> dict[str, dict[str, Any]]:
    """name -> parsed skill, from every library/**/SKILL.md."""
    out: dict[str, dict[str, Any]] = {}
    for path in sorted(LIBRARY.rglob("SKILL.md")):
        try:
            s = parse(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        s["path"] = str(path.relative_to(LIBRARY))
        out[s["name"]] = s
    return out


def seed_library(db: Session) -> dict[str, int]:
    """Add new library skills and refresh changed ones. Skills the person made (custom/imported) are never touched."""
    from agentoodle.models import Skill

    existing = {s.name: s for s in db.scalars(select(Skill))}
    added = updated = 0
    for name, s in library().items():
        fields = dict(title=s.get("title") or name, description=s.get("description") or "", instructions=s["body"],
                      recommended_tools=s["preferred_tools"])
        row = existing.get(name)
        if row is None:
            db.add(Skill(name=name, source="builtin", created_by=CREATED_BY, **fields))
            added += 1
        elif row.created_by in (CREATED_BY, "agentoodle") and row.source == "builtin" and (row.created_by != CREATED_BY or row.instructions != fields["instructions"] or row.title != fields["title"]
                                               or (row.recommended_tools or []) != fields["recommended_tools"]):
            for k, v in fields.items():
                setattr(row, k, v)
            row.created_by = CREATED_BY     # a starter skill of the same name is upgraded to the fuller library version
            updated += 1
    db.commit()
    return {"added": added, "updated": updated, "total": len(library())}
