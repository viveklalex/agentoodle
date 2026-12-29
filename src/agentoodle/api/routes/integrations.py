"""Integration memory platform API: connect apps (Telegram), sync, extract, browse, permissions, activity lineage."""
from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentoodle.db import get_db
from agentoodle.integrations.platform import apps, service
from agentoodle.evomind.storage import EvoAssertion, EvoEdge, EvoEntity, EvoNamespace, EvoNamespacePermission
from agentoodle.models import (
    ActivityEvent, Agent, IntegrationConnection, IntegrationCredential, IntegrationItem,
)
from agentoodle.security import require_api_key
from agentoodle.services.audit import record_audit

router = APIRouter(prefix="/api/v1/integrations", tags=["integrations"], dependencies=[Depends(require_api_key)])


class TelegramConnect(BaseModel):
    bot_token: str
    name: str = ""
    mode: str = "on_demand"
    sync_interval_seconds: int = 300
    actor: str = "dashboard-user"


class ConnectionUpdate(BaseModel):
    name: str | None = None
    mode: str | None = None
    sync_interval_seconds: int | None = None
    only_read: bool | None = None      # agents may look, and change nothing in this account
    status: str | None = None          # connected | paused
    bot_token: str | None = None       # rotate credential
    actor: str = "dashboard-user"


class Wishes(BaseModel):
    own: str | None = Field(default=None, max_length=2000)    # the owner's words: what to tell them, and what not
    forget: bool = False                                      # drop what was learned from their reactions


@router.get("/dropped")
def dropped(db: Session = Depends(get_db)):
    """What is connected but not reached at the moment."""
    from agentoodle.integrations import drops

    return drops.listed(db)


@router.get("/wishes")
def wishes(db: Session = Depends(get_db)):
    """What the watcher over the connected apps knows about what matters to the owner."""
    from agentoodle.overseer.watch import taste

    t = taste(db)
    return {"own": t.get("own") or "", "note": t.get("note") or "", "reactions": len(t.get("examples") or [])}


@router.put("/wishes")
def set_wishes(payload: Wishes, db: Session = Depends(get_db)):
    from agentoodle.overseer.watch import set_taste

    set_taste(db, **({"own": payload.own.strip()} if payload.own is not None else {}),
              **({"note": "", "examples": [], "learned_from": 0, "reactions": 0} if payload.forget else {}))
    db.commit()
    return wishes(db)


class AccessChange(BaseModel):
    agent_ids: list[UUID]
    permission: str = "read"           # read | write
    actor: str = "dashboard-user"


class SendRequest(BaseModel):
    chat_id: str
    text: str
    actor: str = "dashboard-user"


def _refresh_tools(db: Session) -> None:
    from agentoodle.tools.gateway import tool_gateway

    tool_gateway.refresh_custom_tools(db)


@router.get("/providers")
def providers():
    return list(service.PROVIDERS.values())


@router.get("")
def list_connections(db: Session = Depends(get_db)):
    rows = db.scalars(select(IntegrationConnection).where(IntegrationConnection.status != "disconnected")
                      .order_by(IntegrationConnection.created_at.asc()))
    return [service.connection_out(db, conn) for conn in rows]


@router.post("/telegram/connect")
async def connect_telegram(payload: TelegramConnect, db: Session = Depends(get_db)):
    conn = await service.connect_telegram(db, payload.bot_token, payload.name, payload.mode, payload.sync_interval_seconds,
                                          actor=payload.actor)
    _refresh_tools(db)
    return service.connection_out(db, conn)


@router.get("/{ref}")
def get_connection(ref: str, db: Session = Depends(get_db)):
    return service.connection_out(db, service.get_connection(db, ref))


@router.patch("/{ref}")
async def update_connection(ref: str, payload: ConnectionUpdate, db: Session = Depends(get_db)):
    conn = service.get_connection(db, ref)
    changes: dict[str, Any] = {}
    if payload.name is not None:
        conn.name = payload.name.strip() or conn.name
        changes["name"] = conn.name
    if payload.mode in {"on_demand", "sync"}:
        conn.mode = changes["mode"] = payload.mode
    if payload.sync_interval_seconds:
        conn.sync_interval_seconds = changes["sync_interval_seconds"] = max(30, min(payload.sync_interval_seconds, 86400))
    if payload.only_read is not None:
        db.refresh(conn, ["config"])
        conn.config = {**(conn.config or {}), "only_read": payload.only_read}
        changes["only_read"] = payload.only_read
    if payload.status in {"connected", "paused"}:
        conn.status = changes["status"] = payload.status
    if payload.bot_token:
        from agentoodle.integrations.platform.telegram import TelegramClient, TelegramError

        try:
            me, _ = await TelegramClient(payload.bot_token.strip()).call("getMe")
        except TelegramError as exc:
            raise HTTPException(400, f"Telegram rejected the token: {exc}") from None
        if me.get("id") != conn.account.get("bot_id"):
            raise HTTPException(400, "That token belongs to a different bot; connect it as a new integration instead")
        service._store_secret(db, conn, payload.bot_token.strip())
        changes["credential"] = "rotated"
    service.log_activity(db, conn, "configure", conn.namespace, actor_type="user", actor=payload.actor, details=changes,
                         message=f"{payload.actor} updated {conn.namespace}: {', '.join(changes) or 'no changes'}")
    record_audit(db, "integration.updated", "integration_connection", str(conn.id), changes, actor_type="user", actor_id=payload.actor)
    db.commit()
    return service.connection_out(db, conn)


