"""Telegram owner channel: pairing, everything out, approvals / feedback / chat in, strangers refused."""
import asyncio
import uuid

from sqlalchemy import select

from agentoodle.db import SessionLocal
from agentoodle.models import ApprovalRequest, IntegrationConnection, Task
from agentoodle.overseer import telegram_channel as tc
from agentoodle.overseer.models import OverseerMessage


class FakeTelegram:
    def __init__(self):
        self.inbox: list[dict] = []
        self.sent: list[dict] = []
        self.answers: list[dict] = []
        self.offsets: list = []
        self._uid = 1

    def push(self, update: dict) -> None:
        update["update_id"] = self._uid
        self._uid += 1
        self.inbox.append(update)

    async def call(self, method, params=None, files=None):
        params = params or {}
        if method == "getUpdates":
            self.offsets.append(params.get("offset"))
            out = [u for u in self.inbox if u["update_id"] >= int(params.get("offset") or 0)]
            return out, 1.0
        if method == "sendMessage":
            self.sent.append(params)
            return {"message_id": len(self.sent)}, 1.0
        if method == "answerCallbackQuery":
            self.answers.append(params)
            return True, 1.0
        raise AssertionError(method)


def _msg(chat_id, text):
    return {"message": {"message_id": 1, "chat": {"id": chat_id, "type": "private", "first_name": "Owner"}, "from": {"id": chat_id}, "text": text, "date": 1}}


def _conn(db):
    c = IntegrationConnection(provider="telegram", name="@bot", namespace=f"telegram_{uuid.uuid4().hex[:6]}", account={"username": "bot"})
    db.add(c)
    db.commit()
    return c


