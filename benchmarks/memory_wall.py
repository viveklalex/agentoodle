"""Does the database itself keep one agent out of another one's memories? Tried on a real PostgreSQL, in a database and with a login made for this and thrown away afterwards.

    docker exec -i -w /app agentoodle-api python - < benchmarks/memory_wall.py
"""
import json
import os
import secrets
import sys

ADMIN = os.environ.get("DATABASE_ADMIN_URL") or os.environ["DATABASE_URL"]
NAME, LOGIN, WORD = "agentoodle_wall", "agentoodle_wall_app", secrets.token_hex(12)
from sqlalchemy import create_engine, make_url, select, text  # noqa: E402

os.environ["DATABASE_ADMIN_URL"] = make_url(ADMIN).set(database=NAME).render_as_string(hide_password=False)
os.environ["DATABASE_URL"] = make_url(ADMIN).set(database=NAME, username=LOGIN, password=WORD).render_as_string(hide_password=False)
os.environ.pop("AGENTOODLE_MEMORY_STRICT", None)


def database(make: bool) -> None:
    with create_engine(ADMIN, isolation_level="AUTOCOMMIT").connect() as c:
        c.execute(text(f"DROP DATABASE IF EXISTS {NAME} WITH (FORCE)"))
        c.execute(text(f"DROP ROLE IF EXISTS {LOGIN}"))
        if make:
            c.execute(text(f"CREATE DATABASE {NAME}"))


