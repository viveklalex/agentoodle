"""Who is asking: the one thing the database wants to know before it shows a memory (docs/evomind-unified-memory-plan.md, 10.2).

A session of the database says for each transaction who asks. PostgreSQL then shows, by its own rules (row-level security), only what this one may see, also to a query that forgot
every filter. A session that says nothing sees nothing. Three can ask:

  the platform and the person   `PLATFORM`: everything. The pages of the person, the Overseer, the background programs (`db.PlatformSession`, `get_db`).
  an agent                      `asking(db, agent, task)`: the common memory, its own, that of its helpers, and what was shared with it; a helper without a name of its own only the common. It changes only what it or its job wrote.
  the common reader             `asking(db, None)`: only the common memory.

The rules stand in `RULES`; they are laid on the tables by the administrator's login (`lock`). The login the programs run with is no superuser and owns none of these tables, so it cannot
take them away. What an agent may do with what it reads is decided in evomind/access.py; this is the wall behind it.
"""
from __future__ import annotations

import hashlib
import inspect
import logging
import os
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import wraps
from inspect import iscoroutinefunction
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.orm import Session

logger = logging.getLogger("agentoodle.memory")
PLATFORM: dict[str, Any] = {"asks": "all", "circle": "", "jobs": ""}
COMMON: dict[str, Any] = {"asks": "common", "circle": "", "jobs": ""}
GUARDED = ("evomind_assertions", "evomind_entities", "evomind_vectors", "evomind_edges", "evomind_evidence", "evomind_lifecycle", "cog_episodes")
_NAMED = re.compile(r"\b(?:" + "|".join(GUARDED) + r")\b")
STRICT = os.environ.get("AGENTOODLE_MEMORY_STRICT") == "1"            # the tests: a question without a name behind it is a mistake in the program, not an empty answer


class NobodyAsks(RuntimeError):
    pass


def _tell(connection: Any, who: dict[str, Any] | None) -> None:
    if connection.dialect.name == "postgresql":
        who = who or {}
        connection.execute(text("select set_config('agentoodle.asks', :asks, true), set_config('agentoodle.circle', :circle, true), set_config('agentoodle.jobs', :jobs, true)"),
                           {k: str(who.get(k) or "") for k in ("asks", "circle", "jobs")})


@event.listens_for(Session, "after_begin")
def _begun(session: Session, _transaction: Any, connection: Any) -> None:
    if who := session.info.get("who"):
        _tell(connection, who)


@event.listens_for(Session, "do_orm_execute")
def _asked(state: Any) -> None:
    """Without a name nothing comes back. That is right, and it is said, so that a forgotten name is found."""
    if state.session.info.get("who") or not _NAMED.search(str(state.statement)):
        return
    if STRICT:
        raise NobodyAsks("This session reads memories and does not say who asks: door.py")
    logger.warning("a question to the memory without a name was answered with nothing: %s", " ".join(str(state.statement).split())[:200], stack_info=True)


@event.listens_for(Session, "before_flush")
def _written(session: Session, _context: Any, _instances: Any) -> None:
    """The database refuses what nobody writes. The tests run on one that cannot refuse, so there it is said here."""
    if STRICT and not session.info.get("who"):
        for row in (*session.new, *session.dirty, *session.deleted):
            if (table := row.__table__.name) in GUARDED and RULES[table]["insert"] != "true":
                raise NobodyAsks(f"This session writes to {table} and does not say who asks: door.py")


@contextmanager
def _as(db: Session, who: dict[str, Any]) -> Iterator[None]:
    before = db.info.get("who")
    if before == who:
        yield
        return
    if db.new or db.dirty or db.deleted:
        db.flush()                                         # what was changed until now, as the one who changed it
    db.info["who"] = who
    if db.in_transaction():
        _tell(db.connection(), who)
    try:
        yield
        if db.new or db.dirty or db.deleted:
            db.flush()
    finally:
        if before is None:
            db.info.pop("who", None)
        else:
            db.info["who"] = before
        if db.in_transaction() and db.is_active:
            _tell(db.connection(), before)


