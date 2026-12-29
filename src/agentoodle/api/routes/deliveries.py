"""Deliveries: what finished jobs produced, in one place, with a follow-up chat per job.

A delivery is one finished job (task). Recurring runs of the same schedule are grouped: the latest run is shown and
earlier runs are listed as history. Outputs are rendered inline in the UI (markdown, images, files, boards, analysis
results), and a follow-up message goes to Agentoodle with the job's output as context, so the decision engine
can answer, analyse, or start a new job from it.
"""
from __future__ import annotations

import mimetypes
import re
from urllib.parse import quote
from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, load_only, undefer
from sqlalchemy.orm.attributes import flag_modified

from agentoodle.api.routes.executions import TRIGGER_LABELS
from agentoodle.db import get_db
from agentoodle.mcp_servers.local_files import each
from agentoodle.models import ChatMessage, ChatSession, GeneratedApp, Task

router = APIRouter(prefix="/api/v1/deliveries", tags=["deliveries"])

FINISHED = ("completed", "completed_with_warnings", "failed", "partial", "cancelled", "stopped")
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}
FILE_KEYS = ("path", "file_path", "filename", "output_path", "destination")
_URL_IMG = re.compile(r"!\[[^\]]*\]\(([^)\s]+)\)")


def _workspace() -> Path:
    from agentoodle.api.routes.chat import _workspace_root

    return _workspace_root().resolve()


def _safe(rel: str) -> Path | None:
    root = _workspace()
    mapped = _outputs_rel(rel)
    if mapped:
        rel = mapped
    try:
        target = (root / rel.lstrip("/\\")).resolve() if not Path(rel).is_absolute() else Path(rel).resolve()
    except (OSError, ValueError):
        return None
    if target != root and root not in target.parents:
        return None
    return target if target.is_file() else None


def _artifacts(task: Task) -> dict[str, Any]:
    """Files written, boards touched and images referenced by the job's agents (from their tool calls)."""
    files: dict[str, dict[str, Any]] = {}
    boards: set[str] = set()
    root = _workspace()
    outputs = (task.result or {}).get("outputs") or []
    for out in outputs:
        for call in out.get("tools_used") or []:
            name = str(call.get("name") or "")
            args = call.get("arguments") or {}
            res = call.get("result") if isinstance(call.get("result"), dict) else {}
            if args.get("app_id"):
                boards.add(str(args["app_id"]))
            candidates: list[str] = []
            went = res.get("ok") is not False                             # a card opens a file: what was only tried has none
            if went and re.search(r"write|save|screenshot|export|create_file|move", name, re.I):
                candidates += [str(args[k]) for k in FILE_KEYS if isinstance(args.get(k), str)]
            candidates += [str(p) for p in (res.get("files_changed") or []) if isinstance(p, str)]
            # Files saved on the person's computer (outside the workspace): the tool reports the real path.
            on_pc = [str(res.get(k)) for k in ("path_on_computer",) if isinstance(res.get(k), str)]
            on_pc += [str(p) for k in ("saved", "saved_on_your_computer", "changed_in_its_place") if isinstance(res.get(k), list) for p in res[k]]
            action = str(args.get("action", "")).lower() if name.endswith("computer_files__files") else ""
            if went and "saved" not in res and action in {"write", "create", "append", "copy", "move", "save", "write_file"}:      # jobs from before the tool's own word was kept
                on_pc += [str(one.get("destination") or one.get("path") or "") for one in each(args)]
            if went and action == "move":
                for one in each(args):                                    # it is not there any more
                    gone = str(one.get("path") or "").replace("\\", "/").lower()
                    files = {k: f for k, f in files.items() if str(f["on_computer"] or k).replace("\\", "/").lower() != gone}
            for host_path in filter(None, on_pc):
                rel = _outputs_rel(host_path)
                if rel:                                                   # the person's folder can be looked into: no card for what is not there (any more), or is a folder
                    candidates.append(rel)
                    continue
                files[host_path] = {"path": host_path, "name": re.split(r"[\\/]", host_path.rstrip("/\\"))[-1],
                                    "bytes": None, "image": Path(host_path).suffix.lower() in IMAGE_EXT,
                                    "by": out.get("agent_name"), "on_computer": host_path}
            for cand in candidates:
                path = _safe(cand)
                if path is None:
                    continue
                rel = str(path.relative_to(root)).replace("\\", "/")
                files[rel] = {"path": rel, "name": path.name, "bytes": path.stat().st_size,
                              "image": path.suffix.lower() in IMAGE_EXT, "by": out.get("agent_name"),
                              "on_computer": _computer_path(rel)}
    text = str((task.result or {}).get("final_output") or "")
    images = [u for u in _URL_IMG.findall(text) if u.startswith(("http://", "https://"))]
    return {"files": list(files.values()), "boards": sorted(boards), "images": images}


