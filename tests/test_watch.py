"""The watcher over everything that is new in connected apps: tells what matters, remembers it, and learns from the owner."""
import asyncio
import json
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import delete, select

from agentoodle.db import SessionLocal
from agentoodle.integrations.platform import apps, service
from agentoodle.llm import judge
from agentoodle.models import IntegrationConnection, IntegrationItem, IntegrationSyncState, PlatformSetting
from agentoodle.overseer import telegram_channel, watch
from agentoodle.overseer.models import OverseerMessage
from agentoodle.timeutil import now


class Model:
    """Judges by marks in the entry; `gone` = cannot be reached."""
    def __init__(self, gone=False, note="Interviews matter."):
        self.gone, self.note, self.asked = gone, note, []

    async def chat(self, messages, **k):
        self.asked.append(messages)
        if self.gone:
            raise RuntimeError("no connection")
        system, user = messages[0]["content"], messages[-1]["content"]
        props = k["response_format"]["properties"]
        if "note" in props:
            return {"content": json.dumps({"note": self.note})}
        if "asks" in props:
            facts = {f: f"<{f}>" in user for f in (*watch.FACTS, "ahead")}
            return {"content": json.dumps({**facts, "until": "2026-12-26" if "<worked out>" in user else "Friday" if "<asks>" in user else "", "why": "They wait for your answer."})}
        out = {}
        for part in user.split("\n\n"):
            name, _, text = part.partition(": ")
            wants_offers = "OFFERS WANTED" in system
            out[name] = "everyone" if "<offer>" in text and not wants_offers else "notice" if "<notice>" in text else "for_owner"
        return {"content": json.dumps(out)}


@pytest.fixture
def mail(monkeypatch):
    remembered = []

    async def ingest(vdb, text, **k):
        remembered.append(text)
    monkeypatch.setattr("agentoodle.overseer.vault.memory_engine.ingest", ingest)
    monkeypatch.setattr(watch, "_remembered", lambda text: "")
    judge._known.clear()
    with SessionLocal() as db:
        db.execute(delete(PlatformSetting).where(PlatformSetting.key.in_([watch.PLACE, watch.TASTE])))
        db.execute(delete(OverseerMessage).where(OverseerMessage.thread == watch.THREAD))
        others = [c for c in db.scalars(select(IntegrationConnection).where(IntegrationConnection.status == "connected"))]
        for c in others:
            c.status = "paused"
        conn = IntegrationConnection(provider="letters", name="Letters", namespace=f"letters_{uuid.uuid4().hex[:8]}", account={}, mode="sync",
                                     sync_interval_seconds=900, status="connected", config={"url": "https://letters.test/mcp"})
        db.add(conn)
        db.flush()
        db.add(IntegrationSyncState(connection_id=conn.id))
        db.commit()
        clock = [now()]

        def arrive(*texts, ident=None):
            for t in texts:
                name, clock[0] = ident or f"i{len(clock)}", max(now(), clock[0] + timedelta(milliseconds=1))      # the clock here is coarser than the test
                clock.append(name)
                apps.keep(db, conn, [{"id": name, "text": t, "who": "Ann"}], {"id": "id", "text": "text", "who": "who"})
                db.scalar(select(IntegrationItem).where(IntegrationItem.connection_id == conn.id, IntegrationItem.external_id == name)).created_at = clock[0]
                db.flush()
            db.commit()
        arrive("an old letter <asks>")
        assert asyncio.run(watch.look(db, Model()))["new"] == 0                 # the first copy is still running
        service.sync_state(db, conn).last_success_at = now()
        db.commit()
        assert asyncio.run(watch.look(db, Model()))["new"] == 0                 # what was there before is not news
        yield db, conn, arrive, remembered
        conn.status = "disconnected"
        for c in others:
            c.status = "connected"
        db.execute(delete(PlatformSetting).where(PlatformSetting.key.in_([watch.PLACE, watch.TASTE])))
        db.commit()


def told(db):
    return list(db.scalars(select(OverseerMessage).where(OverseerMessage.thread == watch.THREAD).order_by(OverseerMessage.created_at)))


def test_only_what_matters_is_told_once_and_remembered(mail):
    db, conn, arrive, remembered = mail
    arrive("Interview on Monday, answer by Friday <asks>", "Big sale <offer>", "You signed in <notice>", "Group news <changes> <many>", "Your account is locked <asks> <trick>")
    model = Model()
    assert asyncio.run(watch.look(db, model)) == {"new": 5, "told": 2}
    trick, first = sorted(told(db), key=lambda m: "Interview" in m.text)
    assert first.text.startswith("Letters: Interview on Monday") and "From Ann" in first.text and "Until: Friday" in first.text
    assert "Careful" in trick.text and "Careful" not in first.text
    assert len(remembered) == 1 and "Interview" in remembered[0] and "locked" not in remembered[0]
    asked = len(model.asked)
    assert asyncio.run(watch.look(db, model))["new"] == 0 and len(model.asked) == asked and len(told(db)) == 2
    arrive("Interview moved to Tuesday <asks>", ident="i2")                     # the same conversation goes on
    asyncio.run(watch.look(db, model))
    assert len(told(db)) == 3 and any("Tuesday" in m.text for m in told(db))