@contextmanager
def asking(db: Session, agent: Any, task_id: Any = None, everything: bool = False) -> Iterator[None]:
    """Everything in this block is asked in the name of this agent. Inside of it nobody can ask for more than the agent may."""
    from agentoodle.evomind import access

    if db.info.get("bound") and not (agent is not None and db.info["bound"] == access.who(agent)):
        yield                                              # already in an agent's name: it does not become another one, nor the platform
        return
    if everything or access.knows_all(agent):
        with _as(db, PLATFORM):
            yield
        return
    if agent is None or getattr(agent, "id", None) is None:
        with _as(db, COMMON):
            yield
        return
    from agentoodle.evomind.work import jobs_of

    mine, runs = jobs_of(db, task_id)
    who = {"asks": access.who(agent), "circle": ",".join(sorted(access.circle(db, agent, task_id))), "jobs": ",".join(sorted(mine | runs))}
    bound = db.info.get("bound")
    db.info["bound"] = who["asks"]
    try:
        with _as(db, who):
            yield
    finally:
        if bound is None:
            db.info.pop("bound", None)


@contextmanager
def platform(db: Session) -> Iterator[None]:
    """The platform itself reads or writes: keeping house, the pages of the person, what is handed to an agent by a rule of its own."""
    if db.info.get("bound"):
        yield
        return
    with _as(db, PLATFORM):
        yield


def by_platform(of: Callable[..., Any]) -> Callable[..., Any]:
    """A function whose first argument is a session: what it reads and writes is the platform's own, by a rule of its own about who is given it."""
    if iscoroutinefunction(of):
        @wraps(of)
        async def later(db: Session, *args: Any, **kwargs: Any) -> Any:
            with platform(db):
                return await of(db, *args, **kwargs)

        return later

    @wraps(of)
    def run(db: Session, *args: Any, **kwargs: Any) -> Any:
        with platform(db):
            return of(db, *args, **kwargs)

    return run


def is_platform(db: Session) -> bool:
    return db.info.get("who") == PLATFORM


# ------------------------------------------------------------------------------------------------ the wall in the database
_ME, _ALL = "(select current_setting('agentoodle.asks', true))", "(select coalesce(current_setting('agentoodle.asks', true), '')) = 'all'"
_ANYBODY = "(select coalesce(current_setting('agentoodle.asks', true), '')) <> ''"
_CIRCLE = "(select string_to_array(coalesce(current_setting('agentoodle.circle', true), ''), ','))"
_JOBS = "(select string_to_array(coalesce(current_setting('agentoodle.jobs', true), ''), ','))"
_READ = (f"{_ALL} or ({_ANYBODY} and (scope in ('project', 'collective') or (scope = 'agent_private' and (agent_id = any({_CIRCLE}::text[]) or shared_with::jsonb ? {_ME}))))")
_WRITE = f"{_ALL} or agent_id = {_ME} or task_id = any({_JOBS}::text[])"
_SEEN = "exists (select 1 from evomind_assertions a where a.assertion_id = {})"
RULES: dict[str, dict[str, str]] = {
    "evomind_assertions": {"select": _READ, "insert": _WRITE, "update": _WRITE, "delete": _ALL},
    "evomind_entities": {"select": f"{_ALL} or ({_ANYBODY} and (scope in ('project', 'collective') or exists (select 1 from evomind_assertions a where a.entity_id = evomind_entities.entity_id)))",
                         "insert": _ANYBODY, "update": _ALL, "delete": _ALL},
    "evomind_vectors": {"select": f"{_ALL} or {_SEEN.format('evomind_vectors.assertion_id')}", "insert": _ALL, "update": _ALL, "delete": _ALL},
    "evomind_edges": {"select": f"{_ALL} or ({_SEEN.format('evomind_edges.source_id')} and {_SEEN.format('evomind_edges.target_id')})",
                      "insert": f"{_ALL} or {_SEEN.format('evomind_edges.source_id')}", "update": _ALL, "delete": _ALL},
    "evomind_evidence": {"select": _ALL, "insert": _ANYBODY, "update": _ALL, "delete": _ALL},
    "evomind_lifecycle": {"select": f"{_ALL} or {_SEEN.format('evomind_lifecycle.assertion_id')}", "insert": _ANYBODY, "update": _ALL, "delete": _ALL},
    "cog_episodes": {"select": _ALL, "insert": "true", "update": _ALL, "delete": _ALL},
}


