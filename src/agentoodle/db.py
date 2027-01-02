import logging
import os
import time
from collections.abc import Coroutine, Generator
from threading import Thread

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.exc import DisconnectionError, SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.sql.elements import TextClause

from agentoodle.config import get_settings
from agentoodle.door import PLATFORM, lock, login

logger = logging.getLogger("agentoodle.db")


class Base(DeclarativeBase):
    pass


_settings = get_settings()
IDLE = 5.0                   # seconds after which a connection that lay unused is asked whether it is still there
_engine_kwargs: dict = {"future": True}
if _settings.database_url.startswith("sqlite"):
    _engine_kwargs["connect_args"] = {"check_same_thread": False}
    if ":memory:" in _settings.database_url:
        _engine_kwargs["poolclass"] = StaticPool

engine = create_engine(_settings.database_url, **_engine_kwargs)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session)
# The platform's own sessions: only these see the memories without an agent's name (door.py).
PlatformSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session, info={"who": PLATFORM})
# The administrator's login makes and changes tables. Only the program that has it (the API) does so; the others find them made.
_admin_url = os.environ.get("DATABASE_ADMIN_URL", "").strip()
admin_engine = create_engine(_admin_url, future=True, pool_size=1) if _admin_url.startswith("postgresql") and engine.dialect.name == "postgresql" else engine
# For what is written down beside the work (events, where an agent is): the disk is written to a moment later, not waited for. That wait was 7 of the 8.5 ms of each such line, and an agent writes
# thirty of them (2026-12-26). Only a power cut can take the last half second, nothing gets out of order, and the next ordinary commit makes everything before it certain too.
light_engine = engine if engine.dialect.name != "postgresql" else create_engine(_settings.database_url, connect_args={"options": "-c synchronous_commit=off"}, **_engine_kwargs)
LightSession = sessionmaker(bind=light_engine, autoflush=False, expire_on_commit=False, class_=Session)


def _given_back(_connection, record) -> None:
    record.info["used"] = time.monotonic()


def _taken(connection, record, _proxy) -> None:
    """Asking each time whether the connection still stands made every look at the database two."""
    if time.monotonic() - record.info.get("used", time.monotonic()) < IDLE:
        return
    try:
        engine.dialect.do_ping(connection)
    except Exception as exc:
        raise DisconnectionError() from exc                    # the pool takes a new one


for _e in {engine, light_engine}:
    event.listen(_e, "checkin", _given_back)
    event.listen(_e, "checkout", _taken)


@event.listens_for(Session, "after_flush")
def _has_written(session, _context) -> None:
    session.info["holds"] = True


@event.listens_for(Session, "do_orm_execute")
def _has_changed_or_locked(state) -> None:
    said = state.statement
    if isinstance(said, TextClause):
        words = said.text.lstrip().lower()
        reads = words.startswith("select") and "lock" not in words and "for update" not in words
    else:
        reads = state.is_select and getattr(said, "_for_update_arg", None) is None
    if not reads:
        state.session.info["holds"] = True


@event.listens_for(Session, "after_commit")
@event.listens_for(Session, "after_rollback")
def _is_done(session) -> None:
    session.info.pop("holds", None)


class released:
    """`await released(work(db), db)`: whenever the work has to wait (for the model, a tool, a person), its database connection goes back to the
    pool, unless something is unsaved or locked. A connection per waiting agent used up all 15 of them, and the next agent then stopped the whole
    process: also the agents that would have given theirs back (measured: 30 agents at once stood still for good)."""

    def __init__(self, work: Coroutine, db: Session) -> None:
        self.work, self.db = work, db

    def __await__(self):
        steps, trouble = self.work.__await__(), None
        while True:
            try:
                waits_for = steps.send(None) if trouble is None else steps.throw(trouble)
            except StopIteration as done:
                return done.value
            trouble, db = None, self.db
            if db.in_transaction() and not (db.info.get("holds") or db.new or db.dirty or db.deleted):
                db.commit()                      # only reads: nothing is saved here, and what was loaded stays as it is
            try:
                yield waits_for
            except GeneratorExit:
                self.work.close()
                raise
            except BaseException as exc:  # noqa: BLE001 - handed on to the work itself (a stop, a timeout)
                trouble = exc


