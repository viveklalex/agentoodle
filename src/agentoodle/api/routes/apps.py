from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from agentoodle.apps import meaning
from agentoodle.apps.generator import AppGenerationError
from agentoodle.apps.service import app_creation_service
from agentoodle.apps.storage import AppStorageError, app_storage_manager
from agentoodle.apps.renderer import app_renderer
from agentoodle.db import get_db
from agentoodle.models import Agent, AppLineage, AppVersion, DataSource, GeneratedApp, Task
from agentoodle.apps.workspace import workspace_manager
from agentoodle.schemas import AppGenerate, AppUpdate, AppRefreshConfig, AppLineageCreate, AppRecordWrite
from agentoodle.security import require_api_key
from agentoodle.services.audit import record_audit
from agentoodle.services.execution_events import add_execution_event

router = APIRouter(prefix="/api/v1/apps", tags=["AI Boards / dynamic apps"], dependencies=[Depends(require_api_key)])


def _source_map(db: Session, ids: list[str], active_only: bool = False) -> dict[str, DataSource]:
    if not ids:
        return {}
    conditions = [DataSource.id.in_([UUID(value) for value in ids]), DataSource.status != "deleted"]
    if active_only:
        conditions.append(DataSource.status == "active")
    rows = db.scalars(select(DataSource).where(*conditions))
    return {str(item.id): item for item in rows}


def _serialize(app: GeneratedApp) -> dict:
    return {"id": str(app.id), "name": app.name, "description": app.description, "prompt": app.prompt,
            "status": app.status, "spec": app.app_spec, "source_ids": app.source_ids or [],
            "refresh_seconds": app.refresh_seconds, "spec_version": app.spec_version,
            "last_refreshed_at": app.last_refreshed_at.isoformat() if app.last_refreshed_at else None,
            "created_by_agent_id": str(app.created_by_agent_id) if app.created_by_agent_id else None,
            "created_by_task_id": str(app.created_by_task_id) if app.created_by_task_id else None,
            "created_at": app.created_at.isoformat() if app.created_at else None,
            "updated_at": app.updated_at.isoformat() if app.updated_at else None,
            "storage": app_storage_manager.storage_info(app)}


def _create_lineage(db: Session, app: GeneratedApp, sources: list[DataSource]) -> None:
    for source in sources:
        db.add(AppLineage(app_id=app.id, source_id=source.id, relation_type="reads_from", details={"source_name": source.name}))
    if app.created_by_agent_id:
        db.add(AppLineage(app_id=app.id, agent_id=app.created_by_agent_id, relation_type="created_by", details={}))
    if app.created_by_task_id:
        db.add(AppLineage(app_id=app.id, task_id=app.created_by_task_id, relation_type="derived_from", details={}))


@router.get("")
def list_apps(db: Session = Depends(get_db)):
    return [_serialize(app) for app in db.scalars(select(GeneratedApp).order_by(GeneratedApp.updated_at.desc()).limit(100))]


def _with_answer(db: Session, payload: AppGenerate | AppUpdate) -> str:
    """The request, with the reply to what was asked about one of its words."""
    said = payload.answered or {}
    if not said.get("answer"):
        return payload.prompt
    meaning.learn(db, said, str(said["answer"]))
    return f"{payload.prompt}\n\n{said.get('question')} {said['answer']}"


@router.post("/generate", status_code=201)
async def generate_app(payload: AppGenerate, db: Session = Depends(get_db)):
    prompt = _with_answer(db, payload)
    try:
        app = await app_creation_service.create(
            db, prompt=prompt, source_ids=payload.source_ids,
            created_by_agent_id=payload.created_by_agent_id,
            created_by_task_id=payload.created_by_task_id,
        )
        db.commit()
        db.refresh(app)
        return _serialize(app)
    except meaning.NeedsAnswer as exc:                         # not an error: the page shows the answers as buttons and sends the request again
        db.rollback()
        return JSONResponse({"needs_answer": exc.choose}, status_code=200)
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/{app_id}")
def get_app(app_id: UUID, db: Session = Depends(get_db)):
    app = db.get(GeneratedApp, app_id)
    if not app:
        raise HTTPException(status_code=404, detail="AI Board not found")
    return _serialize(app)