def login(connection: Any, name: str, password: str) -> None:
    """The login the programs run with: no superuser (a superuser passes every rule unseen), owner of everything but the memories, which it may only read and write as the rules say."""
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", name):
        raise ValueError(f"{name!r} is no name for a login of the database")
    secret = password.replace("'", "''")
    there = connection.execute(text("select rolsuper from pg_roles where rolname = :n"), {"n": name}).scalar()
    if there:
        return                                             # an older installation: everything runs as the administrator, and the rules lock nothing
    connection.exec_driver_sql(f"{'create' if there is None else 'alter'} role {name} login nosuperuser nobypassrls nocreaterole password '{secret}'".replace("%", "%%"))
    connection.exec_driver_sql(f"grant all on schema public to {name}")
    connection.exec_driver_sql(f"grant connect, temporary on database {connection.engine.dialect.identifier_preparer.quote(connection.execute(text('select current_database()')).scalar())} to {name}")
    for table, owner in connection.execute(text("select tablename, tableowner from pg_tables where schemaname = 'public'")).all():
        if table in RULES:
            connection.exec_driver_sql(f'grant select, insert, update, delete on "{table}" to {name}')
        elif owner != name:
            connection.exec_driver_sql(f'alter table "{table}" owner to {name}')


def _tie(connection: Any) -> None:
    """A memory belongs to an agent and a job that there are. When one of them is deleted later its number stays with the memory; the tie is gone."""
    connection.exec_driver_sql("alter table evomind_assertions add column if not exists agent_ref uuid references agents(id) on delete set null")
    connection.exec_driver_sql("alter table evomind_assertions add column if not exists job_ref uuid references tasks(id) on delete set null")
    connection.exec_driver_sql("""create or replace function evomind_tie() returns trigger language plpgsql security definer set search_path = public as $$
begin
  new.agent_ref := (select id from agents where id::text = new.agent_id);
  new.job_ref := (select id from tasks where id::text = new.task_id);
  if tg_op = 'INSERT' and new.scope = 'agent_private' and new.agent_ref is null then
    raise exception 'a private memory needs an agent that exists';
  end if;
  return new;
end $$""")
    connection.exec_driver_sql("drop trigger if exists evomind_tie on evomind_assertions")
    connection.exec_driver_sql("create trigger evomind_tie before insert or update of agent_id, task_id, scope on evomind_assertions for each row execute function evomind_tie()")
    connection.exec_driver_sql("update evomind_assertions a set agent_ref = g.id from agents g where a.agent_ref is null and g.id::text = a.agent_id")
    connection.exec_driver_sql("update evomind_assertions a set job_ref = t.id from tasks t where a.job_ref is null and t.id::text = a.task_id")


def _laid(connection: Any, table: str) -> str:
    """What the database itself says of the rules on a table: whoever changes one by hand changes this."""
    said = connection.execute(text("select c.relrowsecurity, c.relforcerowsecurity, (select json_agg(json_build_array(policyname, cmd, permissive, roles::text, qual, with_check) order by policyname) from pg_policies "
                                   "where schemaname = 'public' and tablename = :t)::text, (select json_agg(tgname order by tgname) from pg_trigger where tgrelid = c.oid and not tgisinternal and tgenabled <> 'D')::text "
                                   "from pg_class c where c.oid = to_regclass(:t)"), {"t": table}).first()
    return hashlib.sha256(repr(tuple(said or ())).encode()).hexdigest()[:16]


def lock(connection: Any) -> None:
    """Lays the rules on the tables, as the administrator. Done anew at each start, so that they are always those of this program."""
    there = set(connection.execute(text("select tablename from pg_tables where schemaname = 'public'")).scalars())
    for table, rules in RULES.items():
        if table not in there:
            continue
        # Laying them again needs the table for oneself. At each start that was asked for, and a start failed because a long question was still open on the log (2026-12-31).
        want = hashlib.sha256((repr(sorted(rules.items())) + (inspect.getsource(_tie) if table == "evomind_assertions" and {"agents", "tasks"} <= there else "")).encode()).hexdigest()[:16]
        if connection.scalar(text("select obj_description(to_regclass(:t), 'pg_class')"), {"t": table}) == f"rules {want} {_laid(connection, table)}":
            continue
        connection.execute(text(f"alter table {table} enable row level security"))
        connection.execute(text(f"alter table {table} force row level security"))
        for name in connection.execute(text("select policyname from pg_policies where tablename = :t"), {"t": table}).scalars().all():
            connection.execute(text(f'drop policy "{name}" on {table}'))
        if table == "evomind_assertions" and {"agents", "tasks"} <= there:
            _tie(connection)
        for what, rule in rules.items():
            how = f"with check ({rule})" if what == "insert" else f"using ({rule})" + (f" with check ({rule})" if what == "update" else "")
            connection.exec_driver_sql(f"create policy {table}_{what} on {table} for {what} {how}")
        connection.exec_driver_sql(f"comment on table {table} is 'rules {want} {_laid(connection, table)}'")