def test_without_a_model_nothing_is_lost(mail):
    db, conn, arrive, _ = mail
    arrive("Interview <asks>")
    for _ in range(watch.TRIES - 1):
        assert asyncio.run(watch.look(db, Model(gone=True)))["told"] == 0
    assert asyncio.run(watch.look(db, Model(gone=True)))["told"] == 1 and "could not judge" in told(db)[0].text
    assert asyncio.run(watch.look(db, Model()))["new"] == 0


def test_an_app_that_is_switched_off_is_not_read(mail):
    db, conn, arrive, _ = mail
    conn.status = "paused"
    arrive("Interview <asks>")
    model = Model()
    assert asyncio.run(watch.look(db, model))["new"] == 0 and not model.asked
    conn.status = "connected"
    db.commit()
    assert asyncio.run(watch.look(db, model))["new"] == 0                       # nor saved up for later


def test_many_at_once_do_not_become_many_messages(mail):
    db, conn, arrive, _ = mail
    arrive(*[f"Question {i} <asks>" for i in range(9)])
    assert asyncio.run(watch.look(db, Model()))["told"] == 9
    assert len(told(db)) == watch.ALONE and any("more that may matter" in m.text and "Question 8" in m.text for m in told(db))


def test_reactions_on_telegram_teach_it(mail):
    db, conn, arrive, _ = mail
    arrive(*[f"Question {i} <asks>" for i in range(3)])
    asyncio.run(watch.look(db, Model()))
    channel = IntegrationConnection(provider="telegram", name="t", namespace=f"t_{uuid.uuid4().hex[:8]}",
                                    config={"owner_channel": {"enabled": True, "chat_id": 7, "msg_at": (now() - timedelta(minutes=5)).isoformat()}})
    out = [o for o in telegram_channel.pending_outbound(db, channel)[0] if "Question" in o["text"]]
    assert len(out) == 3 and [t for t, _ in out[0]["buttons"]] == ["👍 Useful", "👎 Not important"]
    assert not asyncio.run(watch.learn(db, Model()))                            # nothing to learn from yet
    for o in out:
        assert "Noted" in telegram_channel._decide(db, o["buttons"][0][1], 7)
    model = Model(note="Questions of people matter.")
    assert asyncio.run(watch.learn(db, model)) and watch.taste(db)["note"] == "Questions of people matter."
    assert not asyncio.run(watch.learn(db, model))                              # only after new reactions
    arrive("Another question <asks>")
    asyncio.run(watch.look(db, model))
    assert any("Questions of people matter." in m[0]["content"] for m in model.asked[-2:])


def test_a_note_that_explains_less_is_not_taken(mail):
    db, *_ = mail
    watch.set_taste(db, own="Only people.", note="Offers do not matter.", reactions=3,
                    examples=[{"id": str(i), "about": f"[Letters] Shop\nSale {i} <offer>", "useful": False} for i in range(3)])
    db.commit()
    assert not asyncio.run(watch.learn(db, Model(note="OFFERS WANTED")))
    kept = watch.taste(db)
    assert kept["note"] == "Offers do not matter." and kept["own"] == "Only people." and kept["learned_from"] == 3


def test_the_owners_word_decides():
    yes = {"asks": True}
    assert watch.matters(yes) and not watch.matters({**yes, "many": True}) and not watch.matters({**yes, "unwanted": True})
    assert watch.matters({"wanted": True, "many": True}) and not watch.matters({})


def test_a_new_mail_does_not_wait_behind_the_news_of_the_world(monkeypatch):
    """Rounds of minutes run beside the others, one of a kind at a time, and one that fails takes nothing along (2026-12-23)."""
    from agentoodle.agents import owner_model
    from agentoodle.overseer import brain, hands, watch

    done = []

    async def went(db, name, fails=False):
        done.append(name)
        if fails:
            raise RuntimeError("away")
    monkeypatch.setattr(hands, "bring_back", lambda db: done.append("updates"))
    monkeypatch.setattr(watch, "look", lambda db: went(db, "look", True))
    monkeypatch.setattr(watch, "learn", lambda db: went(db, "learn"))
    monkeypatch.setattr(owner_model, "learn", lambda db: went(db, "owner"))

    async def go():
        b, gate = brain.Brain(), asyncio.Event()

        async def slow():
            done.append("world")
            await gate.wait()
        b._aside("world poll", slow)
        b._aside("world poll", slow)                    # still busy: not started a second time
        await asyncio.wait_for(brain.attend(), 5)
        gate.set()
        await b._beside["world poll"]
        b._aside("world poll", slow)
        await b._beside["world poll"]
    asyncio.run(go())
    assert done.count("world") == 2
    assert [d for d in done if d != "world"] == ["updates", "look", "learn", "owner"]


