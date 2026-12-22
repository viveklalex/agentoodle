from __future__ import annotations

import asyncio

import json
import re
from agentoodle.llm.priority import set_priority as set_llm_priority
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.apps.meaning import NeedsAnswer
from agentoodle.chatcaps.boards import ask as ask_about_board, change_board
from agentoodle.apps.service import app_creation_service
from agentoodle.db import get_db
from agentoodle.llm.ollama import OllamaClient
from agentoodle.models import Agent, DataSource, GeneratedApp, AppLineage, ApprovalRequest, ChatAttachment, ChatMessage, ChatSession
from agentoodle.planning.service import plan_submission_service
from agentoodle.schemas import ChatRequest, ChatSessionUpdate
from agentoodle.security import require_api_key
from agentoodle.services.audit import record_audit
from agentoodle.services.execution_events import add_execution_event

_PROFILE_TASKS: set[asyncio.Task] = set()   # background profile learning (kept referenced until done)
from agentoodle.api.routes.apps import _serialize as serialize_app
from agentoodle.llm import registry
from agentoodle.llm.decider import configured_decision_model, decide_intent

router = APIRouter(prefix="/api/v1/chat", tags=["Agentoodle Chat"], dependencies=[Depends(require_api_key)])


def _is_board_request(prompt: str) -> bool:
    value = prompt.casefold()
    indicators = (
        "dashboard", "ai board", "board for", "create a board", "make a board", "visualize", "visualise",
        "analytics", "tracker", "track my", "track the", "monitor my", "monitor the", "keep track",
        "make it a dashboard", "turn this into a dashboard", "file inventory", "track files",
        "create an app", "build an app", "make an app", "create an application", "build an application",
        "mini app", "workspace app", "kanban", "project management", "crm", "expense tracker",
        "budget tracker", "inventory", "manage my", "organize my", "organise my", "record my",
        "log my", "database for", "table for", "personal tracker", "task board",
    )
    return any(item in value for item in indicators)


def _is_filesystem_request(prompt: str) -> bool:
    value = prompt.casefold()
    return any(item in value for item in ("local file", "my files", "local folder", "folder on my", "filesystem", "file changes", "track files", "file inventory"))


def _is_automation_request(prompt: str) -> bool:
    value = prompt.casefold()
    return any(item in value for item in (
        "every day", "everyday", "daily", "every morning", "every hour", "every week",
        "every monday", "every tuesday", "every wednesday", "every thursday", "every friday",
        "every saturday", "every sunday", "every weekday", "on weekdays", "schedule",
        "automatically", "each morning", "at 9 am", "at 9:00", "each day", "weekly", "hourly",
    ))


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
    from agentoodle.memory.work_graph import record_work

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
    orchestrator = db.scalar(select(Agent).where(Agent.is_system.is_(True)))
    if orchestrator:
        # Shared work memory: any agent can later find "what files did the user give us".
        record_work(db, orchestrator, None, f"File uploaded: {name}",
                    f"{attachment.category.replace('_', '-')} file at workspace path {rel} ({len(data)} bytes).",
                    kind="file" , data={"attachment_id": str(attachment.id), "path": rel, "category": attachment.category}, source="chat_upload")
    record_audit(db, "file.uploaded", "chat_attachment", str(attachment.id), {"filename": name, "path": rel, "bytes": len(data), "category": attachment.category}, actor_type="user")
    add_execution_event(db, "file.uploaded", f"File uploaded in chat: {name} ({attachment.category})", details={"path": rel, "bytes": len(data)})
    db.commit()
    db.refresh(attachment)
    return _attachment_out(attachment)