_BRIEFS: dict[UUID, dict[str, Any]] = {}


def _title(task: Task) -> str:
    plan = task.plan_json or {}
    text = re.sub(r"\s+", " ", str(plan.get("summary") or task.prompt or "")).strip()
    return text[:90] + ("…" if len(text) > 90 else "")


def _brief(task: Task, runs: int) -> dict[str, Any]:
    result = task.result or {}
    final = str(result.get("final_output") or task.error or "")
    return {"id": str(task.id), "title": _title(task), "status": task.status, "finished_at": task.finished_at,
            "created_at": task.created_at, "runs": runs, "schedule_id": str(task.schedule_id) if task.schedule_id else None,
            "trigger": TRIGGER_LABELS.get(said := (task.trigger_json or {}).get("type") or ("schedule" if task.schedule_id else "job"), said),
            "agents": len(result.get("outputs") or []), "preview": final[:240],
            "has_followup": bool(result.get("followup_session_id"))}


def _followup_sid(db: Session, task: Task) -> str | None:
    """One follow-up conversation per job: recurring runs of a schedule share it."""
    sid = (task.result or {}).get("followup_session_id")
    if sid or not task.schedule_id:
        return sid
    said = Task.result["followup_session_id"].as_string()
    return db.scalar(select(said).where(Task.schedule_id == task.schedule_id, func.coalesce(said, "") != "").order_by(Task.created_at.desc()).limit(1))


@router.get("")
def list_deliveries(limit: int = 60, q: str = "", db: Session = Depends(get_db)):
    rows = list(db.scalars(select(Task).options(load_only(Task.status, Task.schedule_id, Task.updated_at)).where(Task.status.in_(FINISHED)).order_by(Task.finished_at.desc().nullslast(), Task.created_at.desc())))
    stopped = [t.id for t in rows if t.status in {"cancelled", "stopped"}]
    delivered = set(db.scalars(select(Task.id).where(Task.id.in_(stopped), func.coalesce(Task.result["final_output"].as_string(), "") != ""))) if stopped else set()
    groups: dict[str, list[Task]] = {}
    for task in rows:
        if task.status in {"cancelled", "stopped"} and task.id not in delivered:
            continue  # stopped before delivering anything
        key = f"s:{task.schedule_id}" if task.schedule_id else f"t:{task.id}"
        groups.setdefault(key, []).append(task)
    shown = list(groups.values())[: None if q.strip() else max(1, min(limit, 200))]
    unread = [tasks[0].id for tasks in shown if _BRIEFS.get(tasks[0].id, {}).get("mark") != (tasks[0].updated_at, tasks[0].status)]
    held = list(db.scalars(select(Task).where(Task.id.in_(unread)).options(undefer("*")).execution_options(populate_existing=True))) if unread else []  # noqa: F841 - their results, read together
    items = []
    for tasks in shown:                                        # a finished job's card is made once; its results are long to read
        t = tasks[0]
        if _BRIEFS.get(t.id, {}).get("mark") != (t.updated_at, t.status):
            _BRIEFS[t.id] = {"mark": (t.updated_at, t.status), "card": _brief(t, 0)}
        items.append({**_BRIEFS[t.id]["card"], "runs": len(tasks)})
    if q.strip():
        needle = q.strip().casefold()
        items = [i for i in items if needle in (i["title"] + " " + i["preview"]).casefold()]
    return items[: max(1, min(limit, 200))]


@router.get("/files")
def delivery_file(path: str):
    target = _safe(path)
    if target is None:
        raise HTTPException(404, "File not found in the agent workspace")
    media = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    return FileResponse(target, media_type=media, filename=target.name, headers={"Content-Security-Policy": "sandbox"} if target.suffix.lower() == ".svg" else None,       # a drawing from the web can carry a program
                        content_disposition_type="inline" if media.startswith(("image/", "text/")) else "attachment")


