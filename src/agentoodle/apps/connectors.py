from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse
from uuid import UUID

import httpx
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from agentoodle.config import get_settings
from agentoodle.models import DataSource, WorkspaceDataset, WorkspaceRecord


class DataSourceError(ValueError):
    pass


def _fernet() -> Fernet:
    settings = get_settings()
    secret = settings.data_source_encryption_key.strip()
    if not secret:
        raise DataSourceError(
            "DATA_SOURCE_ENCRYPTION_KEY is not configured. Generate a Fernet key and add it to .env before saving database credentials."
        )
    key = __import__("base64").urlsafe_b64encode(hashlib.sha256(secret.encode("utf-8")).digest())
    return Fernet(key)


def _encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def _decrypt(value: str) -> str:
    try:
        return _fernet().decrypt(value.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise DataSourceError("Could not decrypt data source credentials. Check DATA_SOURCE_ENCRYPTION_KEY.") from exc


def _safe_identifier(value: str, fallback: str = "uploaded_data") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", value.strip().lower())
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"{fallback}_{cleaned}"
    return cleaned[:60]


def _normalise_database_url(kind: str, url: str) -> str:
    parsed = urlparse(url)
    if parsed.hostname in {"localhost", "127.0.0.1"} and Path("/.dockerenv").exists():
        url = re.sub(r"(?<=[@/])(localhost|127\.0\.0\.1)(?=[:/]|$)", "host.docker.internal", url, count=1)   # the person's computer, seen from a container
    if parsed.scheme not in {"mysql", "mysql+pymysql", "postgres", "postgresql", "postgresql+psycopg"}:
        raise DataSourceError("Only MySQL and PostgreSQL connection URLs are supported.")
    if kind == "mysql":
        return url.replace("mysql://", "mysql+pymysql://", 1) if url.startswith("mysql://") else url
    if kind == "postgresql":
        if url.startswith("postgres://"):
            return url.replace("postgres://", "postgresql+psycopg://", 1)
        if url.startswith("postgresql://"):
            return url.replace("postgresql://", "postgresql+psycopg://", 1)
        return url
    raise DataSourceError("Unsupported database kind.")


class DataConnectorManager:
    """Read-only connector manager for MySQL, PostgreSQL, uploaded files and REST APIs."""

    def _engine(self, source: DataSource) -> Engine:
        if source.kind == "sqlite_file":
            path = (source.config_json or {}).get("sqlite_path")
            if not path:
                raise DataSourceError("Uploaded file database path is missing.")
            resolved = Path(path).resolve()
            workspace = get_settings().workspace_dir.resolve()
            if workspace not in resolved.parents:
                raise DataSourceError("File data source escaped the configured workspace.")
            return create_engine(f"sqlite:///{resolved.as_posix()}", future=True)
        if source.kind in {"mysql", "postgresql"}:
            if not source.encrypted_connection:
                raise DataSourceError("Database connection credentials are missing.")
            return create_engine(_decrypt(source.encrypted_connection), pool_pre_ping=True, future=True)
        raise DataSourceError(f"{source.kind} does not use a SQL engine.")

    def connect_filesystem(self, db, *, name: str, relative_path: str = "tracked_files") -> DataSource:
        """Track file metadata in a directory confined to the mounted Agentoodle workspace."""
        raw = Path(relative_path)
        if raw.is_absolute() or ".." in raw.parts:
            raise DataSourceError("Filesystem source path must be relative to the Agentoodle workspace.")
        root = get_settings().workspace_dir.resolve()
        folder = (root / raw).resolve()
        if folder != root and root not in folder.parents:
            raise DataSourceError("Filesystem source path escapes the configured workspace.")
        folder.mkdir(parents=True, exist_ok=True)
        source = DataSource(name=name.strip() or "Workspace files", kind="filesystem", status="active",
                            config_json={"relative_path": raw.as_posix(), "read_only": True, "connector": "workspace_filesystem"},
                            schema_json={"columns": [
                                {"name": "name", "type": "text"}, {"name": "relative_path", "type": "text"},
                                {"name": "extension", "type": "text"}, {"name": "size_bytes", "type": "number"},
                                {"name": "modified_at", "type": "datetime"}, {"name": "sha256", "type": "text"},
                            ], "tables": [{"name": "files", "columns": [
                                {"name": "name", "type": "text"}, {"name": "relative_path", "type": "text"},
                                {"name": "extension", "type": "text"}, {"name": "size_bytes", "type": "number"},
                                {"name": "modified_at", "type": "datetime"}, {"name": "sha256", "type": "text"},
                            ], "foreign_keys": []}]})
        db.add(source)
        db.flush()
        return source

    def query_filesystem(self, source: DataSource, query: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        if source.status != "active":
            raise DataSourceError("Filesystem source is stopped.")
        query = query or {}
        raw = Path(str((source.config_json or {}).get("relative_path") or "tracked_files"))
        if raw.is_absolute() or ".." in raw.parts:
            raise DataSourceError("Invalid filesystem source path.")
        root = get_settings().workspace_dir.resolve()
        folder = (root / raw).resolve()
        if folder != root and root not in folder.parents:
            raise DataSourceError("Filesystem source escaped the workspace.")
        if not folder.exists() or not folder.is_dir():
            return []
        files: list[dict[str, Any]] = []
        for item in folder.rglob("*"):
            if len(files) >= 5000:
                break
            try:
                if not item.is_file() or item.is_symlink() or item.name.startswith("."):
                    continue
                resolved = item.resolve()
                if root not in resolved.parents:
                    continue
                stat = item.stat()
                digest = ""
                if stat.st_size <= 25 * 1024 * 1024:
                    hasher = hashlib.sha256()
                    with item.open("rb") as handle:
                        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                            hasher.update(chunk)
                    digest = hasher.hexdigest()
                files.append({"name": item.name, "relative_path": resolved.relative_to(root).as_posix(),
                              "extension": item.suffix.lower() or "(no extension)", "size_bytes": stat.st_size,
                              "modified_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(), "sha256": digest})
            except (OSError, PermissionError):
                continue
        operation = str(query.get("operation") or "list_files")
        if operation == "count_files":
            return [{"value": len(files)}]
        if operation == "group_by":
            group_by = str(query.get("group_by") or "extension")
            if group_by not in {"extension"}:
                raise DataSourceError("Filesystem grouping supports only extension.")
            counts: dict[str, int] = {}
            for row in files:
                key = str(row.get(group_by) or "(empty)")
                counts[key] = counts.get(key, 0) + 1
            return [{group_by: key, "value": count} for key, count in sorted(counts.items(), key=lambda pair: pair[1], reverse=True)]
        if operation not in {"list", "list_files"}:
            raise DataSourceError(f"Unsupported filesystem operation: {operation}")
        return files[:min(max(int(query.get("limit") or 200), 1), 500)]

    def connect(self, db, *, name: str, kind: str, connection_url: str) -> DataSource:
        if kind not in {"mysql", "postgresql"}:
            raise DataSourceError("kind must be mysql or postgresql for SQL connections.")
        normalised = _normalise_database_url(kind, connection_url.strip())
        source = DataSource(name=name.strip(), kind=kind, encrypted_connection=_encrypt(normalised),
                            config_json={"read_only": True, "connector": "sqlalchemy"})
        db.add(source)
        db.flush()
        try:
            source.schema_json = self.discover_sql_schema(source)
            source.last_checked_at = datetime.now(timezone.utc)
            source.status = "active"
        except Exception as exc:
            db.delete(source)
            secret = urlparse(normalised).password
            said = str(getattr(exc, "orig", None) or exc)
            raise DataSourceError("Could not connect: " + (said.replace(secret, "***") if secret else said)[:400]) from None
        db.flush()
        return source

    async def connect_rest(self, db, *, name: str, base_url: str, sample_path: str = "/", headers: dict[str, str] | None = None) -> DataSource:
        parsed = urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
            raise DataSourceError("REST base URL must be an http(s) URL without embedded credentials.")
        secrets = json.dumps({"headers": headers or {}}, ensure_ascii=False)
        source = DataSource(name=name.strip(), kind="rest", encrypted_connection=_encrypt(secrets),
                            config_json={"base_url": base_url.rstrip("/"), "sample_path": sample_path,
                                         "read_only": True, "connector": "httpx"})
        db.add(source)
        db.flush()
        source.schema_json = await self.discover_rest_schema(source)
        source.last_checked_at = datetime.now(timezone.utc)
        source.status = "active"
        db.flush()
        return source

    def upload_file(self, db, *, name: str, filename: str, content: bytes) -> DataSource:
        """Import tabular uploads directly into Agentoodle's PostgreSQL workspace tables.

        No per-upload SQLite files or secondary database engines are created.
        """
        suffix = Path(filename).suffix.lower()
        if suffix not in {".csv", ".json", ".xlsx"}:
            raise DataSourceError("AI Board file sources currently support CSV, JSON and XLSX files.")
        if not content or len(content) > 25 * 1024 * 1024:
            raise DataSourceError("File must be non-empty and no larger than 25 MB.")
        rows, columns = self._read_tabular_file(suffix, content)
        if not columns:
            raise DataSourceError("The uploaded file has no columns.")
        if len(rows) > 100_000:
            raise DataSourceError("Uploaded file exceeds the 100,000 row limit.")
        from agentoodle.apps.workspace import workspace_manager
        column_schema = [{"name": col, "type": "text", "description": "Imported from uploaded file", "options": None}
                         for col in columns]
        # Column names are made unique by _read_tabular_file, so records remain aligned
        # with the schema even when source headers sanitize to the same identifier.
        if len(column_schema) > 18:
            raise DataSourceError("Uploaded files may contain at most 18 columns in this MVP.")
        blueprint = {"name": name.strip() or Path(filename).stem,
                     "description": f"Imported file {Path(filename).name}; rows are stored in Agentoodle PostgreSQL workspace storage.",
                     "columns": column_schema}
        dataset, source = workspace_manager.create_dataset(db, blueprint)
        source.config_json = {**(source.config_json or {}), "source_type": "file_upload",
                              "filename": Path(filename).name, "row_count": len(rows), "read_only": False}
        for row in rows:
            payload = {column["name"]: self._stringify(row.get(column["name"])) for column in column_schema}
            db.add(WorkspaceRecord(dataset_id=dataset.id,
                                   data_json=workspace_manager.validate_record(dataset, payload), status="active"))
        source.last_checked_at = datetime.now(timezone.utc)
        db.flush()
        return source

    @staticmethod
    def _stringify(value: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False)
        return str(value)

    @staticmethod
    def _unique_headers(headers: list[Any]) -> list[str]:
        """Sanitize headers while retaining a stable, unique source-to-schema mapping."""
        result: list[str] = []
        seen: set[str] = set()
        for index, raw in enumerate(headers):
            base = _safe_identifier(str(raw or f"column_{index + 1}"), "column")
            candidate = base
            suffix = 2
            while candidate in seen:
                tail = f"_{suffix}"
                candidate = f"{base[:60-len(tail)]}{tail}"
                suffix += 1
            seen.add(candidate)
            result.append(candidate)
        return result

    def _read_tabular_file(self, suffix: str, content: bytes) -> tuple[list[dict[str, Any]], list[str]]:
        try:
            if suffix == ".xlsx":
                try:
                    from openpyxl import load_workbook
                except ImportError as exc:
                    raise DataSourceError("Install the openpyxl dependency to upload XLSX workbooks.") from exc
                workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
                try:
                    sheet = workbook.active
                    values = sheet.iter_rows(values_only=True)
                    headers = list(next(values, ()))
                    columns = self._unique_headers(headers)
                    rows = []
                    for count, values_row in enumerate(values):
                        if count >= 100_000:
                            raise DataSourceError("XLSX uploads are limited to 100,000 rows in the MVP.")
                        rows.append({columns[idx]: value for idx, value in enumerate(values_row[:len(columns)])})
                    return rows, columns
                finally:
                    workbook.close()
            if suffix == ".csv":
                text_content = content.decode("utf-8-sig")
                reader = csv.reader(io.StringIO(text_content))
                headers = next(reader, [])
                columns = self._unique_headers(headers)
                rows = []
                for count, values in enumerate(reader):
                    if count >= 100_000:
                        raise DataSourceError("CSV uploads are limited to 100,000 rows in the MVP.")
                    rows.append({columns[idx]: value for idx, value in enumerate(values[:len(columns)])})
                return rows, columns
            parsed = json.loads(content.decode("utf-8"))
            if isinstance(parsed, dict):
                parsed = parsed.get("data", parsed.get("rows", [parsed]))
            if not isinstance(parsed, list) or (parsed and not isinstance(parsed[0], dict)):
                raise DataSourceError("JSON must contain an array of objects, or an object with a data/rows array.")
            if len(parsed) > 100_000:
                raise DataSourceError("JSON uploads are limited to 100,000 rows in the MVP.")
            original_columns = list(dict.fromkeys(str(key) for row in parsed for key in row.keys()))
            columns = self._unique_headers(original_columns)
            mapping = dict(zip(original_columns, columns, strict=True))
            rows = [{mapping[str(key)]: value for key, value in row.items() if str(key) in mapping} for row in parsed]
            return rows, columns
        except UnicodeDecodeError as exc:
            raise DataSourceError("File must be UTF-8 encoded.") from exc
        except json.JSONDecodeError as exc:
            raise DataSourceError(f"Invalid JSON file: {exc}") from exc

    def discover_sql_schema(self, source: DataSource) -> dict[str, Any]:
        engine = self._engine(source)
        try:
            inspector = inspect(engine)
            tables: list[dict[str, Any]] = []
            for table_name in inspector.get_table_names()[:200]:
                columns = inspector.get_columns(table_name)
                pk = inspector.get_pk_constraint(table_name).get("constrained_columns") or []
                fks = inspector.get_foreign_keys(table_name)
                tables.append({
                    "name": table_name,
                    "columns": [{"name": col["name"], "type": str(col["type"]), "nullable": bool(col.get("nullable", True)),
                                 "primary_key": col["name"] in pk} for col in columns],
                    "foreign_keys": [{"columns": fk.get("constrained_columns", []), "references_table": fk.get("referred_table"),
                                      "references_columns": fk.get("referred_columns", [])} for fk in fks],
                })
            return {"tables": tables, "discovered_at": datetime.now(timezone.utc).isoformat()}
        finally:
            engine.dispose()

    async def discover_rest_schema(self, source: DataSource) -> dict[str, Any]:
        payload = await self.query_rest(source, (source.config_json or {}).get("sample_path", "/"), {})
        rows = payload if isinstance(payload, list) else payload.get("data", payload.get("results", [payload])) if isinstance(payload, dict) else []
        sample = rows[0] if rows and isinstance(rows[0], dict) else (payload if isinstance(payload, dict) else {})
        return {"tables": [{"name": "response", "columns": [{"name": str(k), "type": type(v).__name__, "nullable": True, "primary_key": False} for k, v in sample.items()], "foreign_keys": []}],
                "sample_path": (source.config_json or {}).get("sample_path", "/"), "discovered_at": datetime.now(timezone.utc).isoformat()}

    def get_secret_headers(self, source: DataSource) -> dict[str, str]:
        if not source.encrypted_connection:
            return {}
        parsed = json.loads(_decrypt(source.encrypted_connection))
        return parsed.get("headers", {})

    async def query_rest(self, source: DataSource, path: str, params: dict[str, Any]) -> Any:
        config = source.config_json or {}
        base_url = config.get("base_url", "").rstrip("/")
        decoded_path = unquote(path or "")
        parsed_path = urlparse(decoded_path)
        path_segments = decoded_path.split("/")
        if (
            not decoded_path.startswith("/")
            or decoded_path.startswith("//")
            or parsed_path.scheme
            or parsed_path.netloc
            or parsed_path.fragment
            or parsed_path.query
            or "\\" in decoded_path
            or any(segment in {".", ".."} for segment in path_segments)
            or len(decoded_path) > 500
        ):
            raise DataSourceError("REST widget path must be a safe path relative to the configured API base URL.")
        timeout = get_settings().app_query_timeout_seconds
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout),
            follow_redirects=False,
            limits=httpx.Limits(max_connections=4, max_keepalive_connections=2),
        ) as client:
            response = await client.get(base_url + decoded_path, params=params, headers=self.get_secret_headers(source))
            response.raise_for_status()
            if len(response.content) > 10 * 1024 * 1024:
                raise DataSourceError("REST response exceeded the 10 MB AI Board payload limit.")
            try:
                return response.json()
            except ValueError as exc:
                raise DataSourceError("REST data sources must return JSON responses.") from exc

    def validate_select(self, source: DataSource, sql: str) -> str:
        """Conservative SELECT-only guard; allow only tables discovered from this source.

        The MVP intentionally supports a conservative SQL subset rather than exposing an
        arbitrary SQL console. Database credentials should also be read-only.
        """
        dialect = {"mysql": "mysql", "postgresql": "postgres", "sqlite_file": "sqlite"}.get(source.kind)
        if not dialect:
            raise DataSourceError("This source does not support SQL queries.")
        query = sql.strip()
        if query.endswith(";"):
            query = query[:-1].rstrip()
        if not query or ";" in query:
            raise DataSourceError("Only one SQL statement is allowed per widget.")
        if "--" in query or "/*" in query or "*/" in query or "#" in query:
            raise DataSourceError("SQL comments are not permitted in generated dashboard queries.")
        if not re.match(r"(?is)^select\b", query):
            raise DataSourceError("Only a read-only SELECT query is permitted. WITH/CTE statements are disabled in the MVP.")
        # Remove string literals before checking blocked tokens and table names.
        scrubbed = re.sub(r"'(?:''|[^'])*'", "''", query)
        blocked = re.compile(
            r"\b(insert|update|delete|drop|alter|create|truncate|grant|revoke|execute|exec|call|copy|"
            r"vacuum|attach|detach|pragma|into|outfile|dumpfile|load_file|pg_read_file|pg_write_file|pg_ls_dir|"
            r"lo_import|lo_export|dblink|xp_cmdshell|sleep|pg_sleep|benchmark|nextval|setval|set_config|"
            r"load_extension|sqlite_load_extension|readfile|writefile|sys_exec|sys_eval|openrowset|openquery)\b",
            re.IGNORECASE,
        )
        if blocked.search(scrubbed):
            raise DataSourceError("The query contains a blocked SQL operation or function.")
        if re.search(r"(?is)\b(union|intersect|except)\b", scrubbed):
            raise DataSourceError("Set operators are disabled in generated dashboard SQL in the MVP.")
        if re.search(r"(?is)\bfor\s+(update|share)\b|\block\s+in\s+share\s+mode\b", scrubbed):
            raise DataSourceError("Locking reads are not permitted for dashboard queries.")
        allowed = {str(item.get("name", "")).lower() for item in (source.schema_json or {}).get("tables", [])}
        if not allowed:
            raise DataSourceError("No tables have been discovered for this data source.")
        # Conservative table reference extraction. Explicit JOINs are supported; comma joins
        # are rejected so every referenced relation must be checked against the schema allowlist.
        from_match = re.search(r"(?is)\bfrom\b(.+?)(?=\bwhere\b|\bgroup\s+by\b|\border\s+by\b|\bhaving\b|\blimit\b|\boffset\b|\bunion\b|$)", scrubbed)
        if not from_match:
            if re.search(r"(?is)\bfrom\b", scrubbed):
                raise DataSourceError("Could not safely parse the FROM clause.")
            # SELECT literal expressions are useful for static KPI widgets.
            return query + f" LIMIT {get_settings().app_max_rows}"
        from_clause = from_match.group(1)
        if "," in from_clause:
            raise DataSourceError("Comma joins are not supported. Use explicit JOIN ... ON syntax.")
        references = re.findall(
            r"(?is)(?:\bfrom\b|\bjoin\b)\s+((?:[A-Za-z_][\w$]*\.)?[A-Za-z_][\w$]*|\"[^\"]+\"|`[^`]+`)",
            scrubbed,
        )
        cleaned_refs = [item.replace('"', "").replace("`", "").split(".")[-1].lower() for item in references]
        # Permit CTE-free derived subqueries only if each underlying table is still found.
        if not cleaned_refs:
            raise DataSourceError("Could not identify the source table in the SQL query.")
        unknown = [name for name in cleaned_refs if name not in allowed]
        if unknown:
            raise DataSourceError(f"Query references unknown or non-discovered tables: {', '.join(unknown)}")
        # Normalize a single trailing LIMIT to the configured maximum.
        max_rows = get_settings().app_max_rows
        limit_match = re.search(r"(?is)\blimit\s+(\d+)\s*$", query)
        if limit_match:
            requested = int(limit_match.group(1))
            if requested > max_rows:
                query = query[:limit_match.start()] + f"LIMIT {max_rows}"
        else:
            query += f" LIMIT {max_rows}"
        return query

    def query_sql(self, source: DataSource, sql: str) -> list[dict[str, Any]]:
        if source.status != "active":
            raise DataSourceError("Data source is stopped. Resume it before refreshing this AI Board.")
        safe_sql = self.validate_select(source, sql)
        engine = self._engine(source)
        try:
            with engine.connect() as connection:
                with connection.begin():
                    dialect = connection.dialect.name
                    timeout_ms = max(1000, int(get_settings().app_query_timeout_seconds * 1000))
                    if dialect == "postgresql":
                        connection.exec_driver_sql("SET TRANSACTION READ ONLY")
                        connection.exec_driver_sql(f"SET LOCAL statement_timeout = {timeout_ms}")
                    elif dialect == "mysql":
                        # This applies to the current transaction; the configured DB account
                        # should additionally be granted SELECT-only permissions.
                        connection.exec_driver_sql("SET TRANSACTION READ ONLY")
                    elif dialect == "sqlite":
                        connection.exec_driver_sql("PRAGMA query_only = ON")
                        raw_connection = connection.connection.driver_connection
                        deadline_steps = max(1000, timeout_ms * 1000)
                        raw_connection.set_progress_handler(lambda: 1, deadline_steps)
                    result = connection.execute(text(safe_sql))
                    rows = [dict(row._mapping) for row in result.fetchmany(get_settings().app_max_rows)]
                    if dialect == "sqlite":
                        connection.connection.driver_connection.set_progress_handler(None, 0)
                    return rows
        except SQLAlchemyError as exc:
            raise DataSourceError(f"Data query failed: {str(exc)[:500]}") from exc
        finally:
            engine.dispose()

    def serialise_source(self, source: DataSource) -> dict[str, Any]:
        return {"id": str(source.id), "name": source.name, "kind": source.kind, "status": source.status,
                "schema": source.schema_json or {}, "config": {k: v for k, v in (source.config_json or {}).items() if k not in {"sqlite_path"}},
                "last_checked_at": source.last_checked_at.isoformat() if source.last_checked_at else None,
                "created_at": source.created_at.isoformat() if source.created_at else None}


data_connector_manager = DataConnectorManager()
