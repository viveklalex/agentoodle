"""Owner channel over Telegram: when "Enable communication" is ticked on a Telegram connection, the Overseer talks
to the owner there end to end, 24/7 (it runs inside the Overseer's own loop).

Out: everything the Overseer says (all threads), approval requests (Overseer class-C proposals and agents' HITL /
filesystem-permission requests) with Approve / Reject buttons, finished and failed jobs, and investigation results.
In: the owner's messages go to the Overseer chat (it answers here), /feedback records feedback, the buttons decide
approvals, /status reports what is running.

Security: only the ONE chat that pairs with the code shown in the Agentoodle UI is the owner. Updates from any other
chat are stored as normal integration messages and can never approve or command anything.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.timeutil import aware as _aware, now as _now

logger = logging.getLogger("agentoodle.overseer.telegram")
KEY = "owner_channel"
MAX_TEXT = 3900
PAGE_LOOKS = timedelta(seconds=10)        # the chat page asks every three seconds how far its job is


def cfg(conn) -> dict[str, Any]:
    return dict((conn.config or {}).get(KEY) or {})


def _save(db: Session, conn, **changes: Any) -> dict[str, Any]:
    c = {**cfg(conn), **changes}
    conn.config = {**(conn.config or {}), KEY: c}          # reassign: JSON columns track whole-value changes
    db.flush()
    return c


def enable(db: Session, conn, on: bool, events: str = "all") -> dict[str, Any]:
    c = cfg(conn)
    if on:
        changes: dict[str, Any] = {"enabled": True, "events": events}
        if not c.get("chat_id"):
            changes["pair_code"] = c.get("pair_code") or secrets.token_hex(3).upper()
        changes["since"] = c.get("since") or _now().isoformat()      # history before enabling is not replayed
        return _save(db, conn, **changes)
    return _save(db, conn, enabled=False)


WELCOME = ("Linked. This chat is now Agentoodle's channel to you: you will get its messages, approvals and results "
           "here.\nCommands: /status, /feedback <text>, or just write what you want.")


def known_chats(db: Session, conn, limit: int = 5) -> list[dict[str, Any]]:
    """Private chats that have written to this bot (newest first): the owner can link one of them in one click."""
    from agentoodle.models import IntegrationItem

    rows = db.execute(select(IntegrationItem.container_id, IntegrationItem.container_name, IntegrationItem.occurred_at)
                      .where(IntegrationItem.connection_id == conn.id, IntegrationItem.direction == "in")
                      .order_by(IntegrationItem.occurred_at.desc()).limit(200)).all()
    out, seen = [], set()
    for cid, name, at in rows:
        if not cid or cid in seen or str(cid).startswith("-"):     # negative ids are groups/channels, not a person
            continue
        seen.add(cid)
        out.append({"id": str(cid), "name": name or str(cid), "last": at.isoformat() if at else None})
        if len(out) >= limit:
            break
    return out


def link_chat(db: Session, conn, chat_id: str) -> dict[str, Any]:
    """The owner (signed in to Agentoodle) links a chat that already wrote to the bot. Only such chats qualify."""
    chosen = next((k for k in known_chats(db, conn, limit=50) if k["id"] == str(chat_id)), None)
    if chosen is None:
        raise ValueError("That chat has not written to this bot; send it any message first")
    now = _now().isoformat()                # start the feed now: a backlog from before linking is not replayed
    return _save(db, conn, chat_id=int(chosen["id"]), chat_name=chosen["name"], pair_code=None,
                 since=now, msg_at=now, task_at=now, inv_at=now, welcome=True)


def unpair(db: Session, conn) -> dict[str, Any]:
    return _save(db, conn, chat_id=None, chat_name=None, pair_code=secrets.token_hex(3).upper())


def public(conn) -> dict[str, Any]:
    c = cfg(conn)
    return {"enabled": bool(c.get("enabled")), "paired": bool(c.get("chat_id")), "chat_name": c.get("chat_name"),
            "pair_code": c.get("pair_code") if not c.get("chat_id") else None, "events": c.get("events", "all"),
            "last_out": c.get("last_out"), "last_in": c.get("last_in"), "last_poll": c.get("last_poll"), "error": c.get("error")}


def enabled_connections(db: Session) -> list:
    from agentoodle.models import IntegrationConnection

    return [c for c in db.scalars(select(IntegrationConnection).where(IntegrationConnection.provider == "telegram",
                                                                      IntegrationConnection.status.in_(["connected", "error"])))
            if cfg(c).get("enabled")]


def is_owner_destination(db: Session, tool_name: str, args: dict[str, Any] | None) -> bool:
    """A Telegram send that goes to the owner's own linked chat (or names no chat, which then means the owner):
    messages to the owner are always allowed; messages to anyone else still need approval."""
    from agentoodle.models import IntegrationConnection

    if not (tool_name.startswith("int__") and tool_name.split("__")[-1] in {"send_message", "send_file"}):
        return False
    ns = tool_name.split("__")[1]
    conn = db.scalar(select(IntegrationConnection).where(IntegrationConnection.namespace == ns))
    owner = cfg(conn).get("chat_id") if conn is not None and cfg(conn).get("enabled") else None
    if not owner:
        return False
    chat = str((args or {}).get("chat_id") or "").strip()
    return chat in {"", str(owner)}


def owner_chat(conn) -> str | None:
    c = cfg(conn)
    return str(c["chat_id"]) if c.get("enabled") and c.get("chat_id") else None


# ------------------------------------------------------------------------------------------------ outbound
def _since(c: dict[str, Any], key: str) -> datetime:
    raw = c.get(key) or c.get("since")
    try:
        return _aware(datetime.fromisoformat(raw)) if raw else _now()
    except ValueError:
        return _now()


def pending_outbound(db: Session, conn) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """What should go to the owner now, and the cursor values after sending it."""
    from agentoodle.cognition.models import Investigation
    from agentoodle.models import ApprovalRequest, Task
    from agentoodle.overseer.models import OverseerMessage, OverseerProposal

    c = cfg(conn)
    out: list[dict[str, Any]] = []
    cur: dict[str, Any] = {}
    sent = set(c.get("sent_ids") or [])
    # 1. everything the Overseer says (its replies to Telegram messages included)
    t = _since(c, "msg_at")
    msgs = list(db.scalars(select(OverseerMessage).where(OverseerMessage.role == "overseer", OverseerMessage.created_at > t)
                           .order_by(OverseerMessage.created_at).limit(20)))
    for m in msgs:
        head = "" if m.thread in {"telegram", "main"} else f"[{m.thread}] "
        out.append({"text": m.text if m.thread in {"apps", "together"} else (f"🛰 {head.strip()}\n" if head else "") + m.text, "upto": {"msg_at": _aware(m.created_at).isoformat()},
                    "mood": str((m.refs or {}).get("mood") or ""),
                    **({"buttons": [("👍 Useful", f"w:{m.id}:1"), ("👎 Not important", f"w:{m.id}:0")]} if (m.refs or {}).get("watch") or (m.refs or {}).get("thought") else {})})
    if msgs:
        cur["msg_at"] = _aware(msgs[-1].created_at).isoformat()
    # 2. approvals the owner must decide
    for p in db.scalars(select(OverseerProposal).where(OverseerProposal.status == "awaiting_approval").limit(20)):
        if f"p:{p.id}" in sent:
            continue
        out.append({"id": f"p:{p.id}", "text": f"🔐 Approval needed (class {p.permission_class or '?'}, risk {p.risk or '?'})\n"
                                               f"{p.action}: {p.target}\n\n{p.reason or ''}",
                    "buttons": [("✅ Approve", f"a:{p.id}:1"), ("❌ Reject", f"a:{p.id}:0")]})
    for r in db.scalars(select(ApprovalRequest).where(ApprovalRequest.status == "pending").limit(20)):
        if f"h:{r.id}" in sent:
            continue
        out.append({"id": f"h:{r.id}", "text": f"🔐 {r.requested_by or 'An agent'} asks permission\n{r.resource_name}\n\n"
                                               f"{r.description or ''}",
                    "buttons": [("✅ Approve", f"h:{r.id}:1"), ("❌ Reject", f"h:{r.id}:0")]})
    from agentoodle.overseer import invitations

    out += invitations.outbound(db, sent)
    if c.get("events", "all") == "all":
        # 3. jobs that finished
        t = _since(c, "task_at")
        tasks = list(db.scalars(select(Task).where(Task.finished_at.is_not(None), Task.finished_at > t)
                                .order_by(Task.finished_at).limit(10)))
        for n, task in enumerate(tasks):
            begun = task.trigger_json or {}
            if begun.get("session_id") and not begun.get("read") and _aware(task.finished_at) > _now() - PAGE_LOOKS:      # whoever has the chat open is about to see it there
                tasks = tasks[:n]
                break
            icon = "✅" if task.status == "completed" else "⚠️"
            if begun.get("told_there") or begun.get("read") or begun.get("quiet"):            # answered where it was asked, or nothing to tell
                continue
            answer = str((task.result or {}).get("final_output") or task.error or "")
            head = f"👁 {begun.get('schedule_name')}" if begun.get("type") == "watch" and task.status == "completed" else f"{icon} Job {task.status}: {task.prompt[:200]}"
            out.append({"text": f"{head}\n\n{answer}", "upto": {"task_at": _aware(task.finished_at).isoformat()}})
        if tasks:
            cur["task_at"] = _aware(tasks[-1].finished_at).isoformat()
        # 4. investigations (child agents) that finished
        t = _since(c, "inv_at")
        invs = list(db.scalars(select(Investigation).where(Investigation.finished_at.is_not(None), Investigation.finished_at > t)
                               .order_by(Investigation.finished_at).limit(10)))
        for inv in invs:
            finds = "\n".join(f"• {f.get('title')}" for f in inv.findings or [] if isinstance(f, dict))
            out.append({"text": f"🔎 Investigation {inv.status}: {inv.title}\n{inv.outcome or ''}\n{finds}", "upto": {"inv_at": _aware(inv.finished_at).isoformat()}})
        if invs:
            cur["inv_at"] = _aware(invs[-1].finished_at).isoformat()
    return out, cur


async def _send(client, chat_id: int, item: dict[str, Any]) -> None:
    text = item["text"]
    chunks = [text[i:i + MAX_TEXT] for i in range(0, len(text), MAX_TEXT)] or [""]
    for n, chunk in enumerate(chunks):
        params: dict[str, Any] = {"chat_id": chat_id, "text": chunk, "disable_web_page_preview": True}
        if item.get("buttons") and n == len(chunks) - 1:
            params["reply_markup"] = {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in item["buttons"]]] if not item.get("rows") else [[{"text": t, "callback_data": d}] for t, d in item["buttons"]]}
        await client.call("sendMessage", params)
    if item.get("mood"):                    # an emoji alone in a message is played as an animation
        try:
            await client.call("sendMessage", {"chat_id": chat_id, "text": item["mood"], "disable_notification": True})
        except Exception:  # noqa: BLE001 - what matters was said
            logger.info("the emoji after a message was not sent")


# ------------------------------------------------------------------------------------------------ inbound
def _decide(db: Session, data: str, chat_id: int) -> str:
    from agentoodle.hitl import controller as hitl
    from agentoodle.models import ApprovalRequest
    from agentoodle.overseer import guardian

    kind, ref, yes = (data.split(":") + ["", "", ""])[:3]
    approve = yes == "1"
    try:
        if kind == "a":
            res = guardian.decide_approval(db, uuid.UUID(ref), f"telegram:{chat_id}", approve, "decided on Telegram")
            db.commit()
            return f"{'Approved' if approve else 'Rejected'} ({res.get('status', 'done')})."
        if kind == "w":
            from agentoodle import together
            from agentoodle.overseer.models import OverseerMessage
            from agentoodle.overseer.watch import react

            message = db.get(OverseerMessage, uuid.UUID(ref))
            if message is not None and (thought := (message.refs or {}).get("thought")):
                return together.react(db, uuid.UUID(thought), approve)
            return react(db, uuid.UUID(ref), approve)
        if kind == "h":
            req = db.get(ApprovalRequest, uuid.UUID(ref))
            if req is None:
                return "That request no longer exists."
            hitl.decide_hitl(db, req, "approve" if approve else "reject", f"owner (telegram:{chat_id})", "decided on Telegram")
            db.commit()
            return f"{'Approved' if approve else 'Rejected'}: {req.resource_name}"
    except (LookupError, ValueError) as exc:
        db.rollback()
        return f"Could not apply: {exc}"
    return "Unknown action."


def _status_text(db: Session) -> str:
    from sqlalchemy import func

    from agentoodle.cognition.models import Investigation
    from agentoodle.models import ApprovalRequest, Task
    from agentoodle.overseer.models import OverseerProposal

    def n(stmt) -> int:
        return db.scalar(stmt) or 0
    running = n(select(func.count()).select_from(Task).where(Task.status.in_(["queued", "running"])))
    inv = n(select(func.count()).select_from(Investigation).where(Investigation.status.in_(["running", "waiting", "awaiting_approval"])))
    appr = n(select(func.count()).select_from(OverseerProposal).where(OverseerProposal.status == "awaiting_approval")) + \
        n(select(func.count()).select_from(ApprovalRequest).where(ApprovalRequest.status == "pending"))
    day = n(select(func.count()).select_from(Task).where(Task.finished_at > _now() - timedelta(days=1)))
    return (f"Agentoodle is running.\nJobs queued/running: {running}\nJobs finished in 24 h: {day}\n"
            f"Investigations active: {inv}\nApprovals waiting for you: {appr}")


async def _spoken(db: Session, client, chat_id: int, sound: dict[str, Any]) -> str:
    """What the owner said in a voice message. "" when it could not be written down: then they are told why, never left without a word."""
    from agentoodle.perception import register, voice

    if not register.is_on(db, "voice"):
        why = "Voice messages are switched off. You can switch them on in Agentoodle: Knowledge, Memory, Context."
    else:
        try:
            text = await asyncio.to_thread(voice.written, await client.file(sound["file_id"]), "." + (str(sound.get("mime_type") or "audio/ogg").split("/")[-1].split(";")[0]))
            register.alive(db, "voice", True, "the last voice message was written down")
            db.commit()
            if text:
                await client.call("sendMessage", {"chat_id": chat_id, "text": f"I heard: “{text}”"})
                return text
            why = "I could not hear any words in it."
        except Exception as exc:  # noqa: BLE001 - said to the owner, and on the line of the source
            logger.warning("a voice message was not written down: %s", type(exc).__name__)
            why = str(exc)[:300] or "It could not be written down."
            register.alive(db, "voice", False, why)
            db.commit()
    await client.call("sendMessage", {"chat_id": chat_id, "text": f"I could not listen to this. {why}"})
    return ""


async def handle_update(db: Session, conn, update: dict[str, Any], client) -> bool:
    """True when the update belonged to the owner channel (handled here); False = an ordinary message to store."""
    from agentoodle.cognition import memory as mem
    from agentoodle.overseer import chat

    c = cfg(conn)
    owner = c.get("chat_id")
    if "callback_query" in update:
        q = update["callback_query"]
        chat_id = ((q.get("message") or {}).get("chat") or {}).get("id")
        if not owner or chat_id != owner:
            await client.call("answerCallbackQuery", {"callback_query_id": q["id"], "text": "Not authorised."})
            return True
        data = str(q.get("data") or "")
        if data.startswith("i:"):                          # an invitation (invitations.py)
            from agentoodle.overseer import invitations

            try:
                reply, choose = invitations.pressed(db, *data.split(":")[1:3])
                db.commit()
            except (LookupError, ValueError) as exc:
                db.rollback()
                reply, choose = f"Could not apply: {exc}", []
            await client.call("answerCallbackQuery", {"callback_query_id": q["id"], "text": reply[:190]})
            await _send(client, chat_id, {"text": reply, "buttons": choose, "rows": True})
            _save(db, conn, last_in=_now().isoformat())
            return True
        reply = _decide(db, data, chat_id)
        await client.call("answerCallbackQuery", {"callback_query_id": q["id"], "text": reply[:190]})
        await client.call("sendMessage", {"chat_id": chat_id, "text": reply})
        _save(db, conn, last_in=_now().isoformat())
        return True
    msg = update.get("message") or {}
    chat_id = (msg.get("chat") or {}).get("id")
    text = str(msg.get("text") or "").strip()
    sound = msg.get("voice") or msg.get("audio")
    if chat_id and chat_id == owner and sound and not text:
        text = await _spoken(db, client, chat_id, sound)
        if not text:
            return False                     # they were told why; the message is kept as before
    if not chat_id or not text:
        return False
    if not owner:
        code = text.split()[-1].upper() if text.split() else ""
        if text.startswith(("/start", "/link")) and c.get("pair_code") and secrets.compare_digest(code, c["pair_code"]):
            from agentoodle.integrations.platform.telegram import chat_name

            _save(db, conn, chat_id=chat_id, chat_name=chat_name(msg.get("chat") or {}), pair_code=None, last_in=_now().isoformat())
            db.commit()
            await client.call("sendMessage", {"chat_id": chat_id, "text": WELCOME})
            return True
        if text.split()[0] in {"/start", "/link"} and len(text.split()) == 1 and c.get("pair_code"):   # no code: say how
            await client.call("sendMessage", {"chat_id": chat_id, "text": (
                "Almost there. To link this chat to your Agentoodle, either click \"Link this chat\" on the "
                "Telegram card in Agentoodle (Integrations), or send /start followed by the code shown there.")})
            return False                     # still stored as an ordinary message: the chat then shows up to link
        return False
    if chat_id != owner:
        return False
    _save(db, conn, last_in=_now().isoformat())
    if text.startswith("/status"):
        await client.call("sendMessage", {"chat_id": chat_id, "text": _status_text(db)})
        return True
    if text.startswith("/feedback"):
        body = text[len("/feedback"):].strip()
        if body:
            mem.record(db, "owner:telegram", "owner.feedback", mem.scrub(body), {"via": "telegram"}, severity=2)
            from agentoodle.overseer.models import OverseerMessage

            db.add(OverseerMessage(thread="feedback", role="owner", text=body, read=False, refs={"via": "telegram"}))
            db.commit()
        await client.call("sendMessage", {"chat_id": chat_id, "text": "Thanks — feedback recorded." if body else "Usage: /feedback <what to change>"})
        return True
    if text.startswith(("/start", "/link")):
        await client.call("sendMessage", {"chat_id": chat_id, "text": "Already linked."})
        return True
    # anything else is a conversation with the Overseer; its reply goes out with the next outbound pass
    await chat.answer(db, text, thread="telegram")
    return True


# ------------------------------------------------------------------------------------------------ loop
async def step(db: Session, conn, client=None) -> dict[str, int]:
    from agentoodle.integrations.platform import service
    from agentoodle.integrations.platform.telegram import TelegramClient

    client = client or TelegramClient(service.credential(db, conn))
    stats = {"in": 0, "out": 0}
    state = service.sync_state(db, conn)
    params: dict[str, Any] = {"timeout": 0, "limit": 50,
                              "allowed_updates": ["message", "edited_message", "channel_post", "callback_query"]}
    if state.cursor:
        params["offset"] = int(state.cursor)
    updates, _ = await client.call("getUpdates", params)
    for u in updates or []:
        state.cursor = str(int(u["update_id"]) + 1)
        try:
            handled = await handle_update(db, conn, u, client)
        except Exception as exc:  # noqa: BLE001 — one bad update never stops the channel
            logger.warning("telegram update failed: %s", exc)
            db.rollback()
            handled = True
        if not handled:
            service._store_update(db, conn, u)                      # ordinary messages are still kept as before
        stats["in"] += 1
    prev = cfg(conn)
    last = prev.get("last_poll")
    if prev.get("error") or not last or (_now() - datetime.fromisoformat(last)).total_seconds() > 60:
        _save(db, conn, last_poll=_now().isoformat(), error=None)   # reached Telegram: an old network error is over
    db.commit()
    c = cfg(conn)
    if c.get("chat_id") and c.get("welcome"):
        await client.call("sendMessage", {"chat_id": c["chat_id"], "text": WELCOME})
        c = _save(db, conn, welcome=False, last_out=_now().isoformat())
        db.commit()
    if c.get("chat_id"):
        items, cur = pending_outbound(db, conn)
        sent = list(c.get("sent_ids") or [])
        for item in items:
            await _send(client, c["chat_id"], item)
            if item.get("id"):
                sent.append(item["id"])
            if item.get("invitation"):
                from agentoodle.overseer import invitations

                invitations.went_out(db, item)
            stats["out"] += 1
            _save(db, conn, **(item.get("upto") or {}), sent_ids=sent[-400:])       # at once: when the line breaks at the next one, nobody hears this one twice
            db.commit()
        if items or cur:
            _save(db, conn, **cur, sent_ids=sent[-400:], last_out=_now().isoformat() if items else c.get("last_out"), error=None)
            db.commit()
    return stats


async def run_forever(interval: float = 4.0) -> None:
    """Started by the Overseer: polls the owner channel(s) for as long as the Overseer lives."""
    from agentoodle.cognition import vitals
    from agentoodle.db import PlatformSession

    failing: dict[str, int] = {}
    while True:
        try:
            from agentoodle.overseer import killswitch

            if killswitch.is_engaged():                              # the owner stopped everything: stay silent
                await asyncio.sleep(interval)
                continue
            with PlatformSession() as db:
                for conn in enabled_connections(db):
                    try:
                        await step(db, conn)
                        if failing.pop(conn.namespace, None):
                            vitals.worked(db, "your Telegram channel")
                            db.commit()
                    except Exception as exc:  # noqa: BLE001
                        db.rollback()
                        _save(db, conn, error=str(exc)[:300])
                        failing[conn.namespace] = failing.get(conn.namespace, 0) + 1
                        if failing[conn.namespace] == 5:                # 20 seconds: whoever was invited hears it on the page then
                            from agentoodle.overseer import invitations

                            invitations.stuck(db, str(exc))
                        if failing[conn.namespace] % 15 == 0:           # a short drop is not worth a word
                            vitals.failed(db, "your Telegram channel", exc)
                        db.commit()
                        logger.warning("telegram channel %s: %s", conn.namespace, exc)
        except Exception:  # noqa: BLE001
            logger.exception("telegram channel loop failed")
        await asyncio.sleep(interval)