@router.get("/{app_id}/data")
async def get_app_data(app_id: UUID, db: Session = Depends(get_db)):
    app = db.get(GeneratedApp, app_id)
    if not app:
        raise HTTPException(status_code=404, detail="AI Board not found")
    sources = _source_map(db, app.source_ids or [])
    try:
        rendered = await app_renderer.render(app, sources, db)
        db.commit()
        return rendered
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{app_id}/update")
async def update_app(app_id: UUID, payload: AppUpdate, db: Session = Depends(get_db)):
    app = db.get(GeneratedApp, app_id)
    if not app:
        raise HTTPException(status_code=404, detail="AI Board not found")
    from agentoodle.chatcaps.boards import change_board

    try:
        return (await change_board(db, app, _with_answer(db, payload)))["app"]
    except meaning.NeedsAnswer as exc:
        db.rollback()
        return {"needs_answer": exc.choose}
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/{app_id}/refresh-config")
def update_refresh(app_id: UUID, payload: AppRefreshConfig, db: Session = Depends(get_db)):
    app = db.get(GeneratedApp, app_id)
    if not app:
        raise HTTPException(status_code=404, detail="AI Board not found")
    app.refresh_seconds = payload.refresh_seconds
    spec = dict(app.app_spec or {})
    spec["refresh_seconds"] = payload.refresh_seconds
    app.app_spec = spec
    record_audit(db, "app.refresh_interval_updated", "generated_app", str(app.id), {"seconds": payload.refresh_seconds})
    db.commit()
    return _serialize(app)


@router.post("/{app_id}/stop")
def stop_app(app_id: UUID, db: Session = Depends(get_db)):
    app = db.get(GeneratedApp, app_id)
    if not app:
        raise HTTPException(status_code=404, detail="AI Board not found")
    app.status = "stopped"
    record_audit(db, "app.stopped", "generated_app", str(app.id))
    db.commit()
    return _serialize(app)


@router.post("/{app_id}/resume")
def resume_app(app_id: UUID, db: Session = Depends(get_db)):
    app = db.get(GeneratedApp, app_id)
    if not app:
        raise HTTPException(status_code=404, detail="AI Board not found")
    missing = set(app.source_ids or []) - set(_source_map(db, app.source_ids or [], active_only=True).keys())
    if missing:
        raise HTTPException(status_code=409, detail="One or more linked data sources are unavailable. Reconnect or regenerate the AI Board.")
    app.status = "active"
    record_audit(db, "app.resumed", "generated_app", str(app.id))
    db.commit()
    return _serialize(app)


@router.delete("/{app_id}")
def delete_app(app_id: UUID, delete_data: bool = False, db: Session = Depends(get_db)):
    app = db.get(GeneratedApp, app_id)
    if not app:
        raise HTTPException(status_code=404, detail="AI Board not found")
    sources = list(db.scalars(select(DataSource).where(DataSource.id.in_([UUID(v) for v in (app.source_ids or [])])))) if app.source_ids else []
    data_actions = []
    try:
        for source in sources:
            config = source.config_json or {}
            if not config.get("managed_app_data") or str(config.get("app_id")) != str(app.id):
                continue
            if delete_data:
                if source.kind == "mysql":
                    app_storage_manager.drop_source_database(source)
                elif source.kind == "json_file":
                    app_storage_manager._json_file(source).unlink(missing_ok=True)
                source.status = "deleted"
                source.encrypted_connection = None
                data_actions.append({"source_id": str(source.id), "action": "deleted"})
            else:
                source.status = "archived"
                source.config_json = {**config, "orphaned_app_id": str(app.id)}
                data_actions.append({"source_id": str(source.id), "action": "preserved_archived"})
        record_audit(db, "app.deleted", "generated_app", str(app.id), {"name": app.name, "delete_data": delete_data, "data_actions": data_actions})
        db.execute(delete(AppLineage).where(AppLineage.app_id == app.id))
        db.execute(delete(AppVersion).where(AppVersion.app_id == app.id))
        db.delete(app)
        db.commit()
        return {"ok": True, "id": str(app_id), "status": "deleted", "data_actions": data_actions}
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"Could not delete AI Board cleanly: {exc}") from exc


