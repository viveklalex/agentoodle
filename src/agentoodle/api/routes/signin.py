"""One-click sign-in for apps (integrations/signin.py): start it, come back from the app's page, and see how it ended."""
from __future__ import annotations

import html
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from agentoodle.db import get_db
from agentoodle.integrations import signin
from agentoodle.security import require_api_key

router = APIRouter(prefix="/api/v1/signin", tags=["signin"])


class Start(BaseModel):
    catalog_id: str = ""
    url: str = ""                      # any other app with an MCP address
    title: str = ""
    connection: UUID | None = None     # sign in again
    new_key: bool = False              # the owner wants to put in another key of their own


class Key(BaseModel):
    issuer: str
    file: str = ""                     # the .json file the maker's page gave
    client_id: str = ""
    client_secret: str = ""
    page: str = ""                     # where the key was made: every app that sends the owner there uses this key


def _app(db: Session, ask: Start) -> dict[str, Any]:
    import re
    from urllib.parse import urlsplit

    from agentoodle.models import IntegrationConnection
    from agentoodle.plugins.catalog import CATALOG

    conn = db.get(IntegrationConnection, ask.connection) if ask.connection else None
    if ask.connection and (conn is None or not (conn.config or {}).get("url")):
        raise HTTPException(404, "This connection was not made by signing in")
    wanted = conn.provider if conn else ask.catalog_id
    entry = next((e for e in CATALOG if e["id"] == wanted and e.get("signin") is not None), None)
    if entry:
        return {"id": entry["id"], "name": entry["name"], "title": entry["title"], "description": entry["description"], "url": entry["config"]["url"], **entry["signin"]}
    if conn:
        return {"id": conn.provider, "name": conn.namespace.rsplit("_", 1)[0], "title": conn.name, "url": conn.config["url"]}
    if not ask.url:
        raise HTTPException(404, "This app has no one-click sign-in")
    host = urlsplit(ask.url).hostname or ""
    title = ask.title.strip()[:120] or host
    name = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")[:28] or "app"
    return {"id": f"own-{name}"[:40], "name": name if name[0].isalpha() else f"app_{name}", "title": title, "url": ask.url.strip()}


@router.post("/start", dependencies=[Depends(require_api_key)])
async def start(ask: Start, request: Request, db: Session = Depends(get_db)):
    app = _app(db, ask)
    try:
        said = await signin.start(db, app, str(request.base_url), again=ask.connection, new_key=ask.new_key)
    except signin.SignInError as exc:
        raise HTTPException(400, str(exc)) from exc
    if said.get("needs_key"):
        said["needs_key"].update({"title": app["title"], **(app.get("key_page") or {})})
    elif app.get("key_page"):
        said["own_key"] = app["key_page"].get("wrong") or "The key you made belongs to one account. If the app refuses, use the account that made the key."
    return said


@router.post("/key", dependencies=[Depends(require_api_key)])
def keep_key(key: Key, db: Session = Depends(get_db)):
    try:
        signin._keep_key(db, key.issuer.rstrip("/"), {**signin.owners_key(key.file, key.client_id, key.client_secret), "page": key.page})
    except signin.SignInError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True}


@router.get("/keys", dependencies=[Depends(require_api_key)])
def keys(db: Session = Depends(get_db)):
    return {"keys": signin.owners_keys(db)}


@router.delete("/key", dependencies=[Depends(require_api_key)])
def forget_key(issuer: str, db: Session = Depends(get_db)):
    if not signin.forget_key(db, issuer):
        raise HTTPException(404, "This key is already deleted")
    return keys(db)


@router.get("/ended", dependencies=[Depends(require_api_key)])
def ended(state: str):
    return signin.ended(state)


@router.get("/callback", response_class=HTMLResponse)
async def callback(state: str = "", code: str = "", iss: str = "", error: str = "", db: Session = Depends(get_db)):
    """The app's page sends the person here. No key is asked for: the one-time state is the proof that Agentoodle started this."""
    how = await signin.finish(db, state, code, iss, error)
    good = how["status"] == "connected"
    head = f"{html.escape(how['name'])} is connected" if good else "Not connected"
    said = "You can close this window. New entries are copied gently in the background." if good else html.escape(how["why"])
    return HTMLResponse(f"""<!doctype html><meta charset="utf-8"><title>{head}</title><meta name="viewport" content="width=device-width">
<style>body{{font:16px system-ui;display:grid;place-items:center;min-height:100vh;margin:0;background:#f6f8fb;color:#1c2733}}main{{max-width:26rem;padding:2rem;text-align:center}}h1{{font-size:1.3rem}}</style>
<main><h1>{head}</h1><p>{said}</p></main>{'<script>setTimeout(()=>window.close(),1500)</script>' if good else ''}""",
                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
