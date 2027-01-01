from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.db import PlatformSession, get_db, released
from agentoodle.models import Agent, ChatAttachment, ChatMessage, ChatSession, DataSource, GeneratedApp, Task
from agentoodle.schemas import ChatRequest, ChatSessionUpdate
from agentoodle.security import require_api_key
from agentoodle.services.audit import record_audit
from agentoodle.services.execution_events import add_execution_event

router = APIRouter(prefix="/api/v1/chat", tags=["Agentoodle Chat"], dependencies=[Depends(require_api_key)])


MAX_UPLOAD_BYTES = 50 * 1024 * 1024


def _workspace_root():
    """Uploads go where the Filesystem/Python MCP servers can read them."""
    from pathlib import Path

    from agentoodle.config import get_settings
    from agentoodle.tools.gateway import tool_gateway

    root = tool_gateway._mcp_server_root("filesystem") or Path(get_settings().workspace_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _attachment_out(a: ChatAttachment) -> dict:
    prof = dict(a.profile or {})
    prof.pop("sample", None)
    return {"id": str(a.id), "filename": a.filename, "path": a.rel_path, "mime": a.mime, "size_bytes": a.size_bytes,
            "category": a.category, "file_type": a.file_type, "profile": prof, "created_at": a.created_at}


@router.post("/upload")
async def upload_attachment(file: UploadFile = File(...), session_id: str | None = Form(default=None), db: Session = Depends(get_db)):
    """Upload any file (structured, semi-structured, unstructured or binary) for the next chat message."""
    import uuid as _uuid
    from datetime import date

    from agentoodle.files.ingest import category_of, profile, safe_name
    from agentoodle.evomind.work import record_work

    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Files up to 50 MB are supported")
    name = safe_name(file.filename or "upload")
    root = _workspace_root()
    folder = root / "uploads" / date.today().isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{_uuid.uuid4().hex[:8]}_{name}"
    target.write_bytes(data)
    rel = target.relative_to(root).as_posix()
    prof = profile(name, data)
    session_uuid = None
    if session_id:
        try:
            session_uuid = UUID(session_id) if db.get(ChatSession, UUID(session_id)) else None
        except ValueError:
            session_uuid = None
    attachment = ChatAttachment(session_id=session_uuid, filename=name, rel_path=rel, mime=file.content_type or "application/octet-stream",
                                size_bytes=len(data), category=category_of(prof.get("extension", "")), file_type=prof.get("extension", ""), profile=prof)
    db.add(attachment)
    db.flush()
    main = db.scalar(select(Agent).where(Agent.is_system.is_(True)))
    if main:
        # Shared work memory: any agent can later find "what files did the user give us".
        record_work(db, main, None, f"File uploaded: {name}",
                    f"{attachment.category.replace('_', '-')} file at workspace path {rel} ({len(data)} bytes).",
                    kind="file" , data={"attachment_id": str(attachment.id), "path": rel, "category": attachment.category}, source="chat_upload")
    record_audit(db, "file.uploaded", "chat_attachment", str(attachment.id), {"filename": name, "path": rel, "bytes": len(data), "category": attachment.category}, actor_type="user")
    add_execution_event(db, "file.uploaded", f"File uploaded in chat: {name} ({attachment.category})", details={"path": rel, "bytes": len(data)})
    db.commit()
    db.refresh(attachment)
    return _attachment_out(attachment)


@router.post("")
async def chat(payload: ChatRequest, db: Session = Depends(get_db)):
    """A message to Agentoodle. It goes to the one agent as it is, with everything said before in this chat; nothing sorts or rewrites it on the way."""
    return await released(_chat(payload, db), db)


async def _chat(payload: ChatRequest, db: Session) -> dict:
    prompt = payload.prompt.strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="Enter a request.")
    from agentoodle.core import begin

    session = db.get(ChatSession, payload.session_id) if payload.session_id else None
    if session is None:
        session = ChatSession(title=_session_title(prompt))
        db.add(session)
        db.flush()
    attachments = list(db.scalars(select(ChatAttachment).where(ChatAttachment.id.in_(payload.attachment_ids)))) if payload.attachment_ids else []
    beside = _beside(db, payload, attachments)
    for attachment in attachments:
        attachment.session_id = session.id
    message = ChatMessage(session_id=session.id, role="user", content=prompt,
                          payload=jsonable_encoder({**({"attachments": [_attachment_out(a) for a in attachments]} if attachments else {}), **({} if payload.retain_memory else {"not_remembered": True}), **({"spoken": True} if payload.spoken else {})}))
    db.add(message)
    db.flush()
    task = begin.job(db, "\n\n".join([prompt, *beside]), timezone=payload.timezone, remember=payload.retain_memory,
                     trigger={"type": "chat", "by": "user", "session_id": str(session.id), "message_id": str(message.id), **({"told_there": True} if payload.wait else {}), **({"spoken": True} if payload.spoken else {}),
                              **({"app_id": str(payload.app_id)} if payload.app_id else {})})
    result = {"kind": "job", "message": "", "task": {"id": str(task.id), "status": task.status}}      # the page follows the job; what it brings stands in its own record
    db.add(ChatMessage(session_id=session.id, role="assistant", content="", payload=result, created_at=message.created_at + timedelta(microseconds=1)))
    session.updated_at = datetime.now(timezone.utc)
    db.commit()
    said = {**result, "session_id": str(session.id), "session_title": session.title}
    return {**said, **await _outcome(task.id)} if payload.wait else said


