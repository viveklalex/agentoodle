"""AI Boards changed and removed by talking about them. Deleting is asked back once: a deleted board cannot be brought back."""
from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select

from agentoodle.chatcaps.understand import Request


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
    return {"kind": "app_updated", "message": f"Updated **{app.name}**: {'; '.join(parts) or 'its name or settings'}. The version before is kept.",
            "app": _serialize(app)}


def ask(exc, request: str, board: str | None = None, schedule: bool = False) -> dict[str, Any]:
    """The question about a word, answered with a click or in words (preferences.answered). The answer goes on with this board, or a new one."""
    return {"kind": "answer", "message": exc.choose["question"], "choose": {**exc.choose, "request": request, "goes_on": {"board": board, "schedule": schedule}}}


async def edit(db, r: Request) -> dict[str, Any] | None:
    from agentoodle.llm import progress
    from agentoodle.models import GeneratedApp

    app = db.get(GeneratedApp, UUID(r.board_id))
    if app is None:
        return None
    if r.operation == "delete":
        question = f"Delete the board “{app.name}”? The board and its versions are gone for good; the data behind it is kept in the archive."
        return {"kind": "confirm", "message": question,
                "confirm": {"question": question, "action": "delete_board", "app_id": str(app.id), "name": app.name, "yes": "Delete the board", "no": "Keep it"}}
    progress.phase(f"Changing {app.name}")
    from agentoodle.apps.meaning import NeedsAnswer

    try:
        return await change_board(db, app, r.text, platform_data=r.data_from == "this_platform")
    except NeedsAnswer as exc:
        db.rollback()
        return ask(exc, r.text, board=str(app.id))
    except ValueError as exc:
        db.rollback()
        return {"kind": "answer", "message": f"I left **{app.name}** as it was: {str(exc)[:400]}"}


async def confirmed(db, r: Request) -> dict[str, Any] | None:
    """The person's yes or no to the question asked last."""
    from agentoodle.api.routes.apps import delete_app
    from agentoodle.models import GeneratedApp

    ask = r.asked or {}
    if not r.confirms:
        return {"kind": "answer", "message": f"Fine, **{ask.get('name', 'it')}** stays."}
    if ask.get("action") == "delete_board":
        if db.get(GeneratedApp, UUID(ask["app_id"])) is None:
            return {"kind": "answer", "message": f"**{ask.get('name')}** is already gone."}
        delete_app(UUID(ask["app_id"]), False, db)
        return {"kind": "answer", "message": f"Deleted the board **{ask.get('name')}**. Its data is kept in the archive."}
    return None