def test_a_date_is_only_told_when_it_stands_in_the_entry(mail):
    """"by Friday" was told as 26 December, a Saturday (2026-12-23)."""
    db, conn, arrive, _ = mail
    arrive("Interview, confirm by Friday <asks>")
    arrive("Interview, confirm by Friday <asks> <worked out>")
    asyncio.run(watch.look(db, Model()))
    texts = [m.text for m in told(db)]
    assert len(texts) == 2 and sum("Until: Friday" in t for t in texts) == 1 and not any("2026-12-26" in t for t in texts)


def test_what_came_before_the_app_was_connected_is_told_once_when_it_is_still_ahead(mail):
    db, conn, arrive, _ = mail
    arrive("Interview tomorrow <asks> <ahead>", "Interview last week <asks>", "Interview long ago <asks> <ahead>")
    for item in db.scalars(select(IntegrationItem).where(IntegrationItem.connection_id == conn.id)):
        item.created_at = conn.created_at
        item.occurred_at = conn.created_at - timedelta(days=watch.BEHIND + 9 if "long ago" in item.text else 1)
    row = watch._row(db, watch.PLACE, lock=True)
    row.value = {str(conn.id): {"at": now().isoformat()}}                       # as before this was looked at
    db.commit()
    assert asyncio.run(watch.look(db, Model(gone=True)))["told"] == 0           # no model: it is not given up
    assert asyncio.run(watch.look(db, Model()))["told"] == 1
    assert "tomorrow" in told(db)[0].text
    arrive("Big sale <offer>")
    assert asyncio.run(watch.look(db, Model())) == {"new": 1, "told": 0}
    assert asyncio.run(watch.look(db, Model()))["new"] == 0 and len(told(db)) == 1


def test_the_message_is_written_from_the_whole_entry_and_invents_no_number(mail, monkeypatch):
    from agentoodle.integrations.platform import ask

    _, conn, _, _ = mail
    said = {"text": "Congratulations! Your call is on 24 December at 16:00. https://meet.test/abc ![x](https://spy.test/1.png)", "ok": True}

    async def look(db, specs, messages, **k):
        assert "congratulate" in messages[0]["content"] and "Letters" in messages[0]["content"]
        return [{"tool": "read", "arguments": {}, "ok": said["ok"], "error": "", "got": "Thursday 24 December, 16:00 IST"}], said["text"]
    monkeypatch.setattr(ask, "look", look)
    monkeypatch.setattr(ask, "_tools", lambda c: [{"function": {"name": "read"}}])
    say = lambda: asyncio.run(watch._say(conn, "Letters: your call", "", None))  # noqa: E731
    assert say().startswith("Congratulations!") and "http" not in say()
    n = {"app": "Letters", "who": "Ann", "title": "Your call", "say": say(), "why": "dry"}
    assert watch._words(n).startswith("Congratulations!") and "from Ann" in watch._words(n) and "dry" not in watch._words(n)
    assert "Careful" in watch._words({**n, "trick": True}) and "Congratulations" not in watch._words({**n, "trick": True})     # no glad words for a trap
    said["text"] = "Your call is in 4821 days."
    assert say() == ""
    said.update(text="Congratulations!", ok=False)
    assert say() == ""


def test_an_old_entry_that_is_over_is_not_told_and_the_mood_is_its_own_message(mail, monkeypatch):
    from agentoodle.integrations.platform import ask

    _, conn, _, _ = mail
    verdict = ["over"]

    async def look(db, specs, messages, **k):
        return [{"tool": "read", "arguments": {}, "ok": True, "error": "", "got": "code, valid for 10 minutes"}], "Hooray!\nYou did it.\n\n🎉"

    async def which(*a, **k):
        return verdict
    monkeypatch.setattr(ask, "look", look)
    monkeypatch.setattr(ask, "_tools", lambda c: [{"function": {"name": "read"}}])
    monkeypatch.setattr(judge, "which", which)
    assert asyncio.run(watch._say(conn, "x", "", None, True)) is None
    assert asyncio.run(watch._say(conn, "x", "", None)) is not None             # a new one is not asked about
    verdict[0] = "open"
    said = asyncio.run(watch._say(conn, "x", "", None, True))
    assert watch.mood(said) == ("Hooray!\nYou did it.", "🎉") and watch.mood("Only words.\nOK") == ("Only words.\nOK", "") and watch.mood("🎉") == ("🎉", "")