@router.post("")
async def chat(payload: ChatRequest, db: Session = Depends(get_db)):
    """Chat with the Main Orchestrator inside a persistent session.

    Plain questions are answered directly; tasks become jobs (agent workflows) or AI Boards.
    Every turn is stored so conversations can be reopened like chat threads.
    """
    prompt = said = payload.prompt.strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="Enter a request.")
    from agentoodle.llm import progress

    progress.start(payload.request_id)
    set_llm_priority("high")  # a person is waiting for this reply
    session = db.get(ChatSession, payload.session_id) if payload.session_id else None
    if session is None:
        session = ChatSession(title=_session_title(prompt))
        db.add(session)
        db.flush()
    history = _history(db, session.id)
    attachments = list(db.scalars(select(ChatAttachment).where(ChatAttachment.id.in_(payload.attachment_ids)))) if payload.attachment_ids else []
    for attachment in attachments:
        attachment.session_id = session.id
    db.add(ChatMessage(session_id=session.id, role="user", content=prompt,
                       payload=jsonable_encoder({"attachments": [_attachment_out(a) for a in attachments]}) if attachments else {}))
    db.commit()
    session_id = session.id
    from agentoodle.chatcaps import preferences

    goes_on = None
    asked_before = preferences.open_question(db, session_id)
    if asked_before:                                         # the reply to "how would you like it?" carries the request it was about
        with_choice = await preferences.answered(asked_before, prompt, configured_decision_model(db))
        if with_choice and asked_before.get("meaning"):      # what a word means in their data is remembered for the next board
            from agentoodle.apps import meaning

            meaning.learn(db, asked_before, prompt)
        prompt = said = payload.prompt = with_choice or prompt
        goes_on = asked_before.get("goes_on") if with_choice else None        # the work the question interrupted, not a new request to interpret
        asked_before = with_choice
    if attachments:
        from agentoodle.files.ingest import describe_for_prompt

        listing = "\n".join(describe_for_prompt(a.filename, a.rel_path, a.category, a.profile or {}) for a in attachments)
        prompt = (f"{prompt}\n\nAttached files (saved in the agent workspace; use these relative paths with the filesystem "
                  f"or python tools):\n{listing}")
        payload.prompt = prompt

    question = prompt  # the user's own words; data matching and analysis use only these
    understood = None
    if not payload.context and not payload.source_ids and not goes_on:       # stated at the same time as the checks below, so it adds no waiting
        from agentoodle import chatcaps

        understood = asyncio.create_task(chatcaps.understand(db, said, history, session_id, attachments,
                                                             model=configured_decision_model(db), board_id=str(payload.app_id or "")))
    if payload.context:
        prompt = f"{prompt}\n\nContext (from the platform, not typed by the user):\n{payload.context}"
        payload.prompt = prompt
    try:
        result = None
        decision = None
        if goes_on:
            payload.app_id, payload.session_id = UUID(goes_on["board"]) if goes_on.get("board") else None, session_id
            result = await _run_request(payload, db, board_override=True, automation_override=bool(goes_on.get("schedule")))
        if result is None and not payload.app_id and not attachments and not payload.context:
            # The orchestrator reuses a saved workflow when the request names it ("run the Daily jobs digest workflow").
            from agentoodle.workflow import templates as workflow_templates

            saved = await workflow_templates.choose_saved(db, prompt)
            if saved:
                task = await workflow_templates.run(db, saved, actor="orchestrator", trigger_type="chat")
                result = {"kind": "workflow", "message": f"Reusing saved workflow “{saved.name}” "
                          f"({'designed agents' if saved.mode == 'designed' else 'planner designs the agents'}). "
                          f"Status: {task.status.replace('_', ' ')}.",
                          "task": {"id": str(task.id), "status": task.status, "agent_ids": task.agent_ids,
                                   "approval_count": None, "schedule_id": str(task.schedule_id) if task.schedule_id else None},
                          "workflow": {"id": str(saved.id), "name": saved.name}}
        if result is None and not payload.app_id and not attachments and not payload.context:
            from agentoodle.llm.facts import instant_answer

            from agentoodle.agents.fundamentals import learn_from_message

            fact = learn_from_message(db, question)
            db.commit()
            if not fact:
                # What the person says about themselves is understood by the model in the background (no added wait).
                from agentoodle.agents.fundamentals import learn_profile

                _background = asyncio.get_running_loop().create_task(learn_profile(question))
                _PROFILE_TASKS.add(_background)
                _background.add_done_callback(_PROFILE_TASKS.discard)
            fact = fact or instant_answer(question, history, payload.timezone, db)
            if fact:
                result = {"kind": "answer", "message": fact,
                          "decision": {"intent": "answer", "confidence": 1.0, "model": "facts", "source": "facts",
                                       "reason": "Answered from the clock, this chat, or the plugin catalog (no guessing)."}}
        request = None
        if result is None and understood is not None:
            progress.phase("Understanding what you want")
            request = await understood
            request.full_text = prompt
            result = await chatcaps.run(db, request)
            if result:
                add_execution_event(db, "decision.capability", f"Chat capability: {result['capability']['name']}",
                                    details={**result["capability"], "prompt": said[:300], "session_id": str(session_id)})
                db.commit()
        if result is None and not payload.app_id:
            from agentoodle.knowledge import analysis as kg_analysis
            from agentoodle.api.routes.knowledge import _prepare_in_thread

            try:
                await asyncio.to_thread(_prepare_in_thread)  # reuse workspace/filesystem folders; scan new ones
                data = kg_analysis.matches_data(db, question)
                data_context = kg_analysis.catalog_text(db)
            except Exception:  # noqa: BLE001 — analysis is optional; routing still works without it
                data, data_context = {"route": "none", "score": 0, "doc_score": 0, "dashboard": False}, ""
            hints = {"board": _is_board_request(question), "schedule": _is_automation_request(question),
                     "task_words": bool(_TASK_WORDS.search(question)), "files_attached": bool(payload.source_ids or attachments),
                     "data_match": data["route"] in {"analytics", "documents"} and (data["score"] >= 2 or data["doc_score"] >= 2),
                     "data_score": data["score"], "dashboard_words": data["dashboard"],
                     "action_words": bool(_ACTION_WORDS.search(question)), "app_words": bool(_APP_WORDS.search(question)), "followup": bool(payload.context),
                     "new_work": bool(_NEW_WORK.search(question)), "asks_question": bool(_QUESTION.match(question))}
            from agentoodle.llm.facts import clock_line

            from agentoodle.agents.fundamentals import load_profile, open_work_text, profile_text

            work = open_work_text(db)
            context = (f"{_platform_context(db)} Current date and time for the user: {clock_line(payload.timezone)}. "
                       f"The user: {profile_text(load_profile(db))}."
                       + (f" Open work: {work}" if work else ""))
            from agentoodle.memory.manager import memory_manager, memory_text

            # Memories from OTHER chats help write an answer, but would confuse the routing decision: they go to the
            # answer writer only, and only when they actually match this message.
            recalled = memory_text(memory_manager.relevant(db, None, question, limit=6, exclude_session=str(session_id),
                                                           only_matches=True), 400)
            progress.phase("Deciding how to handle it")
            decision = await decide_intent(prompt, history, context, hints, db=db, data_context=data_context, recall=recalled)
            add_execution_event(db, "decision.intent", f"Decision: {decision.intent} ({decision.confidence:.0%}) — {decision.reason}",
                                details={**decision.as_dict(), "reply": None, "prompt": prompt[:300], "session_id": str(session_id)})
            record_audit(db, "decision.intent", "chat_session", str(session_id),
                         {k: v for k, v in decision.as_dict().items() if k != "reply"}, actor_type="decision_model", actor_id=decision.model)
            db.commit()
            # Data files, long documents or binaries need agents with tools; a short text file can be answered directly.
            needs_tools = any(a.category in {"structured", "binary"} or len((a.profile or {}).get("text_preview") or "") >= 2900 for a in attachments)
            if decision.intent == "answer" and needs_tools:
                decision.intent, decision.reason = "job", decision.reason + " (attached files need tools to read fully)"
            if decision.intent == "answer" and request is not None and request.elsewhere == "files":
                decision.intent, decision.reason = "job", decision.reason + " (the file has to be opened: an agent does that)"
            if decision.intent == "answer" and not payload.source_ids:
                result = {"kind": "answer", "message": decision.reply.strip()}
            elif decision.intent == "analyze":
                result = await kg_analysis.analyze(db, question)
                if request is not None and request.elsewhere and _nothing_found(result):
                    # The tables were never where the facts are: an agent opens the file (or the page) instead of "no record of it".
                    result, decision.intent = None, "job"
                    decision.reason += " (not in the connected data: looked up where the facts are)"
            elif decision.intent == "dashboard":
                result = await kg_analysis.dashboard(db, question)
        if (result is None and decision is not None and decision.intent == "job" and payload.request_id and not asked_before
                and not payload.source_ids and not attachments and not payload.context):
            from agentoodle.agents.fundamentals import load_profile, profile_text

            choice = await preferences.question(said, history, profile_text(load_profile(db)), configured_decision_model(db))
            if choice:                                       # a person is waiting (request_id) and only they can say
                result = {"kind": "answer", "message": f"Before I start: {choice['question']}", "choose": {**choice, "request": prompt}}
        if result is None:
            board = decision.intent in {"board", "board_and_job"} if decision else None
            schedule = decision.intent == "board_and_job" if decision else None
            payload.session_id = session_id
            decision_info = {k: v for k, v in decision.as_dict().items() if k in ("intent", "confidence", "model", "reason")} if decision else None
            progress.phase("Planning the job (choosing agents and tools)")
            result = await _run_request(payload, db, board_override=board, automation_override=schedule, decision=decision_info)
        if decision:
            result["decision"] = {k: v for k, v in decision.as_dict().items() if k != "reply"}
    except HTTPException as exc:
        db.rollback()
        result = {"kind": "error", "message": str(exc.detail)}
    except Exception as exc:  # keep the conversation usable even when a step fails
        db.rollback()
        result = {"kind": "error", "message": f"Something went wrong: {str(exc)[:600]}"}

    result = jsonable_encoder(result)
    session = db.get(ChatSession, session_id)
    db.add(ChatMessage(session_id=session_id, role="assistant", content=str(result.get("message") or ""), payload=result))
    if result.get("kind") != "error":
        try:  # the conversation is part of shared memory, so later chats and every agent can recall it
            from agentoodle.memory.manager import memory_manager

            memory_manager.remember_shared(
                db, f"Chat: {question[:200]}", {"user": question[:2000], "assistant": _said(result.get("message"), result)[:2000]},
                node_type="conversation", memory_type="wm", days=90,
                provenance={"source": "chat", "session_id": str(session_id), "at": datetime.now(timezone.utc).isoformat()})
        except Exception:
            pass
    session.updated_at = datetime.now(timezone.utc)
    db.commit()
    progress.finish()
    return {**result, "session_id": str(session_id), "session_title": session.title}