def _host_outputs() -> str:
    import os
    return os.environ.get("AGENTOODLE_OUTPUT_DIR", "").strip().replace("\\", "/").rstrip("/")


def _outputs_rel(host_path: str) -> str | None:
    """A path inside the outputs folder on the computer -> the same file in the workspace (outputs/ is that folder)."""
    host, norm = _host_outputs(), host_path.replace("\\", "/")
    if host and norm.lower().startswith(host.lower() + "/"):
        return "outputs/" + norm[len(host) + 1:]
    return None


def _computer_path(rel: str) -> str | None:
    host = _host_outputs()
    return host + "/" + rel[len("outputs/"):] if host and rel.startswith("outputs/") else None


from agentoodle.files.preview import (
    DOCX_SUFFIXES,
    PPTX_SUFFIXES,
    SPREADSHEET_SUFFIXES,
    TEXT_KIND_MAP,
    read_docx_markdown,
    read_pptx_markdown,
    read_spreadsheet,
)

_TEXT_KINDS = TEXT_KIND_MAP


@router.get("/view")
async def view_file(path: str, offset: int = 0):
    """A file ready to show in the side viewer card: Excel (.xlsx/.xlsm) as interactive multi-sheet tables,
    CSV/TSV as interactive tables, Word/PowerPoint/Markdown rendered cleanly, PDF embedded or text-extracted,
    code/text paged, and images rendered directly. Works for both container workspace and host computer files."""
    offset = max(0, offset)
    rel = _outputs_rel(path) or path
    target = _safe(rel)
    suffix = Path(path).suffix.lower()
    if suffix in IMAGE_EXT:
        kind = "image"
    elif suffix in SPREADSHEET_SUFFIXES:
        kind = "spreadsheet"
    elif suffix in DOCX_SUFFIXES or suffix in PPTX_SUFFIXES:
        kind = "markdown"
    else:
        kind = _TEXT_KINDS.get(suffix, "pdf" if suffix == ".pdf" else "binary")
    if target is not None:
        out: dict[str, Any] = {
            "name": target.name,
            "kind": kind,
            "bytes": target.stat().st_size,
            "url": "/api/v1/deliveries/files?path=" + quote(rel),
            "on_computer": _computer_path(str(target.relative_to(_workspace())).replace("\\", "/")),
        }
        if kind == "spreadsheet":
            out.update(read_spreadsheet(target))
        elif suffix in DOCX_SUFFIXES:
            text = read_docx_markdown(target)
            out.update(_page(text[offset:offset + VIEW_PAGE], offset, len(text)))
        elif suffix in PPTX_SUFFIXES:
            text = read_pptx_markdown(target)
            out.update(_page(text[offset:offset + VIEW_PAGE], offset, len(text)))
        elif kind in {"markdown", "csv", "text"}:
            text = target.read_text(encoding="utf-8", errors="replace")
            out.update(_page(text[offset:offset + VIEW_PAGE], offset, len(text)))
        return out
    # Elsewhere on the person's computer: read it through the computer-files tool (desktop helper on the host).
    from agentoodle.integrations.mcp_bridge import mcp_bridge

    name = "mcp__computer_files__files"
    if name not in mcp_bridge.external_tools:
        raise HTTPException(503, "This file is on the computer, and the desktop helper (computer files) is not running.")
    if kind == "image":
        res = await mcp_bridge.call(name, {"action": "view", "path": path})
    else:   # the computer-files tool reads up to 40,000 characters a call: gather one viewer page
        res, parts, pos = None, [], offset
        while sum(map(len, parts)) < VIEW_PAGE:
            res = await mcp_bridge.call(name, {"action": "read", "path": path, "offset": pos, "max_chars": 40_000})
            if not isinstance(res, dict) or res.get("ok") is False:
                break
            parts.append(str(res.get("text") or res.get("content") or ""))
            if res.get("next_offset") is None or "offset" not in res:   # an older helper ignores offset: one part only
                break
            pos = res["next_offset"]
        if isinstance(res, dict) and res.get("ok") is not False:
            res = {**res, "text": "".join(parts)}
    if not isinstance(res, dict) or res.get("ok") is False:
        raise HTTPException(404, str((res or {}).get("error") if isinstance(res, dict) else res)[:300] or "File not found")
    out = {"name": re.split(r"[\\/]", path)[-1], "kind": kind, "on_computer": path}
    if kind == "image" and res.get("images"):
        img = res["images"][0]
        out["data_url"] = f"data:{img.get('mimeType') or img.get('mime_type') or 'image/png'};base64,{img.get('data')}"
    else:
        text = str(res.get("text") or res.get("content") or "")
        total = int(res.get("total_chars") or (offset + len(text)))
        if "offset" not in res and offset:   # older helper: it cannot page, so say so instead of repeating page one
            raise HTTPException(409, "Restart the desktop helper to read further into this file.")
        out.update(_page(text, offset, total))
        # Host-returned spreadsheets/docs/presentations arrive as clean Markdown tables; host PDFs as extracted text.
        if kind == "spreadsheet":
            out["kind"] = "markdown"
        elif kind in {"pdf", "binary"}:
            out["kind"] = "text"
    return out


