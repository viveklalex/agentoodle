"""Web search settings (engines, API keys, saved websites) and a test console."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from agentoodle.db import get_db
from agentoodle.security import require_api_key
from agentoodle.services.audit import record_audit
from agentoodle.web import service as web

router = APIRouter(prefix="/api/v1/web-search", tags=["web-search"], dependencies=[Depends(require_api_key)])


class WebConfigIn(BaseModel):
    enabled: dict[str, bool] | None = None
    searxng_url: str | None = None
    nutch_url: str | None = None
    sites: list[dict[str, Any]] | None = None
    secrets: dict[str, str] | None = None  # write-only: {"brave": "...", "tavily": "..."}; "" removes


class WebTestIn(BaseModel):
    kind: str = "search"  # search | collect | wikipedia | fetch | crawl
    query: str = ""
    location: str | None = None
    max_pages: int = 3


@router.get("")
def get_config(db: Session = Depends(get_db)):
    return web.public_config(db)


@router.put("")
def put_config(payload: WebConfigIn, db: Session = Depends(get_db)):
    patch = payload.model_dump(exclude_none=True)
    try:
        out = web.save_config(db, patch)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    record_audit(db, "web_search.configured", "settings", "web_search",
                 {k: (list(v) if k == "secrets" else v) for k, v in patch.items()})  # key names only, never values
    db.commit()
    return out


@router.post("/test")
async def test(payload: WebTestIn):
    if payload.kind == "collect":
        from agentoodle.web.collect import collect

        return await collect(payload.query, None, None, 24 * 7, 10)
    if payload.kind == "wikipedia":
        return await web.wikipedia_search(payload.query, 5)
    if payload.kind == "fetch":
        return await web.web_fetch(payload.query, 3000)
    if payload.kind == "crawl":
        return await web.web_crawl(payload.query, payload.max_pages)
    return await web.web_search(payload.query, 8)