def _without_nul(value):
    """PostgreSQL text cannot hold NUL characters. They come from binary files and tool output, never from meaning."""
    if isinstance(value, str):
        return value.replace("\x00", "") if "\x00" in value else value
    if isinstance(value, dict):
        return {_without_nul(k): _without_nul(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(_without_nul(v) for v in value) if type(value) in (list, tuple) else value
    return value


@event.listens_for(Session, "before_flush")
def _clean_text(session, _context, _instances) -> None:
    """One unreadable character must not fail a whole transaction (and everything else saved in it)."""
    for obj in [*session.new, *session.dirty]:
        state = obj.__dict__
        for column in inspect(obj).mapper.column_attrs:
            value = state.get(column.key)
            if isinstance(value, (str, dict, list, tuple)):
                clean = _without_nul(value)
                if clean != value:
                    setattr(obj, column.key, clean)


def get_db() -> Generator[Session, None, None]:
    db = PlatformSession()             # what the person looks at: their own memories
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    # Import models so all tables are registered with SQLAlchemy metadata.
    from agentoodle import models  # noqa: F401
    from agentoodle.overseer import models as _overseer_models  # noqa: F401  (Overseer tables)
    from agentoodle.cognition import models as _cognition_models  # noqa: F401  (cognitive core tables)
    from agentoodle.jobs import service as _jobs  # noqa: F401  (agent groups)
    from agentoodle.jobs import watch as _watch  # noqa: F401  (what watching jobs saw last)
    from agentoodle.llm import usage as _usage  # noqa: F401  (how much the models were asked)
    from agentoodle import activities as _activities  # noqa: F401  (what the platform does by itself)
    from agentoodle import governance as _governance  # noqa: F401  (what was noticed, and the contracts of its own work)
    from agentoodle import together as _together  # noqa: F401  (signs of life, thoughts, the diary)
    from agentoodle.integrations import drops as _drops  # noqa: F401  (connections that dropped)
    from agentoodle.plugins import check as _check  # noqa: F401  (what was found out about plugins)
    from agentoodle.core import structure as _structure  # noqa: F401  (departments, and who stands where)
    from agentoodle.voice import models as _voice  # noqa: F401  (voices, and talks with the leaders of jobs)
    from agentoodle.overseer import rooms as _rooms  # noqa: F401  (rooms, and what is written there)
    from agentoodle import fsguard as _fsguard  # noqa: F401  (filesystem permission grants and decisions)

    if engine.dialect.name == "postgresql":
        # The API, worker and scheduler start together; without a lock, concurrent
        # CREATE TABLE on a fresh database fails with a duplicate pg_type error.
        with admin_engine.connect() as connection:
            connection.execute(text("SELECT pg_advisory_lock(:key)"), {"key": _SCHEMA_LOCK_KEY})
            try:
                Base.metadata.create_all(bind=connection)
                connection.commit()
                _ensure_compat_columns()
                if admin_engine is not engine:
                    from agentoodle.evomind.storage import ensure_schema

                    ensure_schema()
                    connection.execute(text("SET lock_timeout = '20s'"))
                    login(connection, engine.url.username or "", engine.url.password or "")
                    lock(connection)
                    connection.commit()
                    connection.execute(text("RESET lock_timeout"))
                    connection.commit()
                    _vault_login()
            finally:
                connection.rollback()                      # after an error nothing else would be answered, and the error itself was covered up by that
                connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": _SCHEMA_LOCK_KEY})
                connection.commit()
        # Not under that lock: an index waits for every open transaction, also for those of the programs that wait for the lock.
        if admin_engine is not engine or not _admin_elsewhere():
            Thread(target=_ensure_indexes, daemon=True, name="indexes").start()
        return
    Base.metadata.create_all(bind=engine)
    _ensure_compat_columns()


def _vault_login() -> None:
    """The vault is a database of its own; the same login works in it."""
    url = admin_engine.url
    with admin_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        if not connection.scalar(text("SELECT 1 FROM pg_database WHERE datname = 'owner_vault'")):
            if url.database != "agentoodle":
                return                                     # a throwaway database of a check
            connection.execute(text("CREATE DATABASE owner_vault"))
    if url.database != "agentoodle" and not os.environ.get("OWNER_VAULT_URL"):
        return
    vault = create_engine(url.set(database="owner_vault"), isolation_level="AUTOCOMMIT")
    try:
        with vault.connect() as connection:
            login(connection, engine.url.username or "", engine.url.password or "")
    finally:
        vault.dispose()


def _admin_elsewhere() -> bool:
    with engine.connect() as connection:
        return not connection.scalar(text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user"))


_SCHEMA_LOCK_KEY = 7_406_211_001


# Asked for all day long, and answered by reading the whole table (measured 2026-12-26).
_INDEXES = {
    "ix_tasks_schedule_created": "tasks (schedule_id, created_at DESC)",
    "ix_tasks_created": "tasks (created_at DESC)",
    "ix_cog_episodes_entities": "cog_episodes USING gin ((entities::jsonb))",             # what happened to a thing: cognition/memory.py episodes_of
    # Which turns still need a vector, asked each minute: mostly none, and to find that out took five seconds of reading all entries (2026-12-27).
    "ix_cog_episodes_no_vector": "cog_episodes (ts DESC) WHERE embedding IS NULL AND kind IN ('conversation.turn', 'decision.recorded')",
    "ix_cog_episodes_turns": "cog_episodes (ts DESC) INCLUDE (id) WHERE kind IN ('conversation.turn', 'decision.recorded')",      # what a search of the old chats looks through
    # Which things does a text name, and which have a vector (cognition/memory.py _seed_by_name, _seed_by_meaning).
    "ix_cog_entities_name": "cog_entities (left(lower(name), 300)) WHERE merged_into IS NULL AND name <> ''",
    "ix_cog_entities_last_part": "cog_entities (left(lower(split_part(name, '/', -1)), 300)) WHERE merged_into IS NULL AND name <> ''",
    "ix_cog_entities_with_vector": "cog_entities (id) WHERE embedding IS NOT NULL AND merged_into IS NULL",
    "ix_cog_facts_current": "cog_facts (predicate, subject_id) WHERE valid_to IS NULL",
    # From one thing to its neighbours, without opening the facts themselves (cognition/memory.py spread).
    "ix_cog_facts_out": "cog_facts (subject_id) INCLUDE (object_id, confidence) WHERE valid_to IS NULL AND object_id IS NOT NULL",
    "ix_cog_facts_in": "cog_facts (object_id) INCLUDE (subject_id, confidence) WHERE valid_to IS NULL AND object_id IS NOT NULL",
    "ix_overseer_events_source_seq": "overseer_events (source, seq DESC)",                    # the Computer page: the last ones of each sensor
}


def _ensure_indexes() -> None:
    """Indexes that came after the tables. Built beside the running work by one of the programs, so nobody waits for them; a half-built one is made again."""
    with admin_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        if not connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": _SCHEMA_LOCK_KEY + 1}):
            return
        try:
            _make_indexes(connection)
        except SQLAlchemyError as exc:
            logger.warning("not every index could be made, the next start tries again: %s", str(exc)[:200])
        finally:
            connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": _SCHEMA_LOCK_KEY + 1})


def _make_indexes(connection) -> None:
    there = dict(connection.execute(text("SELECT c.relname, i.indisvalid FROM pg_class c JOIN pg_index i ON i.indexrelid = c.oid")).all())
    if there.get("ix_execution_events_created") and "ix_execution_events_created_at" in there:          # the same index twice, kept up to date twice
        connection.execute(text("DROP INDEX CONCURRENTLY IF EXISTS ix_execution_events_created_at"))
    for name, on in _INDEXES.items():
        if there.get(name):
            continue
        if name in there:
            connection.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))
        connection.execute(text(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON {on}"))
        connection.execute(text(f"ANALYZE {on.split()[0]}"))                 # without numbers about it the database guesses that it finds nearly everything, and does not use it


def _ensure_compat_columns() -> None:
    """Add columns introduced after an earlier MVP database was initialized.

    This keeps upgrades simple for the single-instance MVP. Production deployments
    should adopt Alembic migrations before making schema changes concurrently.
    """
    additions = {
        "agents": {
            "is_system": "BOOLEAN NOT NULL DEFAULT FALSE",
            "delegation_depth_limit": "INTEGER NOT NULL DEFAULT 2",
        },
        "tasks": {"plan_json": "JSON", "trigger_json": "JSON"},
        "agent_schedules": {"plan_json": "JSON", "trigger_json": "JSON"},
        "approval_requests": {"node_key": "VARCHAR(120)", "payload": "JSON", "expires_at": "TIMESTAMP WITH TIME ZONE",
                              "on_timeout": "VARCHAR(16)"},
        "kg_datasets": {"meta": "JSON"},
        # Learning loop: a procedure's standing, and how jobs went when it was offered as a hint.
        "overseer_procedures": {"status": "VARCHAR(16) NOT NULL DEFAULT 'candidate'", "hinted": "JSON",
                                "helped": "INTEGER NOT NULL DEFAULT 0", "hurt": "INTEGER NOT NULL DEFAULT 0"},
        # One access model: delegation chains with cascading revoke, and folder allow/deny rules per agent.
        "agent_permissions": {"parent_grant_id": "UUID", "task_id": "UUID", "revoked_at": "TIMESTAMP WITH TIME ZONE",
                              "revoked_by": "VARCHAR(120)"},
        "known_steps": {"answers": "JSON"},
        "meetings": {"agenda": "JSON"},
        "planned_meetings": {"asked": "JSON", "answer": "VARCHAR(16) NOT NULL DEFAULT ''"},
        "cog_hypotheses": {"checked_at": "TIMESTAMP WITH TIME ZONE"},
        "fs_grants": {"mode": "VARCHAR(8) NOT NULL DEFAULT 'allow'", "agent_id": "UUID"},
    }
    with admin_engine.begin() as connection:
        inspector = inspect(connection)
        tables = set(inspector.get_table_names())
        for table_name, columns in additions.items():
            if table_name not in tables:
                continue
            existing = {column["name"] for column in inspector.get_columns(table_name)}
            for column_name, definition in columns.items():
                if column_name not in existing:
                    connection.execute(text(f'ALTER TABLE "{table_name}" ADD COLUMN "{column_name}" {definition}'))
        if engine.dialect.name == "postgresql" and "cog_file_states" in tables:      # sizes over 2 GB did not fit
            size = next(c for c in inspector.get_columns("cog_file_states") if c["name"] == "size")
            if str(size["type"]).upper() == "INTEGER":
                connection.execute(text('ALTER TABLE "cog_file_states" ALTER COLUMN "size" TYPE BIGINT'))
