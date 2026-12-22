from __future__ import annotations

import json
import re
import secrets
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import UUID

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from agentoodle.apps.connectors import DataConnectorManager, DataSourceError, _decrypt, _encrypt
from agentoodle.config import get_settings
from agentoodle.llm.roles import role_model
from agentoodle.llm.ollama import OllamaClient
from agentoodle.models import AppLineage, DataSource, GeneratedApp


class AppStorageError(ValueError):
    pass


@dataclass(frozen=True)
class StorageDecision:
    backend: str
    reason: str
    persistent: bool
    isolation: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class StoragePlanner:
    """Select storage for each generated app; LLM suggestions are bounded by a strict allowlist."""

    MYSQL_PATTERNS = (
        r"\b(job|jobs)\b.*\b(track|tracking|tracker|application|applications|manage|management)\b",
        r"\b(expense|inventory|crm|customer|customers|lead|leads|order|orders|project|projects)\b.*\b(track|tracking|tracker|manage|management|system)\b",
        r"\b(track|tracking|tracker|crm|inventory|expense manager|application manager)\b",
        r"\b(create|build|make)\b.*\b(database|relational|persistent records|record management)\b",
    )
    FILE_PATTERNS = (
        r"\b(local files?|folders?|filesystem|file inventory|file monitor|monitor my files)\b",
    )

    def __init__(self) -> None:
        self.ollama = OllamaClient()

    def _deterministic(self, prompt: str) -> StorageDecision:
        value = prompt.casefold()
        if any(re.search(pattern, value) for pattern in self.FILE_PATTERNS):
            return StorageDecision(
                backend="filesystem", reason="The request is primarily about inspecting files or folders; a database is unnecessary.",
                persistent=True, isolation="workspace_allowlist",
            )
        if any(re.search(pattern, value) for pattern in self.MYSQL_PATTERNS) or any(
            token in value for token in ("every day", "daily", "update status", "keep tracking", "add new records")
        ):
            return StorageDecision(
                backend="managed_mysql", reason="The request needs durable, mutable, structured application records.",
                persistent=True, isolation="dedicated_database_and_user",
            )
        return StorageDecision(
            backend="local_json", reason="A small self-contained app can persist its records in a workspace JSON file without provisioning a database.",
            persistent=True, isolation="per_app_workspace_directory",
        )

    async def decide(self, prompt: str, *, has_external_sources: bool = False) -> StorageDecision:
        if has_external_sources:
            return StorageDecision(
                backend="external_source", reason="The user supplied existing data sources; Agentoodle will query those sources rather than copy their data.",
                persistent=False, isolation="source_credentials_and_permissions",
            )
        fallback = self._deterministic(prompt)
        # Ask Ollama for an opinion, but never accept arbitrary backends or override strong deterministic signals.
        strong_mysql = any(re.search(pattern, prompt.casefold()) for pattern in self.MYSQL_PATTERNS)
        strong_files = any(re.search(pattern, prompt.casefold()) for pattern in self.FILE_PATTERNS)
        try:
            response = await self.ollama.chat(
                model=role_model("coding"), messages=[
                    {"role": "system", "content": (
                        "You are a storage planner for a local-first app generator. Choose exactly one backend: "
                        "managed_mysql for durable structured apps with records that agents/users add or update; "
                        "local_json for small/simple personal apps or lightweight lists; filesystem for file/folder "
                        "inventory and monitoring. Do not choose an external database. Return JSON only: "
                        "{backend, reason, persistent}."
                    )},
                    {"role": "user", "content": prompt[:12000]},
                ], temperature=0.0, response_format="json",
            )
            content = str(response.get("content") or "").strip()
            if content.startswith("```"):
                content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content, flags=re.IGNORECASE)
            payload = json.loads(content)
            proposed = str(payload.get("backend") or "").strip().lower()
            if proposed not in {"managed_mysql", "local_json", "filesystem"}:
                return fallback
            if strong_mysql:
                proposed = "managed_mysql"
            if strong_files:
                proposed = "filesystem"
            metadata = {
                "managed_mysql": ("dedicated_database_and_user", True),
                "local_json": ("per_app_workspace_directory", True),
                "filesystem": ("workspace_allowlist", True),
            }[proposed]
            return StorageDecision(
                backend=proposed,
                reason=str(payload.get("reason") or fallback.reason)[:500],
                persistent=bool(payload.get("persistent", metadata[1])), isolation=metadata[0],
            )
        except Exception:
            return fallback