@router.get("/{task_id}")
def get_delivery(task_id: UUID, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(404, "Job not found")
    result = task.result or {}
    history = []
    if task.schedule_id:
        history = [{"id": str(t.id), "status": t.status, "finished_at": t.finished_at,
                    "preview": str((t.result or {}).get("final_output") or t.error or "")[:160]}
                   for t in db.scalars(select(Task).where(Task.schedule_id == task.schedule_id, Task.status.in_(FINISHED))
                                       .order_by(Task.finished_at.desc().nullslast()).limit(30).options(undefer(Task.result)))]
    art = _artifacts(task)
    boards = [{"id": str(a.id), "name": a.name} for a in db.scalars(select(GeneratedApp).where(
        GeneratedApp.id.in_([UUID(b) for b in art["boards"]]), GeneratedApp.status != "deleted"))] if art["boards"] else []
    followup = []
    sid = _followup_sid(db, task)
    if sid:
        followup = [{"role": m.role, "content": m.content, "payload": m.payload, "created_at": m.created_at}
                    for m in db.scalars(select(ChatMessage).where(ChatMessage.session_id == UUID(sid)).order_by(ChatMessage.created_at))]
    runs = (db.scalar(select(func.count()).select_from(Task).where(Task.schedule_id == task.schedule_id, Task.status.in_(FINISHED)))
            if task.schedule_id else 1)
    return {**_brief(task, runs), "has_followup": bool(sid), "prompt": task.prompt, "error": task.error,
            "final_output": result.get("final_output") or "", "evaluation": result.get("evaluation"),
            "outputs": [{"agent": o.get("agent_name"), "role": o.get("role"), "output": o.get("output") or "",
                         "tools": [c.get("name") for c in o.get("tools_used") or []]} for o in result.get("outputs") or []],
            "files": art["files"], "images": art["images"], "boards": boards, "history": history,
            "followup_session_id": sid, "followup": followup}


class FollowUp(BaseModel):
    prompt: str = Field(min_length=1)


@router.post("/{task_id}/followup")
async def follow_up(task_id: UUID, payload: FollowUp, db: Session = Depends(get_db)):
    """Ask Agentoodle about this job's output (answer / analyse / start a new job)."""
    from agentoodle.api.routes.chat import chat
    from agentoodle.schemas import ChatRequest

    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(404, "Job not found")
    result = dict(task.result or {})
    sid = _followup_sid(db, task)
    if sid and db.get(ChatSession, UUID(sid)) is None:
        sid = None
    if not sid:
        session = ChatSession(title=f"Follow-up: {_title(task)}"[:150])
        db.add(session)
        db.flush()
        sid = str(session.id)
        result["followup_session_id"] = sid
        task.result = result
        flag_modified(task, "result")
        db.commit()
    final = str(result.get("final_output") or task.error or "(no output)")
    files = ", ".join(f["path"] for f in _artifacts(task)["files"])
    context = (f"This message is a follow-up about a finished job (id {task.id}, status {task.status}).\n"
               f"Original request: {task.prompt}\n"
               f"Job output:\n{final}" + (f"\nFiles the job wrote (workspace paths): {files}" if files else ""))
    return await chat(ChatRequest(prompt=payload.prompt, session_id=UUID(sid), context=context), db)


VIEW_PAGE = 400_000


def _page(text: str, offset: int, total: int) -> dict[str, Any]:
    end = offset + len(text)
    return {"content": text, "offset": offset, "total_chars": total, "next_offset": end if end < total else None}