@router.get("/progress/{request_id}")
def chat_progress(request_id: str):
    """What the orchestrator is doing for a message still being answered, and the answer text so far."""
    from agentoodle.llm import progress

    return progress.get(request_id)


def _chat_trigger(payload: ChatRequest, **extra) -> dict:
    return {"type": "chat", "by": "user", "session_id": str(payload.session_id) if payload.session_id else None,
            "timezone": payload.timezone, **extra}


def _said(message: str | None, payload: dict | None) -> str:
    """What the assistant said, for later answers to build on. "Job started…" is a notice of the platform, not something to say: repeated from
    memory it told people about jobs that did not exist."""
    return "(the platform started a job for this request)" if (payload or {}).get("task") else str(message or "")


def _nothing_found(result: dict | None) -> bool:
    return bool(result) and (result.get("analysis") or result).get("status") == "no_data"


def _session_title(prompt: str) -> str:
    title = re.sub(r"\s+", " ", prompt).strip()
    return (title[:57] + "…") if len(title) > 58 else title or "New chat"


def _history(db: Session, session_id: UUID, limit: int = 20) -> list[dict[str, str]]:
    rows = list(db.scalars(select(ChatMessage).where(ChatMessage.session_id == session_id)
                           .order_by(ChatMessage.created_at.desc()).limit(limit)))
    return [{"role": row.role, "content": _said(row.content, row.payload if row.role == "assistant" else None)[:2000]}
            for row in reversed(rows) if row.content]


