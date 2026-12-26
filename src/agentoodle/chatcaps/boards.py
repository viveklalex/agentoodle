"""AI Boards changed and removed by talking about them. Deleting is asked back once: a deleted board cannot be brought back."""
from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select



async def change_board(db, app, prompt: str, platform_data: bool = False) -> dict[str, Any]:
    """One change to a board, kept as a new version. Used by the chat and by the Boards page."""
    from agentoodle.api.routes.apps import _serialize
    from agentoodle.apps.generator import app_generator
    from agentoodle.models import AppVersion, DataSource
    from agentoodle.services.audit import record_audit

    sources = list(db.scalars(select(DataSource).where(DataSource.id.in_([UUID(x) for x in app.source_ids or []]), DataSource.status == "active")))
    if platform_data and not any(x.kind == "platform" for x in sources):
        from agentoodle.apps.service import platform_source

        sources.append(platform_source(db))
    from agentoodle.apps import meaning

    meant = await meaning.check(db, prompt, sources)
    before = {w["id"]: w for w in (app.app_spec or {}).get("widgets") or []}
    spec = await app_generator.update(prompt + meaning.told(meant, prompt), app, sources, db=db)
    spec["storage"] = (app.app_spec or {}).get("storage", {})
    db.add(AppVersion(app_id=app.id, version=app.spec_version, prompt=app.prompt, app_spec=app.app_spec))
    app.spec_version += 1
    app.app_spec, app.name, app.description, app.prompt = spec, spec["title"], spec["description"], prompt
    app.refresh_seconds, app.status = spec["refresh_seconds"], "active"
    app.source_ids = list(dict.fromkeys([*(app.source_ids or []), *[w["source_id"] for w in spec["widgets"] if w.get("source_id")]]))
    record_audit(db, "app.updated_from_chat", "generated_app", str(app.id), {"version": app.spec_version})
    db.commit()
    db.refresh(app)
    after = {w["id"]: w for w in spec["widgets"]}
    title = lambda ids, src: ", ".join(src[i]["title"] for i in ids)  # noqa: E731
    parts = [f"{verb} {title(ids, src)}" for verb, ids, src in (
        ("added", [i for i in after if i not in before], after), ("removed", [i for i in before if i not in after], before),
        ("changed", [i for i in after if i in before and after[i] != before[i]], after)) if ids]
    return {"kind": "app_updated", "message": f"Updated **{app.name}**: {'; '.join(parts) or 'its name or settings'}. The version before is kept." + (f" Not there: {spec['not_there']}" if spec.get("not_there") else ""),
            "app": _serialize(app)}