def _beside(db: Session, payload: ChatRequest, attachments: list[ChatAttachment]) -> list[str]:
    """What the person put beside their words: files, data sources, a board, the job they ask about."""
    out = []
    if attachments:
        from agentoodle.files.ingest import describe_for_prompt

        out.append("Attached files (in the working folder, at these paths):\n" + "\n".join(describe_for_prompt(a.filename, a.rel_path, a.category, a.profile or {}) for a in attachments))
    if payload.source_ids:
        sources = list(db.scalars(select(DataSource).where(DataSource.id.in_(payload.source_ids), DataSource.status == "active")))
        if len(sources) != len(set(payload.source_ids)):
            raise HTTPException(status_code=400, detail="One or more selected data sources are inactive or missing.")
        out.append("Data sources chosen for this message:\n" + "\n".join(f"- {s.name} ({s.kind}), source id {s.id}" for s in sources))
    if payload.app_id:
        app = db.get(GeneratedApp, payload.app_id)
        if app is None or app.status == "deleted":
            raise HTTPException(status_code=404, detail="Selected AI Board not found")
        out.append(f"This message is about the AI Board \"{app.name}\", app id {app.id}.")
    if payload.context:
        out.append(f"What this message refers to:\n{payload.context}")
    return out


async def _outcome(task_id: UUID) -> dict:
    """What came of it, for somebody who has no page that follows the job (Telegram, the Overseer)."""
    from agentoodle.core.talk import OVER

    while True:
        with PlatformSession() as db:
            task = db.get(Task, task_id)
            if task is None or task.status in OVER:
                said = ((task.result or {}).get("final_output") or task.error or f"The job was {task.status}.") if task else "The job is gone."
                return {"kind": "answer" if task and task.status == "completed" else "error", "message": said, "task": {"id": str(task_id), "status": task.status if task else "gone"}}
        await asyncio.sleep(0.5)


@router.get("/live")
async def chat_live(request: Request):
    """What the agents of all running jobs think, do and write, while they do it (server-sent events)."""
    from agentoodle.live import ear

    async def told():
        yield "retry: 1000\n\n"
        async for m in ear.follow():
            if await request.is_disconnected():
                return
            yield f"data: {json.dumps(m, ensure_ascii=False)}\n\n" if m else ": still here\n\n"
    return StreamingResponse(told(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/progress/{request_id}")
def chat_progress(request_id: str):
    """What the agent is doing for a message still being answered, and the answer text so far."""
    from agentoodle.llm import progress

    return progress.get(request_id)


def _session_title(prompt: str) -> str:
    title = re.sub(r"\s+", " ", prompt).strip()
    return (title[:57] + "…") if len(title) > 58 else title or "New chat"


@router.get("/sessions")
def list_sessions(limit: int = 60, db: Session = Depends(get_db)):
    sessions = list(db.scalars(select(ChatSession).where(ChatSession.archived.is_(False))
                               .order_by(ChatSession.updated_at.desc()).limit(min(max(limit, 1), 200))))
    return [{"id": str(item.id), "title": item.title, "updated_at": item.updated_at, "created_at": item.created_at}
            for item in sessions]


@router.post("/sessions", status_code=201)
def create_session(db: Session = Depends(get_db)):
    session = ChatSession(title="New chat")
    db.add(session)
    db.commit()
    return {"id": str(session.id), "title": session.title, "messages": []}


@router.get("/sessions/{session_id}")
def get_session(session_id: UUID, db: Session = Depends(get_db)):
    session = db.get(ChatSession, session_id)
    if not session or session.archived:
        raise HTTPException(status_code=404, detail="Chat session not found")
    messages = list(db.scalars(select(ChatMessage).where(ChatMessage.session_id == session_id)
                               .order_by(ChatMessage.created_at.asc()).limit(500)))
    return {"id": str(session.id), "title": session.title, "updated_at": session.updated_at,
            "messages": [{"id": str(m.id), "role": m.role, "content": m.content, "payload": m.payload or {},
                          "created_at": m.created_at} for m in messages]}


@router.patch("/sessions/{session_id}")
def rename_session(session_id: UUID, payload: ChatSessionUpdate, db: Session = Depends(get_db)):
    session = db.get(ChatSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Chat session not found")
    session.title = payload.title.strip()
    db.commit()
    return {"id": str(session.id), "title": session.title}


@router.delete("/sessions/{session_id}", status_code=204)
def delete_session(session_id: UUID, db: Session = Depends(get_db)):
    session = db.get(ChatSession, session_id)
    if session:
        db.delete(session)
        db.flush()
        from agentoodle.core import agents

        agents.let_go(db)                                  # those that were made for this chat
        db.commit()