_ACTION_WORDS = re.compile(r"\b(send|email|e-mail|post|notify|save (it|this|that|the)|write (a|an|the)? ?file|export|upload|"
                           r"browse|search the web|online|scrape|download|every|daily|weekly|hourly|schedule|monitor)\b", re.I)
_APP_WORDS = re.compile(r"\b(app|tracker|crud|form|storage|store records|add records|editable|refresh(ed|ing)?|keep (it )?updated|live)\b", re.I)

_TASK_WORDS = re.compile(
    r"\b(save|write (a|an|the)? ?(file|report|summary)|create|build|make|generate|set ?up|research|browse|search the web|"
    r"monitor|track|schedule|every|daily|weekly|fetch|scrape|collect|download|upload|automate|agent|workflow|job)\b", re.I)
# A question about something (not a polite request such as "can you email it?").
_QUESTION = re.compile(r"^\s*(what|which|who|whom|whose|when|where|why|how|is|are|was|were|does|did|do|has|have|had)\b", re.I)
# Words that ask for NEW work in a follow-up (nouns like "job" do not count: "which company is this job at?").
_NEW_WORK = re.compile(
    r"\b(save|write|create|build|make|generate|set ?up|research|browse|search|look up|find|get (me )?(more|other|new)|look for|add|re-?run|run (it|this) again|"
    r"monitor|track|schedule|fetch|scrape|collect|download|upload|export|send|email|post|notify|automate|refresh|update)\b", re.I)