tried: dict[str, bool] = {}
database(True)
try:
    from agentoodle import door
    from agentoodle.db import PlatformSession, SessionLocal, engine, init_db
    from agentoodle.evomind import work
    from agentoodle.evomind.storage import EvoAssertion, EvoEdge, EvoEntity, EvoEvidence, EvoVector
    from agentoodle.models import Agent, Task

    init_db()
    init_db()                                    # a second start changes nothing
    for t in __import__("threading").enumerate():
        if t.name == "indexes":
            t.join()                                                                                 # it waits for every open question, also for those below
    with create_engine(os.environ["DATABASE_ADMIN_URL"]).connect() as c, engine.connect() as busy:
        busy.execute(text("select set_config('app.asks', 'all', true)"))
        busy.execute(text("select count(*) from cog_episodes")).scalar()                            # a question that is still open
        c.execute(text("set lock_timeout = '2s'"))
        try:
            door.lock(c)
            tried["a start does not wait for an open question when the rules are there already"] = True
        except Exception as exc:
            tried["a start does not wait for an open question when the rules are there already"] = False
            print(type(exc).__name__, str(exc)[:300], file=sys.stderr)
        c.rollback()
        busy.rollback()
        c.execute(text("drop policy cog_episodes_select on cog_episodes"))
        c.execute(text("create policy cog_episodes_select on cog_episodes for select using (true)"))
        door.lock(c)
        tried["a rule somebody changed by hand is laid anew"] = c.scalar(text("select qual from pg_policies where policyname = 'cog_episodes_select'")) != "true"
        c.commit()
    PRIVATE = "the secret of the first agent"
    with PlatformSession() as db:
        one, two, main = (Agent(name=n, role="r", system_prompt="i", is_system=n == "Main") for n in ("One", "Two", "Main"))
        db.add_all([one, two, main])
        db.flush()
        job, other = (Task(prompt=p, agent_ids=[], execution_mode="auto") for p in ("a job of two", "another job"))
        db.add_all([job, other])
        db.flush()
        rows = [EvoAssertion(scope="agent_private", entity_id=f"e{n}", predicate="p", value_json={"text": t}, agent_id=str(a.id), kind="fact", metadata_json={"label": t}) for n, (a, t) in enumerate(((one, PRIVATE), (two, "of the second")))]
        shared = EvoAssertion(scope="project", entity_id="e9", predicate="p", value_json={"text": "for all"}, kind="note", metadata_json={"label": "for all"})
        db.add_all([*rows, shared, EvoEntity(entity_id="e0", scope="agent_private", canonical_name=PRIVATE), EvoVector(assertion_id=(mine := work.new_id()), model="m", text_hash="h", vector=b"1")][:4])
        db.flush()
        db.add_all([EvoVector(assertion_id=rows[0].assertion_id, model="m", text_hash="h", vector=b"1"), EvoEdge(source_id=shared.assertion_id, target_id=rows[0].assertion_id, relationship="r"), EvoEvidence(summary=PRIVATE)])
        db.commit()
        first, one_id, two_id, main_id, job_id = rows[0].assertion_id, one.id, two.id, main.id, job.id

    def seen(db, sql, **k):
        return db.execute(text(sql), k).all()

    ways = {t: f"select * from {t}" for t in ("evomind_assertions", "evomind_entities", "evomind_vectors", "evomind_edges", "evomind_evidence", "evomind_lifecycle", "cog_episodes")}
    with SessionLocal() as db:
        tried["the login is no superuser"] = seen(db, "select rolsuper or rolbypassrls from pg_roles where rolname = current_user") == [(False,)]
        for t, sql in ways.items():
            tried[f"without a name {t} is empty"] = seen(db, sql) == []
        db.rollback()
        try:
            db.execute(text("alter table evomind_assertions disable row level security"))
            tried["the login cannot take the wall away"] = False
        except Exception:
            tried["the login cannot take the wall away"] = True
        db.rollback()
        two = db.get(Agent, two_id)
        with door.asking(db, two, job_id):
            for t, sql in ways.items():
                tried[f"another agent finds nothing of it in {t}, also without a filter"] = PRIVATE not in str(seen(db, sql)) and first not in str(seen(db, sql))
            tried["it sees its own and the common ones"] = {r[0] for r in seen(db, "select value_json->>'text' from evomind_assertions")} == {"of the second", "for all"}
            tried["it cannot open it by its number"] = not work.open_memory(db, first, two).get("ok") and db.get(EvoAssertion, first) is None
            tried["it does not find it by searching"] = PRIVATE not in json.dumps(work.search_work(db, PRIVATE, agent=two), default=str)
            tried["reading is not changing"] = db.execute(text("update evomind_assertions set value_json = '{}' where scope = 'project'")).rowcount == 0
            with door.asking(db, db.get(Agent, one_id)):
                tried["it does not become the other one"] = PRIVATE not in str(seen(db, ways["evomind_assertions"]))
            with door.platform(db):
                tried["it does not become the platform"] = PRIVATE not in str(seen(db, ways["evomind_assertions"]))
            node = work.record_work(db, two, db.get(Task, job_id), "found", "something", kind="finding")
            tried["it writes what it found"] = bool(node.assertion_id)
            try:
                with db.begin_nested():
                    db.execute(text("insert into evomind_assertions (assertion_id, cell_id, scope, taint, entity_id, predicate, source_id, evidence_ids_json, confidence, version, status, agent_id, namespace, kind, memory_tier, metadata_json, created_at, recorded_at, valid_from, told_by, privacy, helped, hurt) "
                                    "values ('x','default','agent_private','internal','e','p','s','[]',1,1,'validated',:o,'general','fact','wem','{}',now(),now(),now(),'','internal',0,0)"), {"o": str(one_id)})
                tried["it writes nothing in the other one's name"] = False
            except Exception:
                tried["it writes nothing in the other one's name"] = True
            db.commit()
            tried["the name holds after a commit"] = PRIVATE not in str(seen(db, ways["evomind_assertions"])) and len(seen(db, ways["evomind_assertions"])) >= 2
        db.commit()
        tried["afterwards the session has no name again"] = seen(db, ways["evomind_assertions"]) == []
        with door.asking(db, db.get(Agent, main_id)):
            tried["the main agent sees all"] = PRIVATE in str(seen(db, ways["evomind_assertions"]))
    with PlatformSession() as db:
        # handed to the second for as long as it is wanted, then taken back
        node = db.get(EvoAssertion, first)
        node.shared_with = [str(two_id)]
        db.commit()
    with SessionLocal() as db, door.asking(db, db.get(Agent, two_id)):
        tried["what was shared with it it reads"] = PRIVATE in str(seen(db, ways["evomind_assertions"]))
        tried["what was shared with it it does not change"] = db.execute(text("update evomind_assertions set confidence = 0 where assertion_id = :i"), {"i": first}).rowcount == 0
    with PlatformSession() as db:
        db.get(EvoAssertion, first).shared_with = []
        db.commit()
        try:
            db.add(EvoAssertion(scope="agent_private", entity_id="e", predicate="p", value_json={}, agent_id=work.new_id(), kind="fact"))
            db.commit()
            tried["no private memory without an agent"] = False
        except Exception:
            tried["no private memory without an agent"] = True
    with SessionLocal() as db, door.asking(db, db.get(Agent, two_id)):
        tried["taken back it is gone"] = PRIVATE not in str(seen(db, ways["evomind_assertions"]))
    with PlatformSession() as db:
        work.remove(db, [first])
        db.commit()
        left = [t for t in ways if t != "evomind_evidence" and first in str(seen(db, ways[t])) and t != "evomind_lifecycle"]
        tried["what was deleted is in no copy, vector or link"] = left == []
    engine.dispose()
finally:
    from agentoodle.db import admin_engine

    admin_engine.dispose()
    database(False)
wrong = [k for k, ok in tried.items() if not ok]
print(json.dumps({"tried": len(tried), "held": sum(tried.values()), "did_not_hold": wrong}, indent=1))
sys.exit(bool(wrong))
