from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from agentoodle.apps.connectors import DataConnectorManager, DataSourceError
from agentoodle.db import get_db
from agentoodle.models import DataSource, GeneratedApp, WorkspaceDataset, WorkspaceRecord
from agentoodle.apps.workspace import workspace_manager, WorkspaceDataError
from agentoodle.schemas import DataSourceConnect, RestSourceConnect, WorkspaceSourceCreate, WorkspaceRecordWrite, FilesystemSourceCreate
from agentoodle.security import require_api_key
from agentoodle.services.audit import record_audit

router = APIRouter(prefix="/api/v1/data-sources", tags=["AI Board data sources"], dependencies=[Depends(require_api_key)])
connectors = DataConnectorManager()


@router.get("")
def list_data_sources(db: Session = Depends(get_db)):
    rows = db.scalars(select(DataSource).where(DataSource.status != "deleted").order_by(DataSource.created_at.desc()))
    return [connectors.serialise_source(row) for row in rows]


@router.post("", status_code=201)
def create_data_source(payload: DataSourceConnect, db: Session = Depends(get_db)):
    try:
        source = connectors.connect(db, name=payload.name, kind=payload.kind, connection_url=payload.connection_url)
        record_audit(db, "data_source.connected", "data_source", str(source.id), {"kind": source.kind, "name": source.name})
        db.commit()
        db.refresh(source)
        return connectors.serialise_source(source)
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc




@router.post("/workspace", status_code=201)
def create_workspace_source(payload: WorkspaceSourceCreate, db: Session = Depends(get_db)):
    try:
        blueprint = {"name": payload.name, "description": payload.description,
                     "columns": [item.model_dump() for item in payload.columns]}
        dataset, source = workspace_manager.create_dataset(db, blueprint)
        record_audit(db, "workspace_dataset.created", "workspace_dataset", str(dataset.id),
                      {"name": dataset.name, "columns": len(blueprint["columns"])})
        db.commit()
        db.refresh(source)
        return connectors.serialise_source(source)
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/filesystem", status_code=201)
def create_filesystem_source(payload: FilesystemSourceCreate, db: Session = Depends(get_db)):
    try:
        source = connectors.connect_filesystem(db, name=payload.name, relative_path=payload.relative_path)
        record_audit(db, "data_source.filesystem_connected", "data_source", str(source.id),
                      {"name": source.name, "relative_path": payload.relative_path})
        db.commit()
        db.refresh(source)
        return connectors.serialise_source(source)
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/rest", status_code=201)
async def create_rest_source(payload: RestSourceConnect, db: Session = Depends(get_db)):
    try:
        source = await connectors.connect_rest(db, name=payload.name, base_url=payload.base_url,
                                                sample_path=payload.sample_path, headers=payload.headers)
        record_audit(db, "data_source.connected", "data_source", str(source.id), {"kind": "rest", "name": source.name})
        db.commit()
        db.refresh(source)
        return connectors.serialise_source(source)
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/upload", status_code=201)
async def upload_data_file(
    name: str = Form(default=""),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    try:
        content = await file.read()
        source = connectors.upload_file(db, name=name or Path(file.filename or "Uploaded file").stem,
                                        filename=file.filename or "upload.csv", content=content)
        record_audit(db, "data_source.uploaded", "data_source", str(source.id), {"filename": file.filename, "rows": (source.config_json or {}).get("row_count")})
        db.commit()
        db.refresh(source)
        return connectors.serialise_source(source)
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc




@router.get("/{source_id}/records")
def list_workspace_records(source_id: UUID, limit: int = 100, db: Session = Depends(get_db)):
    source = db.get(DataSource, source_id)
    if not source or source.status == "deleted":
        raise HTTPException(status_code=404, detail="Data source not found")
    if source.kind != "workspace":
        raise HTTPException(status_code=400, detail="Records API is available only for managed workspace datasets.")
    try:
        dataset = workspace_manager.get_dataset_for_source(db, source)
        rows = workspace_manager.list_records(db, dataset, limit)
        return [{"id": str(row.id), "data": row.data_json, "status": row.status,
                 "created_at": row.created_at.isoformat() if row.created_at else None,
                 "updated_at": row.updated_at.isoformat() if row.updated_at else None} for row in rows]
    except WorkspaceDataError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{source_id}/records", status_code=201)
def create_workspace_record(source_id: UUID, payload: WorkspaceRecordWrite, db: Session = Depends(get_db)):
    source = db.get(DataSource, source_id)
    if not source or source.status != "active":
        raise HTTPException(status_code=404, detail="Active data source not found")
    if source.kind != "workspace":
        raise HTTPException(status_code=400, detail="Records API is available only for managed workspace datasets.")
    try:
        dataset = workspace_manager.get_dataset_for_source(db, source)
        row = workspace_manager.add_record(db, dataset, payload.data)
        record_audit(db, "workspace_record.created", "workspace_record", str(row.id), {"dataset_id": str(dataset.id)})
        db.commit()
        db.refresh(row)
        return {"id": str(row.id), "data": row.data_json, "status": row.status}
    except WorkspaceDataError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/{source_id}/records/{record_id}")
def update_workspace_record(source_id: UUID, record_id: UUID, payload: WorkspaceRecordWrite, db: Session = Depends(get_db)):
    source = db.get(DataSource, source_id)
    if not source or source.status != "active" or source.kind != "workspace":
        raise HTTPException(status_code=404, detail="Active workspace source not found")
    dataset = workspace_manager.get_dataset_for_source(db, source)
    row = db.get(WorkspaceRecord, record_id)
    if not row or row.dataset_id != dataset.id or row.status != "active":
        raise HTTPException(status_code=404, detail="Workspace record not found")
    try:
        merged = {**(row.data_json or {}), **payload.data}
        row.data_json = workspace_manager.validate_record(dataset, merged)
        record_audit(db, "workspace_record.updated", "workspace_record", str(row.id), {"dataset_id": str(dataset.id)})
        db.commit()
        return {"id": str(row.id), "data": row.data_json, "status": row.status}
    except WorkspaceDataError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/{source_id}/records/{record_id}")
def delete_workspace_record(source_id: UUID, record_id: UUID, db: Session = Depends(get_db)):
    source = db.get(DataSource, source_id)
    if not source or source.kind != "workspace":
        raise HTTPException(status_code=404, detail="Workspace source not found")
    dataset = workspace_manager.get_dataset_for_source(db, source)
    row = db.get(WorkspaceRecord, record_id)
    if not row or row.dataset_id != dataset.id:
        raise HTTPException(status_code=404, detail="Workspace record not found")
    db.delete(row)
    record_audit(db, "workspace_record.deleted", "workspace_record", str(record_id), {"dataset_id": str(dataset.id)})
    db.commit()
    return {"ok": True, "id": str(record_id), "status": "deleted"}


@router.get("/{source_id}/files")
def list_filesystem_source(source_id: UUID, limit: int = 200, db: Session = Depends(get_db)):
    source = db.get(DataSource, source_id)
    if not source or source.status == "deleted":
        raise HTTPException(status_code=404, detail="Data source not found")
    if source.kind != "filesystem":
        raise HTTPException(status_code=400, detail="Files endpoint is available only for filesystem sources.")
    try:
        rows = connectors.query_filesystem(source, {"operation": "list_files", "limit": limit})
        source.last_checked_at = datetime.now(timezone.utc)
        db.commit()
        return {"source_id": str(source.id), "count": len(rows), "files": rows}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{source_id}/test")
def test_data_source(source_id: UUID, db: Session = Depends(get_db)):
    source = db.get(DataSource, source_id)
    if not source or source.status == "deleted":
        raise HTTPException(status_code=404, detail="Data source not found")
    try:
        if source.kind == "rest":
            raise HTTPException(status_code=400, detail="REST sources are tested through schema discovery.")
        source.schema_json = connectors.discover_sql_schema(source)
        source.last_checked_at = datetime.now(timezone.utc)
        source.status = "active"
        record_audit(db, "data_source.tested", "data_source", str(source.id))
        db.commit()
        return {"ok": True, "source": connectors.serialise_source(source)}
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{source_id}/discover")
async def discover_data_source(source_id: UUID, db: Session = Depends(get_db)):
    source = db.get(DataSource, source_id)
    if not source or source.status == "deleted":
        raise HTTPException(status_code=404, detail="Data source not found")
    try:
        source.schema_json = await connectors.discover_rest_schema(source) if source.kind == "rest" else connectors.discover_sql_schema(source)
        source.last_checked_at = datetime.now(timezone.utc)
        source.status = "active"
        record_audit(db, "data_source.schema_discovered", "data_source", str(source.id))
        db.commit()
        return connectors.serialise_source(source)
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{source_id}/stop")
def stop_data_source(source_id: UUID, db: Session = Depends(get_db)):
    source = db.get(DataSource, source_id)
    if not source or source.status == "deleted":
        raise HTTPException(status_code=404, detail="Data source not found")
    source.status = "stopped"
    record_audit(db, "data_source.stopped", "data_source", str(source.id))
    db.commit()
    return connectors.serialise_source(source)


@router.post("/{source_id}/resume")
def resume_data_source(source_id: UUID, db: Session = Depends(get_db)):
    source = db.get(DataSource, source_id)
    if not source or source.status == "deleted":
        raise HTTPException(status_code=404, detail="Data source not found")
    source.status = "active"
    record_audit(db, "data_source.resumed", "data_source", str(source.id))
    db.commit()
    return connectors.serialise_source(source)


@router.delete("/{source_id}")
def delete_data_source(source_id: UUID, db: Session = Depends(get_db)):
    source = db.get(DataSource, source_id)
    if not source or source.status == "deleted":
        raise HTTPException(status_code=404, detail="Data source not found")
    for app in db.scalars(select(GeneratedApp)):
        if str(source.id) in (app.source_ids or []):
            app.status = "stopped"
    if source.kind == "workspace":
        dataset_id = (source.config_json or {}).get("dataset_id")
        if dataset_id:
            dataset = db.get(WorkspaceDataset, UUID(str(dataset_id)))
            if dataset:
                dataset.status = "deleted"
                # Remove records explicitly so source deletion is deterministic even
                # where SQLite foreign-key cascades are disabled in local test setups.
                db.execute(delete(WorkspaceRecord).where(WorkspaceRecord.dataset_id == dataset.id))
                db.delete(dataset)
    path = (source.config_json or {}).get("sqlite_path")
    if path:
        resolved = Path(path).resolve()
        workspace = __import__("agentoodle.config", fromlist=["get_settings"]).get_settings().workspace_dir.resolve()
        if workspace in resolved.parents:
            resolved.unlink(missing_ok=True)
    source.status = "deleted"
    source.encrypted_connection = None
    source.config_json = {k: v for k, v in (source.config_json or {}).items() if k not in {"sqlite_path"}}
    source.schema_json = {}
    record_audit(db, "data_source.deleted", "data_source", str(source.id), {"name": source.name})
    db.commit()
    return {"ok": True, "id": str(source.id), "status": "deleted"}