class OwnerChannel(BaseModel):
    enabled: bool
    events: str = "all"            # all | essential (messages and approvals only)
    unpair: bool = False
    link_chat_id: str | None = None   # link a chat that already wrote to the bot (one click in the UI)


@router.post("/{ref}/owner-channel")
def owner_channel(ref: str, payload: OwnerChannel, db: Session = Depends(get_db)):
    """Tick "Enable communication": the Overseer talks to the owner on this Telegram bot (pair with the code shown)."""
    from agentoodle.overseer import telegram_channel

    conn = service.get_connection(db, ref)
    if conn.provider != "telegram":
        raise HTTPException(400, "Only Telegram connections can be the owner channel")
    if payload.unpair:
        telegram_channel.unpair(db, conn)
    if payload.link_chat_id:
        try:
            telegram_channel.link_chat(db, conn, payload.link_chat_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    telegram_channel.enable(db, conn, payload.enabled, payload.events if payload.events in {"all", "essential"} else "all")
    record_audit(db, "integration.owner_channel", "integration_connection", str(conn.id),
                 {"enabled": payload.enabled, "events": payload.events, "linked_chat": payload.link_chat_id}, actor_type="user", actor_id="dashboard-user")
    db.commit()
    return service.connection_out(db, conn)


@router.delete("/{ref}")
async def disconnect(ref: str, purge: bool = False, actor: str = "dashboard-user", db: Session = Depends(get_db)):
    """Disconnect: delete the credential and revoke every agent. purge=true also deletes stored items and graph memory."""
    from agentoodle.plugins.service import revoke_tools

    conn = service.get_connection(db, ref)
    ended_there = None
    if apps.is_app(conn):
        ended_there = await apps.disconnected(db, conn)
    for cred in db.scalars(select(IntegrationCredential).where(IntegrationCredential.connection_id == conn.id)):
        db.delete(cred)
    holder_ids = []
    for p in db.scalars(select(EvoNamespacePermission).where(EvoNamespacePermission.namespace == conn.namespace)):
        try:
            holder_ids.append(UUID(str(p.agent_id)))
        except ValueError:
            pass
    for agent in db.scalars(select(Agent).where(Agent.id.in_(holder_ids))) if holder_ids else []:
        revoke_tools(db, agent, service.tool_names(conn))
    for perm in db.scalars(select(EvoNamespacePermission).where(EvoNamespacePermission.namespace == conn.namespace)):
        perm.status = "revoked"
    purged = {}
    if purge:
        purged["items"] = db.query(IntegrationItem).filter(IntegrationItem.connection_id == conn.id).delete()
        purged["memory_nodes"] = db.query(EvoAssertion).filter(EvoAssertion.namespace == conn.namespace).delete()
    conn.status = "disconnected"
    service.log_activity(db, conn, "disconnect", conn.namespace, actor_type="user", actor=actor, details={"purge": purge, **purged},
                         message=f"{actor} disconnected {conn.namespace}{' and purged its data' if purge else ''}")
    record_audit(db, "integration.disconnected", "integration_connection", str(conn.id), {"purge": purge, **purged},
                 actor_type="user", actor_id=actor)
    db.commit()
    _refresh_tools(db)
    return {"namespace": conn.namespace, "status": "disconnected", "ended_at_the_app": ended_there, **purged}


@router.post("/{ref}/sync")
async def sync_now(ref: str, actor: str = "dashboard-user", db: Session = Depends(get_db)):
    conn = service.get_connection(db, ref)
    return await service.sync(db, conn, actor_type="user", actor=actor)


@router.post("/{ref}/extract")
async def extract_now(ref: str, limit: int = 30, actor: str = "dashboard-user", db: Session = Depends(get_db)):
    conn = service.get_connection(db, ref)
    return await service.extract(db, conn, limit=max(1, min(limit, 200)), actor_type="user", actor=actor)


@router.get("/{ref}/items")
def items(ref: str, q: str = "", chat: str | None = None, limit: int = 50, db: Session = Depends(get_db)):
    conn = service.get_connection(db, ref)
    result = service.search(db, conn, q, chat, limit)
    result["chats"] = service.chats(db, conn)
    return result


@router.post("/{ref}/send")
async def send(ref: str, payload: SendRequest, db: Session = Depends(get_db)):
    conn = service.get_connection(db, ref)
    return await service.send(db, conn, payload.chat_id, payload.text, actor_type="user", actor=payload.actor)


@router.get("/{ref}/graph")
def graph(ref: str, limit: int = 150, db: Session = Depends(get_db)):
    conn = service.get_connection(db, ref)
    rows = db.execute(
        select(EvoAssertion, EvoEntity.canonical_name)
        .join(EvoEntity, EvoEntity.entity_id == EvoAssertion.entity_id)
        .where(EvoAssertion.namespace == conn.namespace, EvoAssertion.status == "validated")
        .order_by(EvoAssertion.recorded_at.desc())
        .limit(max(1, min(limit, 500)))
    ).all()
    ids = {a.assertion_id for a, _ in rows}
    edges = list(db.scalars(select(EvoEdge).where(EvoEdge.source_id.in_(ids), EvoEdge.target_id.in_(ids)))) if ids else []
    return {"namespace": conn.namespace,
            "nodes": [{"id": a.assertion_id, "type": a.kind, "label": (a.metadata_json or {}).get("label") or name,
                       "entity_type": (a.value_json or {}).get("type") if isinstance(a.value_json, dict) else None,
                       "mentions": (a.metadata_json or {}).get("mentions", 1),
                       "source_items": (a.metadata_json or {}).get("external_ids", [])[:20],
                       "created_at": a.recorded_at} for a, name in rows],
            "edges": [{"source": e.source_id, "target": e.target_id, "relationship": e.relationship,
                       "source_message": (e.metadata_json or {}).get("external_id")} for e in edges]}


@router.get("/{ref}/activity")
def activity(ref: str, limit: int = 100, action: str | None = None, db: Session = Depends(get_db)):
    conn = service.get_connection(db, ref)
    stmt = select(ActivityEvent).where(ActivityEvent.connection_id == conn.id)
    if action:
        stmt = stmt.where(ActivityEvent.action == action)
    rows = db.scalars(stmt.order_by(ActivityEvent.created_at.desc()).limit(max(1, min(limit, 500))))
    agents = {a.id: a.name for a in db.scalars(select(Agent))}
    return [{"id": str(r.id), "action": r.action, "target": r.target, "status": r.status, "latency_ms": r.latency_ms,
             "actor_type": r.actor_type, "actor": r.actor, "agent": agents.get(r.agent_id) if r.agent_id else None,
             "agent_id": str(r.agent_id) if r.agent_id else None, "task_id": str(r.task_id) if r.task_id else None,
             "trace_id": r.trace_id, "details": r.details, "created_at": r.created_at} for r in rows]


@router.get("/{ref}/lineage")
def lineage(ref: str, db: Session = Depends(get_db)):
    """Where this integration's data flows: API host → namespace → agents (reads/sends) → jobs."""
    conn = service.get_connection(db, ref)
    rows = db.execute(select(ActivityEvent.action, ActivityEvent.agent_id, ActivityEvent.task_id, ActivityEvent.target,
                             func.count(), func.max(ActivityEvent.created_at))
                      .where(ActivityEvent.connection_id == conn.id)
                      .group_by(ActivityEvent.action, ActivityEvent.agent_id, ActivityEvent.task_id, ActivityEvent.target)).all()
    agents = {a.id: a.name for a in db.scalars(select(Agent))}
    flows = [{"action": r[0], "agent": agents.get(r[1]) if r[1] else None, "agent_id": str(r[1]) if r[1] else None,
              "task_id": str(r[2]) if r[2] else None, "target": r[3], "count": r[4], "last_at": r[5]} for r in rows]
    return {"namespace": conn.namespace, "provider": conn.provider, "api_host": urlsplit(conn.config.get("url") or "").netloc or conn.name if apps.is_app(conn) else service.TelegramClient("0:x").host, "flows": flows}


@router.post("/{ref}/access/grant")
def grant_access(ref: str, payload: AccessChange, db: Session = Depends(get_db)):
    conn = service.get_connection(db, ref)
    names = []
    for agent_id in payload.agent_ids:
        agent = db.get(Agent, agent_id)
        if agent:
            service.grant(db, conn, agent, "write" if payload.permission == "write" else "read", payload.actor)
            names.append(agent.name)
    db.commit()
    return {"namespace": conn.namespace, "granted": names, "permission": payload.permission}


@router.post("/{ref}/access/revoke")
def revoke_access(ref: str, payload: AccessChange, db: Session = Depends(get_db)):
    conn = service.get_connection(db, ref)
    names = []
    for agent_id in payload.agent_ids:
        agent = db.get(Agent, agent_id)
        if agent:
            service.revoke(db, conn, agent, payload.actor)
            names.append(agent.name)
    db.commit()
    return {"namespace": conn.namespace, "revoked": names}


@router.get("/namespaces/all")
def namespaces(db: Session = Depends(get_db)):
    out = []
    for ns in db.scalars(select(EvoNamespace).order_by(EvoNamespace.created_at)):
        nodes = db.scalar(select(func.count()).select_from(EvoAssertion).where(EvoAssertion.namespace == ns.name, EvoAssertion.status == "validated")) or 0
        out.append({"name": ns.name, "kind": ns.kind, "description": ns.description, "memory_nodes": nodes,
                    "agents": service.agents_with_access(db, ns.name)})
    return out