class AppStorageManager:
    """Per-app storage provisioning and CRUD. Platform metadata stays in PostgreSQL."""

    RESERVED = {"id", "created_at", "updated_at"}
    _json_locks: dict[str, threading.RLock] = {}
    _locks_guard = threading.Lock()

    def __init__(self) -> None:
        self.connectors = DataConnectorManager()

    @staticmethod
    def _safe_identifier(value: str, fallback: str = "field") -> str:
        cleaned = re.sub(r"[^a-zA-Z0-9_]", "_", str(value).strip().lower())
        cleaned = re.sub(r"_+", "_", cleaned).strip("_")
        if not cleaned or cleaned[0].isdigit():
            cleaned = f"{fallback}_{cleaned}"
        if cleaned in AppStorageManager.RESERVED:
            cleaned = f"data_{cleaned}"
        return cleaned[:48]

    @staticmethod
    def _q(identifier: str) -> str:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", identifier):
            raise AppStorageError("Unsafe database identifier.")
        return f"`{identifier}`"

    @staticmethod
    def _mysql_type(kind: str) -> str:
        mapping = {
            "text": "VARCHAR(1000)", "number": "DECIMAL(20,4)", "date": "DATE",
            "datetime": "DATETIME(6)", "boolean": "BOOLEAN", "url": "TEXT", "select": "VARCHAR(255)",
        }
        return mapping.get(kind, "VARCHAR(1000)")

    @staticmethod
    def _clean_columns(blueprint: dict[str, Any]) -> list[dict[str, Any]]:
        columns = blueprint.get("columns") or []
        if not isinstance(columns, list) or not 1 <= len(columns) <= 18:
            raise AppStorageError("Application schemas must contain 1–18 columns.")
        cleaned: list[dict[str, Any]] = []
        seen = set(AppStorageManager.RESERVED)
        for item in columns:
            if not isinstance(item, dict):
                continue
            name = AppStorageManager._safe_identifier(str(item.get("name") or "field"))
            base, suffix = name, 2
            while name in seen:
                name = f"{base[:42]}_{suffix}"
                suffix += 1
            seen.add(name)
            kind = str(item.get("type") or "text").lower()
            if kind not in {"text", "number", "date", "datetime", "boolean", "url", "select"}:
                kind = "text"
            cleaned.append({"name": name, "type": kind, "description": str(item.get("description") or "")[:300],
                            "options": item.get("options") if isinstance(item.get("options"), list) else []})
        if not cleaned:
            raise AppStorageError("No valid application columns were provided.")
        return cleaned

    def _admin_url(self) -> str:
        settings = get_settings()
        if settings.app_mysql_admin_url:
            return settings.app_mysql_admin_url
        if not settings.app_mysql_admin_password:
            raise AppStorageError(
                "Managed MySQL is selected, but APP_MYSQL_ADMIN_PASSWORD is empty. Configure the app-mysql service and restart Agentoodle."
            )
        return URL.create(
            "mysql+pymysql", username=settings.app_mysql_admin_user,
            password=settings.app_mysql_admin_password, host=settings.app_mysql_host,
            port=settings.app_mysql_port, database="mysql",
        ).render_as_string(hide_password=False)

    def _mysql_connection_url(self, username: str, password: str, database: str) -> str:
        settings = get_settings()
        return URL.create(
            "mysql+pymysql", username=username, password=password,
            host=settings.app_mysql_host, port=settings.app_mysql_port, database=database,
        ).render_as_string(hide_password=False)

    def create_mysql_source(self, db: Session, app: GeneratedApp, blueprint: dict[str, Any]) -> DataSource:
        settings = get_settings()
        if not settings.data_source_encryption_key.strip():
            raise AppStorageError(
                "Set DATA_SOURCE_ENCRYPTION_KEY in .env before creating MySQL-backed AI applications. "
                "Generate it with: python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\""
            )
        columns = self._clean_columns(blueprint)
        suffix = app.id.hex[:16]
        database = f"agentoodle_app_{suffix}"
        username = f"ao_{suffix}"
        password = secrets.token_urlsafe(30)
        connection_url = self._mysql_connection_url(username, password, database)
        # Validate that the app credential can be encrypted before creating external resources.
        encrypted_url = _encrypt(connection_url)
        admin_engine = create_engine(self._admin_url(), pool_pre_ping=True, future=True)
        created = False
        try:
            ddl_columns = [
                "`id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY",
                "`created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)",
                "`updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)",
            ]
            for column in columns:
                ddl_columns.append(f"{self._q(column['name'])} {self._mysql_type(column['type'])} NULL")
            # PyMySQL applies %-formatting to driver SQL, so the '%' host wildcard is written as '%%'.
            with admin_engine.begin() as connection:
                connection.exec_driver_sql(f"CREATE DATABASE {self._q(database)} CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
                created = True
                connection.exec_driver_sql(f"CREATE TABLE {self._q(database)}.`records` ({', '.join(ddl_columns)}) ENGINE=InnoDB")
                escaped_password = password.replace("\\", "\\\\").replace("'", "''")
                connection.exec_driver_sql(f"CREATE USER '{username}'@'%%' IDENTIFIED BY '{escaped_password}'")
                connection.exec_driver_sql(
                    f"GRANT SELECT, INSERT, UPDATE, DELETE ON {self._q(database)}.`records` TO '{username}'@'%%'")
        except Exception as exc:
            if created:
                try:
                    with admin_engine.begin() as connection:
                        connection.exec_driver_sql(f"DROP DATABASE IF EXISTS {self._q(database)}")
                        connection.exec_driver_sql(f"DROP USER IF EXISTS '{username}'@'%%'")
                except Exception:
                    pass
            raise AppStorageError(f"Could not provision the dedicated MySQL database: {exc}") from exc
        finally:
            admin_engine.dispose()

        source = DataSource(
            name=f"{app.name} data", kind="mysql", status="active", encrypted_connection=encrypted_url,
            config_json={"managed_app_data": True, "managed_by": "agentoodle", "app_id": str(app.id),
                         "database": database, "username": username, "table_name": "records",
                         "read_only": False, "app_schema": columns},
            schema_json={"tables": [{"name": "records", "columns": [
                {"name": "id", "type": "BIGINT", "nullable": False, "primary_key": True},
                {"name": "created_at", "type": "DATETIME", "nullable": False, "primary_key": False},
                {"name": "updated_at", "type": "DATETIME", "nullable": False, "primary_key": False},
                *[{"name": item["name"], "type": self._mysql_type(item["type"]), "nullable": True, "primary_key": False} for item in columns],
            ], "foreign_keys": []}], "columns": columns, "managed_app_data": True},
            created_by_agent_id=app.created_by_agent_id, created_by_task_id=app.created_by_task_id,
        )
        try:
            db.add(source)
            db.flush()
            return source
        except Exception:
            self.drop_managed_database(database, username)
            raise

    def drop_managed_database(self, database: str, username: str) -> None:
        if not re.fullmatch(r"agentoodle_app_[a-f0-9]{16}", database) or not re.fullmatch(r"ao_[a-f0-9]{16}", username):
            raise AppStorageError("Refusing to drop a database that is not an Agentoodle-managed application database.")
        engine = create_engine(self._admin_url(), pool_pre_ping=True, future=True)
        try:
            with engine.begin() as connection:
                connection.exec_driver_sql(f"DROP DATABASE IF EXISTS {self._q(database)}")
                connection.exec_driver_sql(f"DROP USER IF EXISTS '{username}'@'%%'")
        finally:
            engine.dispose()

    def drop_source_database(self, source: DataSource) -> None:
        config = source.config_json or {}
        if not config.get("managed_app_data") or config.get("managed_by") != "agentoodle":
            raise AppStorageError("Refusing to delete an external database source.")
        self.drop_managed_database(str(config.get("database") or ""), str(config.get("username") or ""))

    def create_json_source(self, db: Session, app: GeneratedApp, blueprint: dict[str, Any]) -> DataSource:
        columns = self._clean_columns(blueprint)
        root = get_settings().workspace_dir.resolve()
        relative = Path("apps") / app.id.hex / "records.json"
        target = (root / relative).resolve()
        if root not in target.parents:
            raise AppStorageError("Application JSON store path escaped the workspace.")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("[]", encoding="utf-8")
        table_columns = [
            {"name": "id", "type": "text", "nullable": False, "primary_key": True},
            {"name": "created_at", "type": "datetime", "nullable": False, "primary_key": False},
            {"name": "updated_at", "type": "datetime", "nullable": False, "primary_key": False},
            *[{"name": c["name"], "type": c["type"], "nullable": True, "primary_key": False} for c in columns],
        ]
        source = DataSource(
            name=f"{app.name} data", kind="json_file", status="active",
            config_json={"managed_app_data": True, "managed_by": "agentoodle", "app_id": str(app.id),
                         "relative_path": relative.as_posix(), "table_name": "records", "read_only": False,
                         "app_schema": columns},
            schema_json={"tables": [{"name": "records", "columns": table_columns, "foreign_keys": []}],
                         "columns": columns, "managed_app_data": True},
            created_by_agent_id=app.created_by_agent_id, created_by_task_id=app.created_by_task_id,
        )
        db.add(source)
        db.flush()
        return source

    def create_filesystem_source(self, db: Session, app: GeneratedApp) -> DataSource:
        source = self.connectors.connect_filesystem(db, name=f"{app.name} files", relative_path="tracked_files")
        source.config_json = {**(source.config_json or {}), "app_id": str(app.id), "managed_by": "agentoodle"}
        return source

    def plan_and_create_source(self, db: Session, app: GeneratedApp, blueprint: dict[str, Any], decision: StorageDecision) -> DataSource:
        if decision.backend == "managed_mysql":
            return self.create_mysql_source(db, app, blueprint)
        if decision.backend == "local_json":
            return self.create_json_source(db, app, blueprint)
        if decision.backend == "filesystem":
            return self.create_filesystem_source(db, app)
        raise AppStorageError(f"Cannot provision storage backend '{decision.backend}'.")

    @classmethod
    def _path_lock(cls, path: str) -> threading.RLock:
        with cls._locks_guard:
            return cls._json_locks.setdefault(path, threading.RLock())

    def _json_file(self, source: DataSource) -> Path:
        config = source.config_json or {}
        raw = Path(str(config.get("relative_path") or ""))
        if raw.is_absolute() or ".." in raw.parts:
            raise AppStorageError("Invalid application JSON storage path.")
        root = get_settings().workspace_dir.resolve()
        target = (root / raw).resolve()
        if root not in target.parents:
            raise AppStorageError("Application JSON storage escaped the configured workspace.")
        return target

    def _allowed_columns(self, source: DataSource) -> dict[str, dict[str, Any]]:
        return {item["name"]: item for item in (source.config_json or {}).get("app_schema", [])}

    def validate_record(self, source: DataSource, data: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(data, dict) or not data:
            raise AppStorageError("Record data must be a non-empty object.")
        allowed = self._allowed_columns(source)
        unknown = set(data) - set(allowed)
        if unknown:
            raise AppStorageError(f"Unknown fields: {', '.join(sorted(unknown))}")
        cleaned: dict[str, Any] = {}
        for key, value in data.items():
            kind = allowed[key]["type"]
            if value is None:
                cleaned[key] = None
            elif kind == "number":
                try:
                    cleaned[key] = float(value)
                except (TypeError, ValueError) as exc:
                    raise AppStorageError(f"Field '{key}' must be numeric.") from exc
            elif kind == "boolean":
                if not isinstance(value, bool):
                    raise AppStorageError(f"Field '{key}' must be boolean.")
                cleaned[key] = value
            else:
                cleaned[key] = str(value)[:4000]
        return cleaned

    def _source_for_app(self, db: Session, app: GeneratedApp) -> DataSource:
        from sqlalchemy import select
        ids = [UUID(value) for value in (app.source_ids or [])]
        sources = list(db.scalars(select(DataSource).where(DataSource.id.in_(ids)))) if ids else []
        for source in sources:
            if (source.config_json or {}).get("managed_app_data") and str((source.config_json or {}).get("app_id")) == str(app.id):
                if source.status != "active":
                    raise AppStorageError("This application's data store is stopped.")
                return source
        raise AppStorageError("This AI Board does not own a managed application data store.")

    def list_records(self, db: Session, app: GeneratedApp, limit: int = 200) -> list[dict[str, Any]]:
        source = self._source_for_app(db, app)
        limit = min(max(int(limit), 1), 500)
        if source.kind == "json_file":
            path = self._json_file(source)
            lock = self._path_lock(str(path))
            with lock:
                rows = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
            return rows[-limit:][::-1]
        if source.kind == "mysql":
            engine = self.connectors._engine(source)
            try:
                with engine.connect() as connection:
                    rows = connection.execute(text(f"SELECT * FROM `records` ORDER BY `updated_at` DESC LIMIT :limit"), {"limit": limit}).mappings()
                    return [dict(row) for row in rows]
            finally:
                engine.dispose()
        raise AppStorageError(f"Unsupported managed app storage type: {source.kind}")

    def create_record(self, db: Session, app: GeneratedApp, data: dict[str, Any]) -> dict[str, Any]:
        source = self._source_for_app(db, app)
        cleaned = self.validate_record(source, data)
        now = datetime.now(timezone.utc).isoformat()
        if source.kind == "json_file":
            path = self._json_file(source)
            lock = self._path_lock(str(path))
            with lock:
                rows = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
                record = {"id": secrets.token_hex(12), "created_at": now, "updated_at": now, **cleaned}
                rows.append(record)
                self._atomic_json_write(path, rows)
            return record
        if source.kind == "mysql":
            engine = self.connectors._engine(source)
            try:
                columns = list(cleaned)
                fields = [self._q(column) for column in columns]
                placeholders = [f":v{index}" for index in range(len(columns))]
                values = {f"v{index}": cleaned[column] for index, column in enumerate(columns)}
                with engine.begin() as connection:
                    result = connection.execute(text(
                        f"INSERT INTO `records` ({', '.join(fields)}) VALUES ({', '.join(placeholders)})"), values)
                    record_id = result.lastrowid
                    row = connection.execute(text("SELECT * FROM `records` WHERE `id`=:id"), {"id": record_id}).mappings().one()
                    return dict(row)
            finally:
                engine.dispose()
        raise AppStorageError(f"Unsupported managed app storage type: {source.kind}")

    def update_record(self, db: Session, app: GeneratedApp, record_id: str, data: dict[str, Any]) -> dict[str, Any]:
        source = self._source_for_app(db, app)
        cleaned = self.validate_record(source, data)
        if source.kind == "json_file":
            path = self._json_file(source)
            lock = self._path_lock(str(path))
            with lock:
                rows = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
                found = None
                for row in rows:
                    if str(row.get("id")) == record_id:
                        row.update(cleaned)
                        row["updated_at"] = datetime.now(timezone.utc).isoformat()
                        found = dict(row)
                        break
                if found is None:
                    raise AppStorageError("Application record not found.")
                self._atomic_json_write(path, rows)
                return found
        if source.kind == "mysql":
            try:
                numeric_id = int(record_id)
            except ValueError as exc:
                raise AppStorageError("Invalid application record ID.") from exc
            engine = self.connectors._engine(source)
            try:
                assignments = [f"{self._q(column)}=:v{index}" for index, column in enumerate(cleaned)]
                values = {f"v{index}": value for index, value in enumerate(cleaned.values())}
                values["id"] = numeric_id
                with engine.begin() as connection:
                    result = connection.execute(text(f"UPDATE `records` SET {', '.join(assignments)}, `updated_at`=CURRENT_TIMESTAMP(6) WHERE `id`=:id"), values)
                    if result.rowcount == 0:
                        row = connection.execute(text("SELECT * FROM `records` WHERE `id`=:id"), {"id": numeric_id}).mappings().first()
                        if row is None:
                            raise AppStorageError("Application record not found.")
                    row = connection.execute(text("SELECT * FROM `records` WHERE `id`=:id"), {"id": numeric_id}).mappings().one()
                    return dict(row)
            finally:
                engine.dispose()
        raise AppStorageError(f"Unsupported managed app storage type: {source.kind}")

    def delete_record(self, db: Session, app: GeneratedApp, record_id: str) -> None:
        source = self._source_for_app(db, app)
        if source.kind == "json_file":
            path = self._json_file(source)
            lock = self._path_lock(str(path))
            with lock:
                rows = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
                kept = [row for row in rows if str(row.get("id")) != record_id]
                if len(kept) == len(rows):
                    raise AppStorageError("Application record not found.")
                self._atomic_json_write(path, kept)
            return
        if source.kind == "mysql":
            try:
                numeric_id = int(record_id)
            except ValueError as exc:
                raise AppStorageError("Invalid application record ID.") from exc
            engine = self.connectors._engine(source)
            try:
                with engine.begin() as connection:
                    result = connection.execute(text("DELETE FROM `records` WHERE `id`=:id"), {"id": numeric_id})
                    if result.rowcount == 0:
                        raise AppStorageError("Application record not found.")
            finally:
                engine.dispose()
            return
        raise AppStorageError(f"Unsupported managed app storage type: {source.kind}")

    @staticmethod
    def _atomic_json_write(path: Path, rows: list[dict[str, Any]]) -> None:
        temp = path.with_suffix(path.suffix + ".tmp")
        temp.write_text(json.dumps(rows, ensure_ascii=False, default=str, indent=2), encoding="utf-8")
        temp.replace(path)

    def query_json_source(self, source: DataSource, query: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        if source.status != "active":
            raise DataSourceError("JSON application data source is stopped.")
        path = self._json_file(source)
        lock = self._path_lock(str(path))
        with lock:
            rows = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        query = query or {}
        op = str(query.get("operation") or "list")
        columns = {item["name"] for item in (source.config_json or {}).get("app_schema", [])}
        field = str(query.get("field") or "")
        group_by = str(query.get("group_by") or "")
        filters = query.get("filters") if isinstance(query.get("filters"), dict) else {}
        if set(filters) - columns or (field and field not in columns) or (group_by and group_by not in columns):
            raise DataSourceError("JSON application query references an unknown field.")
        rows = [row for row in rows if all(str(row.get(key, "")).casefold() == str(value).casefold() for key, value in filters.items())]
        if op in {"list", "list_files"}:
            limit = min(max(int(query.get("limit") or 100), 1), 500)
            selected = query.get("columns")
            if selected:
                if set(selected) - columns:
                    raise DataSourceError("JSON query selected an unknown field.")
                rows = [{key: row.get(key) for key in selected} for row in rows]
            return rows[-limit:][::-1]
        if op == "count":
            return [{"value": len(rows)}]
        if op == "group_by":
            counts: dict[str, int] = {}
            for row in rows:
                label = str(row.get(group_by) if row.get(group_by) is not None else "(empty)")
                counts[label] = counts.get(label, 0) + 1
            return [{group_by: key, "value": value} for key, value in sorted(counts.items(), key=lambda item: item[1], reverse=True)]
        if op in {"sum", "avg", "min", "max"}:
            values = []
            for row in rows:
                try:
                    if row.get(field) is not None:
                        values.append(float(row[field]))
                except (TypeError, ValueError):
                    continue
            if not values:
                result = 0 if op in {"sum", "avg"} else None
            else:
                result = {"sum": sum(values), "avg": sum(values) / len(values), "min": min(values), "max": max(values)}[op]
            return [{"value": result}]
        raise DataSourceError(f"Unsupported JSON app query operation: {op}")

    def storage_info(self, app: GeneratedApp) -> dict[str, Any]:
        info = (app.app_spec or {}).get("storage") or {}
        return {key: value for key, value in info.items() if key not in {"connection_url", "password", "credentials"}}


storage_planner = StoragePlanner()
app_storage_manager = AppStorageManager()