def test_owner_channel_end_to_end(monkeypatch):
    tg = FakeTelegram()

    async def fake_answer(db, text, thread="main", reply_to=None):
        db.add(OverseerMessage(thread=thread, role="owner", text=text, read=True))
        db.add(OverseerMessage(thread=thread, role="overseer", text=f"echo: {text}"))
        db.commit()
        return {"reply": f"echo: {text}"}

    monkeypatch.setattr("agentoodle.overseer.chat.answer", fake_answer)
    with SessionLocal() as db:
        conn = _conn(db)
        assert tc.public(conn)["enabled"] is False                         # off by default
        assert not tc.enabled_connections(db)
        tc.enable(db, conn, True)
        db.commit()
        code = tc.public(conn)["pair_code"]
        assert code and tc.enabled_connections(db)

        # a stranger cannot pair or command; their message is stored as an ordinary message
        tg.push(_msg(111, "/start WRONG"))
        tg.push(_msg(111, "/status"))
        asyncio.run(tc.step(db, conn, tg))
        assert not tc.public(conn)["paired"] and not tg.sent

        # the owner pairs with the code shown in the UI
        tg.push(_msg(42, f"/start {code}"))
        asyncio.run(tc.step(db, conn, tg))
        assert tc.public(conn)["paired"] and tc.cfg(conn)["chat_id"] == 42 and "Linked" in tg.sent[-1]["text"]

        # everything goes out: an Overseer message, a finished job, an approval with buttons
        db.add(OverseerMessage(thread="briefing", role="overseer", text="Morning: 3 jobs ran.", initiated=True))
        t = Task(prompt="summarise repo", agent_ids=[], status="completed", result={"final_output": "Done: 12 modules."})
        from datetime import datetime, timezone
        t.finished_at = datetime.now(timezone.utc)
        db.add(t)
        db.flush()
        from agentoodle.models import Agent
        a = Agent(name="writer", role="w", lifecycle_type="persistent", status="active")
        db.add(a)
        db.flush()
        req = ApprovalRequest(task_id=t.id, agent_id=a.id, request_type="hitl_tool", resource_name="Permission: DELETE: C:/x.txt",
                              permission="review", description="writer asks to delete C:/x.txt", status="pending",
                              requested_by="agent:writer", payload={})
        db.add(req)
        db.commit()
        n = len(tg.sent)
        asyncio.run(tc.step(db, conn, tg))
        out = tg.sent[n:]
        texts = "\n".join(m["text"] for m in out)
        assert "Morning: 3 jobs ran." in texts and "Done: 12 modules." in texts and "DELETE: C:/x.txt" in texts
        card = next(m for m in out if "reply_markup" in m)
        approve = card["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        assert all(m["chat_id"] == 42 for m in out)
        # nothing is sent twice
        n = len(tg.sent)
        asyncio.run(tc.step(db, conn, tg))
        assert len(tg.sent) == n

        # a button press from another chat is refused; from the owner it decides the request
        tg.push({"callback_query": {"id": "q1", "data": approve, "message": {"chat": {"id": 111}}}})
        asyncio.run(tc.step(db, conn, tg))
        db.refresh(req)
        assert req.status == "pending" and tg.answers[-1]["text"] == "Not authorised."
        tg.push({"callback_query": {"id": "q2", "data": approve, "message": {"chat": {"id": 42}}}})
        asyncio.run(tc.step(db, conn, tg))
        db.refresh(req)
        assert req.status == "approved" and "telegram" in req.decided_by

        # feedback and conversation
        tg.push(_msg(42, "/feedback shorter briefings please"))
        tg.push(_msg(42, "what are you doing?"))
        asyncio.run(tc.step(db, conn, tg))
        asyncio.run(tc.step(db, conn, tg))
        assert db.scalar(select(OverseerMessage).where(OverseerMessage.thread == "feedback")).text == "shorter briefings please"
        assert any("echo: what are you doing?" in m["text"] for m in tg.sent)
        tg.push(_msg(42, "/status"))
        asyncio.run(tc.step(db, conn, tg))
        assert "Agentoodle is running" in tg.sent[-1]["text"]

        # switching it off stops the channel; the normal sync takes the bot back
        tc.enable(db, conn, False)
        db.commit()
        assert not tc.enabled_connections(db)


def test_ordinary_sync_yields_to_the_owner_channel():
    from agentoodle.integrations.platform import service

    with SessionLocal() as db:
        conn = _conn(db)
        tc.enable(db, conn, True)
        db.commit()
        r = asyncio.run(service.sync(db, conn))
        assert r["ok"] and "your channel" in r["note"]


def test_messages_to_the_owner_need_no_approval_others_do(monkeypatch):
    from agentoodle.hitl import controller as hitl
    from agentoodle.overseer import guardian

    with SessionLocal() as db:
        conn = _conn(db)
        tool = f"int__{conn.namespace}__send_message"
        assert not tc.is_owner_destination(db, tool, {"text": "hi"})          # channel off: normal rules
        tc.enable(db, conn, True)
        tc._save(db, conn, chat_id=42)
        db.commit()
        assert tc.is_owner_destination(db, tool, {"text": "hi"})              # no chat = the owner
        assert tc.is_owner_destination(db, tool, {"chat_id": "42", "text": "hi"})
        assert not tc.is_owner_destination(db, tool, {"chat_id": "999", "text": "hi"})
        assert hitl.effective_tool_policy(db, None, tool, {"text": "hi"})[0] == "never"
        ok, _ = guardian.check_agent_tool(db, None, tool, {"text": "hi"})
        assert ok
        from agentoodle.integrations.platform import service
        assert service.default_chat(db, conn) == "42"


def test_owner_links_a_chat_that_wrote_to_the_bot_in_one_click():
    from agentoodle.models import IntegrationItem

    with SessionLocal() as db:
        conn = _conn(db)
        tc.enable(db, conn, True)
        db.add(IntegrationItem(connection_id=conn.id, namespace=conn.namespace, external_id="77:1", item_type="message",
                               container_id="77", container_name="Owner", author="owner", text="/start", direction="in",
                               occurred_at=tc._now(), raw={}, extracted_at=tc._now()))
        db.commit()
        assert [k["id"] for k in tc.known_chats(db, conn)] == ["77"]
        try:
            tc.link_chat(db, conn, "999")                       # a chat that never wrote to the bot: refused
            raise AssertionError("should refuse")
        except ValueError:
            pass
        tc.link_chat(db, conn, "77")
        db.commit()
        assert tc.public(conn)["paired"] and tc.cfg(conn)["welcome"]
        fake = FakeTelegram()
        asyncio.run(tc.step(db, conn, fake))
        assert any("Linked" in m["text"] for m in fake.sent) and not tc.cfg(conn)["welcome"]


def test_a_broken_line_repeats_nothing_and_the_mood_follows_the_message():
    from datetime import timedelta

    from agentoodle.timeutil import now

    class Breaks(FakeTelegram):
        async def call(self, method, params=None, files=None):
            if method == "sendMessage" and "second" in params["text"] and self.broken:
                raise RuntimeError("no connection")
            return await super().call(method, params, files)
    tg = Breaks()
    tg.broken = True
    with SessionLocal() as db:
        conn = _conn(db)
        tc._save(db, conn, enabled=True, chat_id=5, welcome=False, events="approvals", last_poll=now().isoformat(),
                 msg_at=now().isoformat(), sent_ids=[f"h:{r}" for r in db.scalars(select(ApprovalRequest.id).where(ApprovalRequest.status == "pending"))])
        for n, (text, refs) in enumerate((("first: well done", {"mood": "🎉"}), ("second", {}))):
            db.add(OverseerMessage(thread="apps", role="overseer", text=text, refs=refs, created_at=now() + timedelta(seconds=n + 1)))
        db.commit()
        try:
            asyncio.run(tc.step(db, conn, tg))
        except RuntimeError:
            db.rollback()
        tg.broken = False
        asyncio.run(tc.step(db, conn, tg))
        texts = [s["text"] for s in tg.sent]
        assert [t for t in texts if "first" in t or t == "🎉" or "second" in t] == ["first: well done", "🎉", "second"]
        conn.status = "disconnected"
        db.commit()
