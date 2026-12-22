from collections.abc import Generator

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool

from agentoodle.config import get_settings


class Base(DeclarativeBase):
    pass


_settings = get_settings()
_engine_kwargs: dict = {"pool_pre_ping": True, "future": True}
if _settings.database_url.startswith("sqlite"):
    _engine_kwargs["connect_args"] = {"check_same_thread": False}
    if ":memory:" in _settings.database_url:
        _engine_kwargs["poolclass"] = StaticPool

engine = create_engine(_settings.database_url, **_engine_kwargs)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session)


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
    db = SessionLocal()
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
    from agentoodle import fsguard as _fsguard  # noqa: F401  (filesystem permission grants and decisions)

    if engine.dialect.name == "postgresql":
        # The API, worker and scheduler start together; without a lock, concurrent
        # CREATE TABLE on a fresh database fails with a duplicate pg_type error.
        with engine.connect() as connection:
            connection.execute(text("SELECT pg_advisory_lock(:key)"), {"key": _SCHEMA_LOCK_KEY})
            try:
                Base.metadata.create_all(bind=connection)
                connection.commit()
                _ensure_compat_columns()
            finally:
                connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": _SCHEMA_LOCK_KEY})
                connection.commit()
        return
    Base.metadata.create_all(bind=engine)
    _ensure_compat_columns()


_SCHEMA_LOCK_KEY = 7_406_211_001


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
        "memory_nodes": {"namespace": "VARCHAR(80)"},
        "approval_requests": {"node_key": "VARCHAR(120)", "payload": "JSON", "expires_at": "TIMESTAMP WITH TIME ZONE",
                              "on_timeout": "VARCHAR(16)"},
        "kg_datasets": {"meta": "JSON"},
        # Learning loop: a procedure's standing, and how jobs went when it was offered as a hint.
        "overseer_procedures": {"status": "VARCHAR(16) NOT NULL DEFAULT 'candidate'", "hinted": "JSON",
                                "helped": "INTEGER NOT NULL DEFAULT 0", "hurt": "INTEGER NOT NULL DEFAULT 0"},
        # One access model: delegation chains with cascading revoke, and folder allow/deny rules per agent.
        "agent_permissions": {"parent_grant_id": "UUID", "task_id": "UUID", "revoked_at": "TIMESTAMP WITH TIME ZONE",
                              "revoked_by": "VARCHAR(120)"},
        "fs_grants": {"mode": "VARCHAR(8) NOT NULL DEFAULT 'allow'", "agent_id": "UUID"},
    }
    with engine.begin() as connection:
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