@router.get("/{app_id}/records")
def list_app_records(app_id: UUID, limit: int = 200, db: Session = Depends(get_db)):
    app = db.get(GeneratedApp, app_id)
    if not app:
        raise HTTPException(status_code=404, detail="AI Board not found")
    try:
        rows = app_storage_manager.list_records(db, app, limit)
        return {"app_id": str(app.id), "records": rows, "count": len(rows)}
    except AppStorageError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{app_id}/records", status_code=201)
def create_app_record(app_id: UUID, payload: AppRecordWrite, db: Session = Depends(get_db)):
    app = db.get(GeneratedApp, app_id)
    if not app:
        raise HTTPException(status_code=404, detail="AI Board not found")
    try:
        row = app_storage_manager.create_record(db, app, payload.data)
        record_audit(db, "app.record_created", "generated_app_record", str(row.get("id")), {"app_id": str(app.id)})
        db.commit()
        return {"ok": True, "record": row}
    except AppStorageError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/{app_id}/records/{record_id}")
def update_app_record(app_id: UUID, record_id: str, payload: AppRecordWrite, db: Session = Depends(get_db)):
    app = db.get(GeneratedApp, app_id)
    if not app:
        raise HTTPException(status_code=404, detail="AI Board not found")
    try:
        row = app_storage_manager.update_record(db, app, record_id, payload.data)
        record_audit(db, "app.record_updated", "generated_app_record", str(record_id), {"app_id": str(app.id)})
        db.commit()
        return {"ok": True, "record": row}
    except AppStorageError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/{app_id}/records/{record_id}")
def delete_app_record(app_id: UUID, record_id: str, db: Session = Depends(get_db)):
    app = db.get(GeneratedApp, app_id)
    if not app:
        raise HTTPException(status_code=404, detail="AI Board not found")
    try:
        app_storage_manager.delete_record(db, app, record_id)
        record_audit(db, "app.record_deleted", "generated_app_record", str(record_id), {"app_id": str(app.id)})
        db.commit()
        return {"ok": True, "record_id": record_id, "status": "deleted"}
    except AppStorageError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{app_id}/sources")
def board_sources(app_id: UUID, db: Session = Depends(get_db)):
    """Where every number of the board comes from: source, tables, columns, query, pages read on the web."""
    from agentoodle.apps.sources import describe

    app = db.get(GeneratedApp, app_id)
    if app is None:
        raise HTTPException(status_code=404, detail="AI Board not found")
    return describe(db, app)