def _platform_context(db: Session) -> str:
    """Live facts so conversational answers describe this installation, not a generic chatbot."""
    from sqlalchemy import func

    from agentoodle.integrations.mcp_bridge import mcp_bridge
    from agentoodle.models import Task

    servers = [name for name in mcp_bridge.servers if name not in mcp_bridge.disabled_servers
               and f"__error__{name}" not in mcp_bridge.external_tools]
    agents = db.scalar(select(func.count()).select_from(Agent)) or 0
    jobs = db.scalar(select(func.count()).select_from(Task)) or 0
    boards = db.scalar(select(func.count()).select_from(GeneratedApp).where(GeneratedApp.status != "deleted")) or 0
    return (f"Connected MCP servers: {', '.join(servers) or 'none'}. Agents: {agents}. Jobs run so far: {jobs}. "
            f"AI Boards: {boards}. {registry.describe()}")


async def _direct_answer(prompt: str, history: list[dict[str, str]], context: str = "") -> dict | None:
    """Answer conversational questions directly. Returns None when the request needs a job."""
    if _TASK_WORDS.search(prompt):
        return None
    schema = {"type": "object", "properties": {"mode": {"type": "string", "enum": ["answer", "job"]},
                                               "reply": {"type": "string"}}, "required": ["mode"]}
    system = ("You are the Main Orchestrator of Agentoodle, a self-hosted agent operating system running on the user's "
              "computer. You turn requests into JOBS: you assign a Job Leader, who creates "
              "assistant and sub-assistant agents, requests tools (Playwright browser, Filesystem, desktop control via "
              "MCP) that the user must approve, runs them sequentially or in parallel, remembers results, schedules "
              "recurring work and generates live AI Boards (dashboards and small apps with their own storage). "
              f"Platform status: {context} "
              "If the message is a question or "
              "conversation you can answer from your own knowledge, return {\"mode\": \"answer\", \"reply\": <helpful markdown answer>}. "
              "If it needs actions such as tools, files, web access, data, recurring work or specialist agents, "
              "return {\"mode\": \"job\"}. Never claim to have performed actions.")
    try:
        response = await OllamaClient().chat(
            [{"role": "system", "content": system}, *history, {"role": "user", "content": prompt}],
            temperature=0.3, response_format=schema)
        decision = json.loads(response.get("content") or "{}")
    except Exception:
        return None
    if decision.get("mode") == "answer" and str(decision.get("reply") or "").strip():
        return {"kind": "answer", "message": str(decision["reply"]).strip()}
    return None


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
        db.commit()


