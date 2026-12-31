"""Server-Sent Events: push execution events to the UI as they are persisted."""
from __future__ import annotations

import asyncio
import hmac
import json
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from agentoodle.config import get_settings
from agentoodle.db import PlatformSession
from agentoodle.models import ExecutionEvent

router = APIRouter(prefix="/api/v1/events", tags=["events"])


def _fetch(since: datetime, limit: int = 100) -> list[dict]:
    with PlatformSession() as db:
        rows = db.scalars(select(ExecutionEvent).where(ExecutionEvent.created_at > since)
                          .order_by(ExecutionEvent.created_at).limit(limit)).all()
        return [{"id": str(r.id), "task_id": str(r.task_id) if r.task_id else None,
                 "agent_id": str(r.agent_id) if r.agent_id else None, "event_type": r.event_type,
                 "level": r.level, "message": r.message, "created_at": r.created_at.isoformat()} for r in rows]


@router.get("/stream")
async def stream(request: Request, api_key: str | None = Query(default=None), task_id: str | None = None):
    # EventSource cannot send headers, so the optional API key may come as a query parameter.
    expected = get_settings().api_key
    supplied = request.headers.get("x-api-key") or api_key
    if expected and not (supplied and hmac.compare_digest(supplied, expected)):
        raise HTTPException(status_code=401, detail="Invalid or missing API key")

    async def gen():
        since = datetime.now(timezone.utc) - timedelta(seconds=2)
        yield "retry: 5000\n\n"
        idle = 0
        while not await request.is_disconnected():
            try:
                events = await asyncio.to_thread(_fetch, since)
            except Exception:  # database hiccup: keep the stream alive
                events = []
            for event in events:
                ts = datetime.fromisoformat(event["created_at"])
                since = max(since, ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc))
                if task_id and event["task_id"] != task_id:
                    continue
                yield f"event: execution\ndata: {json.dumps(event)}\n\n"
            idle = 0 if events else idle + 1
            if idle and idle % 15 == 0:
                yield ": keep-alive\n\n"
            await asyncio.sleep(1.0)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