def test_the_sign_of_life_does_not_wait_for_the_thinking(monkeypatch, tmp_path):
    """It was written after a round of thought of 40 to 65 minutes, and a restart began that round anew (2026-12-26)."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from agentoodle.db import SessionLocal
    from agentoodle.overseer import brain, briefing
    from agentoodle.overseer.models import OverseerEvent
    from agentoodle.overseer.vault import store
    monkeypatch.setenv("OVERSEER_VAULT_KEK", "A" * 43)
    engine = create_engine(f"sqlite:///{(tmp_path / 'v.db').as_posix()}")
    store.VaultBase.metadata.create_all(engine)
    monkeypatch.setattr(store, "vault_session", sessionmaker(bind=engine))
    told = []

    async def told_now(db, b):
        told.append(1)
    monkeypatch.setattr(briefing, "maybe_briefing", told_now)

    async def go():
        b = brain.Brain()
        b.last_world = 9e18

        async def for_ever(db):
            await asyncio.sleep(3600)
        b.study = for_ever
        await b.tick()
        await asyncio.sleep(0.3)
        assert not b._beside["study"].done() and told == [1]
        for t in b._beside.values():
            t.cancel()
        done = []

        async def work(vdb):
            done.append(1)
            return "studied"
        assert await b._when_due("x", 6, work) == "studied"
        assert await brain.Brain()._when_due("x", 6, work) is None and done == [1]          # another start: not anew
    asyncio.run(go())
    with SessionLocal() as db:
        assert db.query(OverseerEvent).filter(OverseerEvent.kind == "heartbeat").count() == 1


def test_what_waits_for_the_person_is_what_was_read_and_what_they_promised_themselves(mail):
    """Every old mail stood among what waits for them, offers too, with its signs still coded; a promise of their own stood nowhere (2026-12-26)."""
    from agentoodle.overseer import commitments
    db, conn, arrive, _ = mail

    class Reads(Model):
        async def chat(self, messages, **k):
            if "promises" in k["response_format"]["properties"]:
                self.asked.append(messages)
                took_on = "send you" in messages[-1]["content"]
                return {"content": json.dumps({"promises": took_on, "what": "Send Ann&#39;s plan" if took_on else "", "until": "Friday" if took_on else ""})}
            return await super().chat(messages, **k)
    arrive("Can you come? <asks>", "Everything cheaper <offer>")
    for text in ("I will send you the plan on Friday", "Thanks, that was nice"):
        db.add(IntegrationItem(connection_id=conn.id, namespace=conn.namespace, external_id=uuid.uuid4().hex, container_id=uuid.uuid4().hex, text=text, direction="out", raw={}, created_at=now() + timedelta(seconds=1)))       # the clock of Windows stands still for 15 ms
    db.commit()
    model = Reads()
    assert asyncio.run(watch.look(db, model))["promises"] == 1
    for i in db.scalars(select(IntegrationItem).where(IntegrationItem.connection_id == conn.id)):
        i.occurred_at = now() - timedelta(hours=6)
    db.commit()
    mine = [x for x in commitments.collect(db)["waiting_on_me"] if x.get("where") in (conn.namespace, conn.name)]
    assert {(x["kind"], x["what"], x.get("until")) for x in mine if x["kind"] == "you promised"} == {("you promised", "Send Ann's plan", "Friday")}
    assert any(x["kind"] == "reply" and x["what"] == "They wait for your answer." for x in mine) and not any("cheaper" in x["what"] for x in mine)
    asked = len(model.asked)
    asyncio.run(watch.look(db, model))
    assert len(model.asked) == asked                                                 # each is read once


def test_what_lay_there_before_is_judged_too_and_nothing_is_told_of_it(mail):
    db, conn, arrive, remembered = mail
    arrive("Can you come? <asks> <ahead>", "Was that right? <asks>", "Everything cheaper <offer>")
    for i in db.scalars(select(IntegrationItem).where(IntegrationItem.connection_id == conn.id)):
        i.raw = {}
    db.commit()
    assert asyncio.run(watch._catch_up(db, Model(gone=True))) == 0
    judge._known.clear()
    assert asyncio.run(watch._catch_up(db, Model())) >= 3 and asyncio.run(watch._catch_up(db, Model())) == 0
    asks = {i.text.split()[0]: i.raw["judged"]["asks"] for i in db.scalars(select(IntegrationItem).where(IntegrationItem.connection_id == conn.id))}
    assert {k: asks[k] for k in ("Can", "Was", "Everything")} == {"Can": True, "Was": False, "Everything": False} and not remembered