async def _run_request(payload: ChatRequest, db: Session, board_override: bool | None = None,
                       automation_override: bool | None = None, decision: dict | None = None) -> dict:
    """Jobs (agent workflows) and AI Boards: the original single entry point."""
    prompt = payload.prompt.strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="Enter a request.")

    board_requested = _is_board_request(prompt) if board_override is None else board_override
    automation_requested = _is_automation_request(prompt) if automation_override is None else (automation_override or _is_automation_request(prompt))
    app = None
    task = None
    created_source = None
    orchestrator = db.scalar(select(Agent).where(Agent.is_system.is_(True), Agent.status == "active"))

    # Conversational edits target an existing AI Board selected in the Chat composer.
    if payload.app_id:
        app = db.get(GeneratedApp, payload.app_id)
        if not app:
            raise HTTPException(status_code=404, detail="Selected AI Board not found")
        if app.status == "deleted":
            raise HTTPException(status_code=409, detail="This AI Board has been deleted")
        try:
            return await change_board(db, app, prompt)
        except NeedsAnswer as exc:
            db.rollback()
            return ask_about_board(exc, prompt, board=str(app.id))
        except Exception as exc:
            db.rollback()
            raise HTTPException(status_code=422, detail=f"Could not update AI Board: {str(exc)[:700]}") from exc

    if board_requested:
        try:
            app = await app_creation_service.create(
                db, prompt=prompt, source_ids=list(payload.source_ids),
                created_by_agent_id=orchestrator.id if orchestrator else None,
            )
            db.commit()
            db.refresh(app)
        except NeedsAnswer as exc:
            db.rollback()
            return ask_about_board(exc, prompt, schedule=automation_requested)
        except Exception as exc:
            db.rollback()
            raise HTTPException(status_code=422, detail=f"Could not create AI Board: {str(exc)[:700]}") from exc

        sources = list(db.scalars(select(DataSource).where(
            DataSource.id.in_([UUID(value) for value in (app.source_ids or [])]), DataSource.status == "active"
        ))) if app.source_ids else []
        # Pass only safe schemas and IDs to the workflow planner; connector secrets stay encrypted.
        resource_context = [{"id": str(source.id), "name": source.name, "kind": source.kind,
                             "schema": source.schema_json or {}} for source in sources]
        if (app.app_spec or {}).get("storage", {}).get("managed"):
            # The board's own store: agents write rows with app_record_upsert(app_id=...).
            columns = [c.get("name") for c in ((sources[0].schema_json or {}).get("tables") or [{}])[0].get("columns", [])
                       if c.get("name") not in {"id", "created_at", "updated_at"}] if sources else []
            resource_context.insert(0, {"kind": "ai_board", "app_id": str(app.id), "name": app.name, "fields": columns,
                                        "how_to_write": f"call app_record_upsert with app_id={app.id}, records=[{{...one object per row with fields {columns}...}}] and match_field='link' if present"})
        managed_app_ids = [str(app.id)] if (app.app_spec or {}).get("storage", {}).get("managed") else []
        workspace_ids = [str(source.id) for source in sources if source.kind == "workspace"]
        tool_scopes = {
            **{name: {"source_ids": workspace_ids} for name in
               ("workspace_records_list", "workspace_record_upsert", "workspace_record_delete")},
            **{name: {"app_ids": managed_app_ids} for name in
               ("app_record_list", "app_record_upsert", "app_record_delete")},
        }
        if automation_requested:
            try:
                # A new board is filled right away, then refreshed on its schedule.
                task = await plan_submission_service.submit(
                    db, prompt, timezone_name=payload.timezone, run_now=True, retain_memory=payload.retain_memory,
                    resource_context=resource_context, tool_scopes=tool_scopes, trigger=_chat_trigger(payload, app_id=str(app.id), decision=decision),
                )
                app.created_by_task_id = task.id
                db.add(AppLineage(app_id=app.id, task_id=task.id, relation_type="derived_from", details={"via": "chat_workflow"}))
                for agent_id in task.agent_ids or []:
                    try:
                        db.add(AppLineage(app_id=app.id, agent_id=UUID(str(agent_id)), relation_type="connected_to", details={"via": "chat_workflow"}))
                    except (ValueError, TypeError):
                        continue
                db.commit()
                planning_error = None
            except Exception as exc:
                db.rollback()
                task = None
                planning_error = str(exc)[:500]
        else:
            planning_error = None

        db.refresh(app)
        response = {
            "kind": "board_and_workflow" if task else "board",
            "message": f"Created {app.name}. Storage: {(app.app_spec or {}).get('storage', {}).get('backend', 'external_source')}.",
            "app": serialize_app(app),
            "task": {"id": str(task.id), "status": task.status, "agent_ids": task.agent_ids,
                     "schedule_id": str(task.schedule_id) if task.schedule_id else None,
                     "approval_count": len(list(db.scalars(select(ApprovalRequest).where(ApprovalRequest.task_id == task.id, ApprovalRequest.status == "pending"))))} if task else None,
            "planning_error": planning_error,
        }
        return response

    try:
        selected_sources = list(db.scalars(select(DataSource).where(DataSource.id.in_(payload.source_ids), DataSource.status == "active"))) if payload.source_ids else []
        if len(selected_sources) != len(set(payload.source_ids)):
            raise HTTPException(status_code=400, detail="One or more selected data sources are inactive or missing.")
        resource_context = [{"id": str(source.id), "name": source.name, "kind": source.kind,
                             "schema": source.schema_json or {}} for source in selected_sources]
        workspace_ids = [str(source.id) for source in selected_sources if source.kind == "workspace"]
        tool_scopes = {name: {"source_ids": workspace_ids} for name in
                       ("workspace_records_list", "workspace_record_upsert", "workspace_record_delete")}
        task = await plan_submission_service.submit(
            db, prompt, timezone_name=payload.timezone, run_now=None, retain_memory=payload.retain_memory,
            resource_context=resource_context, tool_scopes=tool_scopes, trigger=_chat_trigger(payload, decision=decision),
        )
        approvals = list(db.scalars(select(ApprovalRequest).where(ApprovalRequest.task_id == task.id)))
        db.commit()
        waiting = sum(1 for item in approvals if item.status == "pending")
        message = ({"queued": "Job started. Follow it in Executions; the result appears here and in Deliveries.",
                    "scheduled": "Job scheduled. It runs at the planned time; you will get a notification.",
                    "needs_configuration": f"This job needs setup first: {task.error or 'connect the required integrations'}.",
                    }.get(task.status) or (f"Job planned. {waiting} approval(s) are waiting for you in Approvals." if waiting
                                           else "Job planned."))
        return {
            "kind": "workflow", "message": message,
            "task": {"id": str(task.id), "status": task.status, "agent_ids": task.agent_ids,
                     "schedule_id": str(task.schedule_id) if task.schedule_id else None,
                     "approval_count": sum(1 for item in approvals if item.status == "pending")},
        }
    except Exception as exc:
        db.rollback()
        from agentoodle.overseer.ethics import EthicsRefusal

        if isinstance(exc, EthicsRefusal):
            return {"kind": "answer", "message": f"I won't do this: it conflicts with the platform's ethics rules "
                                                 f"(rule {exc.verdict.get('rule')}). {exc.verdict.get('reason', '')}",
                    "refused": exc.verdict}
        raise HTTPException(status_code=422, detail=f"Could not plan this request: {str(exc)[:700]}") from exc
