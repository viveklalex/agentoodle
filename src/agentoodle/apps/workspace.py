from __future__ import annotations

import json
import re
from datetime import date, datetime, timezone
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.llm.roles import role_model
from agentoodle.llm.ollama import OllamaClient
from agentoodle.models import DataSource, WorkspaceDataset, WorkspaceRecord


class WorkspaceDataError(ValueError):
    pass


class WorkspaceManager:
    """PostgreSQL-backed, schema-described datasets for user-created mini-apps.

    Data stays in ordinary PostgreSQL tables (workspace_datasets/workspace_records).
    User prompts never trigger dynamic SQL DDL or create another database server.
    """

    def __init__(self) -> None:
        self.ollama = OllamaClient()

    @staticmethod
    def _identifier(raw: str) -> str:
        value = re.sub(r"[^a-zA-Z0-9_]", "_", str(raw).strip().lower())
        value = re.sub(r"_+", "_", value).strip("_")
        if not value or value[0].isdigit():
            value = f"field_{value}"
        return value[:48]

    @staticmethod
    def _job_blueprint(prompt: str) -> dict[str, Any]:
        return {
            "name": "Job Applications",
            "description": "A private workspace dataset for tracking job opportunities and application progress.",
            "columns": [
                {"name": "company", "type": "text", "description": "Employer name"},
                {"name": "role", "type": "text", "description": "Job title"},
                {"name": "location", "type": "text", "description": "Job location or remote"},
                {"name": "job_url", "type": "url", "description": "Canonical job listing URL"},
                {"name": "source", "type": "text", "description": "Where the job was found"},
                {"name": "status", "type": "select", "options": ["saved", "applied", "assessment", "interview", "offer", "rejected", "withdrawn"]},
                {"name": "applied_at", "type": "date"},
                {"name": "last_checked_at", "type": "datetime"},
                {"name": "next_follow_up", "type": "date"},
                {"name": "salary_range", "type": "text"},
                {"name": "recruiter", "type": "text"},
                {"name": "notes", "type": "text"},
            ],
        }

    @staticmethod
    def _file_blueprint(prompt: str) -> dict[str, Any]:
        return {
            "name": "Tracked Files",
            "description": "A live inventory of files in the configured Agentoodle workspace folder.",
            "columns": [
                {"name": "name", "type": "text"}, {"name": "relative_path", "type": "text"},
                {"name": "extension", "type": "text"}, {"name": "size_bytes", "type": "number"},
                {"name": "modified_at", "type": "datetime"}, {"name": "sha256", "type": "text"},
            ],
        }

    @staticmethod
    def _generic_blueprint(prompt: str) -> dict[str, Any]:
        return {
            "name": "My Workspace Tracker",
            "description": f"A structured workspace created from: {prompt[:400]}",
            "columns": [
                {"name": "item", "type": "text", "description": "Name or title"},
                {"name": "category", "type": "text"},
                {"name": "status", "type": "select", "options": ["new", "in_progress", "blocked", "completed", "archived"]},
                {"name": "owner", "type": "text"},
                {"name": "priority", "type": "select", "options": ["low", "medium", "high", "urgent"]},
                {"name": "due_date", "type": "date"},
                {"name": "value", "type": "number"},
                {"name": "source", "type": "text"},
                {"name": "notes", "type": "text"},
            ],
        }

    async def blueprint_from_prompt(self, prompt: str) -> dict[str, Any]:
        text_prompt = prompt.lower()
        if any(token in text_prompt for token in ("job application", "job applications", "job search", "track jobs", "job tracker")):
            fallback = self._job_blueprint(prompt)
        elif any(token in text_prompt for token in ("local file", "local files", "folder", "filesystem", "file changes")):
            fallback = self._file_blueprint(prompt)
        else:
            fallback = self._generic_blueprint(prompt)

        system = (
            "Design a compact data schema for a user's requested personal workspace app. "
            "Return JSON only: {name, description, columns:[{name,type,description,options}]}. "
            "Use 1-18 columns, safe snake_case column names, and types only text, number, date, datetime, boolean, url, select. "
            "Do not invent records or fill the dataset with sample data. Keep the schema suitable for adding/updating records later."
        )
        try:
            result = await self.ollama.chat(
                model=role_model("coding"), messages=[{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                temperature=0.1, response_format="json",
            )
            raw = (result.get("content") or "").strip()
            if raw.startswith("```"):
                raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE)
            candidate = json.loads(raw)
            return self.validate_blueprint(candidate, fallback)
        except Exception:
            return self.validate_blueprint(fallback, fallback)

    def validate_blueprint(self, blueprint: dict[str, Any], fallback: dict[str, Any] | None = None) -> dict[str, Any]:
        if not isinstance(blueprint, dict):
            blueprint = fallback or self._generic_blueprint("workspace tracker")
        columns = blueprint.get("columns")
        if not isinstance(columns, list) or not 1 <= len(columns) <= 18:
            blueprint = fallback or self._generic_blueprint("workspace tracker")
            columns = blueprint["columns"]
        allowed_types = {"text", "number", "date", "datetime", "boolean", "url", "select"}
        cleaned: list[dict[str, Any]] = []
        seen: set[str] = set()
        for col in columns:
            if not isinstance(col, dict):
                continue
            name = self._identifier(str(col.get("name") or ""))
            if name in seen:
                continue
            seen.add(name)
            kind = str(col.get("type") or "text").lower()
            if kind not in allowed_types:
                kind = "text"
            options = col.get("options") if kind == "select" else None
            if options is not None and (not isinstance(options, list) or len(options) > 30):
                options = None
            cleaned.append({"name": name, "type": kind, "description": str(col.get("description") or "")[:300],
                            "options": [str(v)[:80] for v in options] if options else None})
        if len(cleaned) < 1:
            return self.validate_blueprint(fallback or self._generic_blueprint("workspace tracker"), None)
        return {"name": str(blueprint.get("name") or "My Workspace")[:160],
                "description": str(blueprint.get("description") or "A user-created Agentoodle workspace.")[:2000],
                "columns": cleaned}

    def create_dataset(self, db: Session, blueprint: dict[str, Any], *, created_by_agent_id: UUID | None = None,
                       created_by_task_id: UUID | None = None) -> tuple[WorkspaceDataset, DataSource]:
        clean = self.validate_blueprint(blueprint)
        dataset = WorkspaceDataset(name=clean["name"], description=clean["description"],
                                   schema_json={"columns": clean["columns"]}, status="active",
                                   created_by_agent_id=created_by_agent_id, created_by_task_id=created_by_task_id)
        db.add(dataset)
        db.flush()
        table_name = self._identifier(clean["name"]) or "workspace_data"
        schema = {"tables": [{"name": table_name, "columns": [
            {"name": col["name"], "type": col["type"], "nullable": True, "primary_key": False}
            for col in clean["columns"]
        ], "foreign_keys": []}], "columns": clean["columns"]}
        source = DataSource(name=clean["name"], kind="workspace", status="active",
                            config_json={"dataset_id": str(dataset.id), "managed": True, "read_only": False},
                            schema_json=schema, created_by_agent_id=created_by_agent_id,
                            created_by_task_id=created_by_task_id)
        db.add(source)
        db.flush()
        return dataset, source

    def get_dataset_for_source(self, db: Session, source: DataSource) -> WorkspaceDataset:
        dataset_id = (source.config_json or {}).get("dataset_id")
        if not dataset_id:
            raise WorkspaceDataError("Workspace data source is missing its dataset reference.")
        dataset = db.get(WorkspaceDataset, UUID(str(dataset_id)))
        if not dataset or dataset.status != "active":
            raise WorkspaceDataError("Workspace dataset is missing or stopped.")
        return dataset

    @staticmethod
    def validate_record(dataset: WorkspaceDataset, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise WorkspaceDataError("Record must be a JSON object.")
        allowed = {col["name"]: col for col in (dataset.schema_json or {}).get("columns", [])}
        unknown = set(payload) - set(allowed)
        if unknown:
            raise WorkspaceDataError(f"Unknown fields: {', '.join(sorted(unknown))}")
        cleaned: dict[str, Any] = {}
        for key, value in payload.items():
            col = allowed[key]
            if value is None:
                cleaned[key] = None
            elif col["type"] == "number":
                try:
                    cleaned[key] = float(value)
                except (TypeError, ValueError) as exc:
                    raise WorkspaceDataError(f"Field '{key}' must be numeric.") from exc
            elif col["type"] == "boolean":
                if not isinstance(value, bool):
                    raise WorkspaceDataError(f"Field '{key}' must be true or false.")
                cleaned[key] = value
            elif col["type"] == "select":
                options = col.get("options") or []
                if options and str(value) not in options:
                    raise WorkspaceDataError(f"Field '{key}' must be one of: {', '.join(options)}")
                cleaned[key] = str(value)[:500]
            else:
                cleaned[key] = str(value)[:10000]
        return cleaned

    def add_record(self, db: Session, dataset: WorkspaceDataset, payload: dict[str, Any]) -> WorkspaceRecord:
        record = WorkspaceRecord(dataset_id=dataset.id, data_json=self.validate_record(dataset, payload), status="active")
        db.add(record)
        db.flush()
        return record

    def list_records(self, db: Session, dataset: WorkspaceDataset, limit: int = 500) -> list[WorkspaceRecord]:
        return list(db.scalars(select(WorkspaceRecord).where(WorkspaceRecord.dataset_id == dataset.id,
                                                              WorkspaceRecord.status == "active")
                               .order_by(WorkspaceRecord.updated_at.desc()).limit(min(max(limit, 1), 500))))

    def query(self, db: Session, source: DataSource, query: dict[str, Any]) -> list[dict[str, Any]]:
        """Query a managed dataset without silently under-counting large imports.

        Aggregate operations stream all active rows in bounded batches. Tabular display
        operations intentionally return at most 500 recent rows.
        """
        dataset = self.get_dataset_for_source(db, source)
        op = str(query.get("operation") or "list")
        field = str(query.get("field") or "")
        limit = min(max(int(query.get("limit") or 100), 1), 500)
        columns = {col["name"] for col in (dataset.schema_json or {}).get("columns", [])}
        group_by = str(query.get("group_by") or "")
        filters = query.get("filters") or {}
        if not isinstance(filters, dict):
            raise WorkspaceDataError("filters must be an object of field/value pairs.")
        unknown_filters = set(filters) - columns
        if unknown_filters:
            raise WorkspaceDataError(f"Unknown filter fields: {', '.join(sorted(unknown_filters))}")
        if field and field not in columns:
            raise WorkspaceDataError(f"Unknown dataset field: {field}")
        if group_by and group_by not in columns:
            raise WorkspaceDataError(f"Unknown group_by field: {group_by}")

        if op == "list":
            sort_by = str(query.get("sort_by") or "")
            if sort_by and sort_by not in columns:
                raise WorkspaceDataError(f"Unknown sort field: {sort_by}")
            records: list[dict[str, Any]] = []
            statement = select(WorkspaceRecord.data_json).where(
                WorkspaceRecord.dataset_id == dataset.id,
                WorkspaceRecord.status == "active",
            ).order_by(WorkspaceRecord.updated_at.desc()).execution_options(yield_per=1000)
            for data in db.scalars(statement):
                row = data or {}
                if filters and not all(str(row.get(key, "")).casefold() == str(value).casefold()
                                       for key, value in filters.items()):
                    continue
                records.append(row)
                if len(records) >= limit:
                    break
            if sort_by:
                records.sort(key=lambda row: str(row.get(sort_by) or ""),
                             reverse=str(query.get("sort_order") or "desc").lower() == "desc")
            requested = query.get("columns")
            if isinstance(requested, list):
                unknown_columns = set(requested) - columns
                if unknown_columns:
                    raise WorkspaceDataError(f"Unknown selected columns: {', '.join(sorted(unknown_columns))}")
                records = [{key: row.get(key) for key in requested} for row in records]
            return records

        if op not in {"count", "sum", "avg", "min", "max", "group_by"}:
            raise WorkspaceDataError(f"Unsupported workspace operation: {op}")
        if op in {"sum", "avg", "min", "max"} and not field:
            raise WorkspaceDataError(f"Workspace {op} query requires a field.")
        if op == "group_by" and not group_by:
            raise WorkspaceDataError("group_by queries require group_by field.")
        aggregate = str(query.get("aggregate") or "count")
        if op == "group_by" and aggregate not in {"count", "sum", "avg"}:
            raise WorkspaceDataError("Allowed group aggregations: count, sum, avg.")
        if op == "group_by" and aggregate in {"sum", "avg"} and not field:
            raise WorkspaceDataError(f"Grouped {aggregate} queries require a numeric field.")

        statement = select(WorkspaceRecord.data_json).where(
            WorkspaceRecord.dataset_id == dataset.id,
            WorkspaceRecord.status == "active",
        ).execution_options(yield_per=1000)
        count = 0
        numeric_values: list[float] = []
        grouped_counts: dict[str, int] = {}
        grouped_values: dict[str, list[float]] = {}
        for data in db.scalars(statement):
            row = data or {}
            if filters and not all(str(row.get(key, "")).casefold() == str(value).casefold()
                                   for key, value in filters.items()):
                continue
            count += 1
            if op in {"sum", "avg", "min", "max"}:
                try:
                    if row.get(field) is not None:
                        numeric_values.append(float(row[field]))
                except (TypeError, ValueError):
                    continue
            elif op == "group_by":
                group_key = str(row.get(group_by) if row.get(group_by) is not None else "(empty)")
                grouped_counts[group_key] = grouped_counts.get(group_key, 0) + 1
                if aggregate in {"sum", "avg"}:
                    try:
                        if row.get(field) is not None:
                            grouped_values.setdefault(group_key, []).append(float(row[field]))
                    except (TypeError, ValueError):
                        grouped_values.setdefault(group_key, [])

        if op == "count":
            return [{"value": count}]
        if op in {"sum", "avg", "min", "max"}:
            if not numeric_values:
                value = 0 if op in {"sum", "avg"} else None
            else:
                value = {"sum": sum(numeric_values), "avg": sum(numeric_values) / len(numeric_values),
                         "min": min(numeric_values), "max": max(numeric_values)}[op]
            return [{"value": value}]
        grouped_rows = []
        for key, grouped_count in grouped_counts.items():
            values = grouped_values.get(key, [])
            if aggregate == "count":
                value = grouped_count
            elif aggregate == "sum":
                value = sum(values)
            else:
                value = sum(values) / len(values) if values else 0
            grouped_rows.append({group_by: key, "value": value})
        return sorted(grouped_rows, key=lambda item: item["value"], reverse=True)[:limit]


workspace_manager = WorkspaceManager()