@router.get("/{app_id}/lineage")
def get_lineage(app_id: UUID, db: Session = Depends(get_db)):
    app = db.get(GeneratedApp, app_id)
    if not app:
        raise HTTPException(status_code=404, detail="AI Board not found")
    rows = list(db.scalars(select(AppLineage).where(AppLineage.app_id == app.id).order_by(AppLineage.created_at.asc())))
    nodes = [{"id": f"app:{app.id}", "type": "app", "label": app.name}]
    edges = []
    for row in rows:
        if row.source_id:
            source = db.get(DataSource, row.source_id)
            if source:
                nodes.append({"id": f"source:{source.id}", "type": "source", "label": source.name, "kind": source.kind})
                edges.append({"id": str(row.id), "from": f"app:{app.id}", "to": f"source:{source.id}", "label": row.relation_type.replace("_", " ")})
        if row.agent_id:
            agent = db.get(Agent, row.agent_id)
            if agent:
                nodes.append({"id": f"agent:{agent.id}", "type": "agent", "label": agent.name})
                edges.append({"id": str(row.id), "from": f"agent:{agent.id}", "to": f"app:{app.id}", "label": row.relation_type.replace("_", " ")})
        if row.task_id:
            task = db.get(Task, row.task_id)
            if task:
                nodes.append({"id": f"task:{task.id}", "type": "task", "label": task.prompt[:80]})
                edges.append({"id": str(row.id), "from": f"task:{task.id}", "to": f"app:{app.id}", "label": row.relation_type.replace("_", " ")})
    unique_nodes = {item["id"]: item for item in nodes}
    return {"nodes": list(unique_nodes.values()), "edges": edges}


@router.post("/{app_id}/lineage", status_code=201)
def add_lineage(app_id: UUID, payload: AppLineageCreate, db: Session = Depends(get_db)):
    app = db.get(GeneratedApp, app_id)
    if not app:
        raise HTTPException(status_code=404, detail="AI Board not found")
    targets = [payload.source_id, payload.agent_id, payload.task_id]
    if sum(value is not None for value in targets) != 1:
        raise HTTPException(status_code=400, detail="Provide exactly one source_id, agent_id or task_id")
    details = {"label": payload.label} if payload.label else {}
    if payload.source_id:
        source = db.get(DataSource, payload.source_id)
        if not source or source.status == "deleted":
            raise HTTPException(status_code=404, detail="Data source not found")
        if str(source.id) not in (app.source_ids or []):
            app.source_ids = [*(app.source_ids or []), str(source.id)]
        edge = AppLineage(app_id=app.id, source_id=source.id, relation_type=payload.relation_type, details=details)
    elif payload.agent_id:
        agent = db.get(Agent, payload.agent_id)
        if not agent:
            raise HTTPException(status_code=404, detail="Agent not found")
        edge = AppLineage(app_id=app.id, agent_id=agent.id, relation_type=payload.relation_type, details=details)
    else:
        task = db.get(Task, payload.task_id)
        if not task:
            raise HTTPException(status_code=404, detail="Task not found")
        edge = AppLineage(app_id=app.id, task_id=task.id, relation_type=payload.relation_type, details=details)
    db.add(edge)
    record_audit(db, "app.lineage_connected", "generated_app", str(app.id), {"relation_type": payload.relation_type})
    db.commit()
    return {"ok": True, "id": str(edge.id), "relation_type": edge.relation_type}


@router.get("/{app_id}/versions")
def get_versions(app_id: UUID, db: Session = Depends(get_db)):
    if not db.get(GeneratedApp, app_id):
        raise HTTPException(status_code=404, detail="AI Board not found")
    rows = db.scalars(select(AppVersion).where(AppVersion.app_id == app_id).order_by(AppVersion.version.desc()).limit(30))
    return [{"id": str(row.id), "version": row.version, "prompt": row.prompt, "created_at": row.created_at.isoformat() if row.created_at else None}
            for row in rows]


@router.delete("/{app_id}/lineage/{edge_id}")
def delete_lineage_edge(app_id: UUID, edge_id: UUID, db: Session = Depends(get_db)):
    app = db.get(GeneratedApp, app_id)
    if not app:
        raise HTTPException(status_code=404, detail="AI Board not found")
    edge = db.get(AppLineage, edge_id)
    if not edge or edge.app_id != app.id:
        raise HTTPException(status_code=404, detail="Lineage edge not found")
    record_audit(db, "app.lineage_disconnected", "app_lineage", str(edge.id), {"app_id": str(app.id), "relation_type": edge.relation_type})
    db.delete(edge)
    db.commit()
    return {"ok": True, "id": str(edge_id), "status": "deleted"}
