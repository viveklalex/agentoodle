from __future__ import annotations

import json
import re
from typing import Any

from agentoodle.apps.connectors import DataConnectorManager, DataSourceError
from agentoodle.llm.roles import role_model
from agentoodle.llm.ollama import OllamaClient
from agentoodle.models import DataSource, GeneratedApp


class AppGenerationError(ValueError):
    pass


class AppGenerator:
    """Generate and validate declarative AI Board specifications with Ollama."""

    def __init__(self) -> None:
        self.ollama = OllamaClient()
        self.connectors = DataConnectorManager()

    @staticmethod
    def _fallback(prompt: str, sources: list[DataSource]) -> dict[str, Any]:
        if not sources:
            raise AppGenerationError("Connect or upload at least one data source before generating an AI Board.")
        source = sources[0]
        tables = (source.schema_json or {}).get("tables", [])
        if source.kind == "filesystem":
            return {
                "version": 1, "title": "Workspace File Monitor",
                "description": "Live inventory of files in the configured workspace folder.", "refresh_seconds": 10,
                "widgets": [
                    {"id": "file-count", "type": "metric", "title": "Tracked files", "source_id": str(source.id), "query": {"operation": "count_files"}, "value_field": "value"},
                    {"id": "extensions", "type": "bar", "title": "Files by extension", "source_id": str(source.id), "query": {"operation": "group_by", "group_by": "extension"}, "category_field": "extension", "value_field": "value"},
                    {"id": "file-list", "type": "table", "title": "Latest file inventory", "source_id": str(source.id), "query": {"operation": "list_files", "limit": 100}},
                ],
            }
        if source.kind == "json_file":
            columns = (source.schema_json or {}).get("columns", [])
            fields = {col.get("name") for col in columns}
            widgets = [
                {"id": "record-count", "type": "metric", "title": "Records", "source_id": str(source.id),
                 "query": {"operation": "count"}, "value_field": "value"},
                {"id": "records", "type": "table", "title": "Latest records", "source_id": str(source.id),
                 "query": {"operation": "list", "limit": 100}, "columns": list(fields)[:10]},
            ]
            if "status" in fields:
                widgets.insert(1, {"id": "by-status", "type": "bar", "title": "Records by status", "source_id": str(source.id),
                                   "query": {"operation": "group_by", "group_by": "status"},
                                   "category_field": "status", "value_field": "value"})
            return {"version": 1, "title": source.name, "description": f"A lightweight app stored in a per-app JSON file.",
                    "refresh_seconds": 15, "widgets": widgets}
        if source.kind == "workspace":
            columns = (source.schema_json or {}).get("columns", [])
            fields = {col.get("name") for col in columns}
            widgets = [
                {"id": "record-count", "type": "metric", "title": f"{source.name} records", "source_id": str(source.id), "query": {"operation": "count"}, "value_field": "value"},
                {"id": "records", "type": "table", "title": f"Latest {source.name}", "source_id": str(source.id), "query": {"operation": "list", "limit": 100}},
            ]
            if "status" in fields:
                widgets.insert(1, {"id": "by-status", "type": "bar", "title": "Records by status", "source_id": str(source.id), "query": {"operation": "group_by", "group_by": "status"}, "category_field": "status", "value_field": "value"})
            return {"version": 1, "title": source.name, "description": f"A live workspace board for {source.name}.", "refresh_seconds": 15, "widgets": widgets}
        if source.kind == "rest":
            path = (source.config_json or {}).get("sample_path", "/")
            return {
                "version": 1,
                "title": "Live API dashboard",
                "description": "A live view of the connected REST API response.",
                "refresh_seconds": 15,
                "widgets": [{"id": "api-response", "type": "table", "title": "API response", "source_id": str(source.id),
                             "query": {"path": path, "params": {}}, "columns": [], "data_format": "rest"}],
            }
        if not tables:
            raise AppGenerationError("No database tables were discovered for this source.")
        table_name = tables[0]["name"]
        quote = "`" if source.kind == "mysql" else '"'
        safe_table = quote + str(table_name).replace(quote, quote + quote) + quote
        return {
            "version": 1,
            "title": "Data overview",
            "description": f"Generated from {source.name}.",
            "refresh_seconds": 15,
            "widgets": [
                {"id": "row-count", "type": "metric", "title": f"Rows in {table_name}", "source_id": str(source.id),
                 "sql": f"SELECT COUNT(*) AS value FROM {safe_table}", "value_field": "value"},
                {"id": "sample-rows", "type": "table", "title": f"Recent {table_name}", "source_id": str(source.id),
                 "sql": f"SELECT * FROM {safe_table} LIMIT 25", "columns": [col["name"] for col in tables[0].get("columns", [])[:10]]},
            ],
        }

    @staticmethod
    def _parse_json(content: str) -> dict[str, Any]:
        raw = content.strip()
        if raw.startswith("```"):
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE)
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise AppGenerationError(f"Ollama did not return a valid JSON AI Board specification: {exc}") from exc
        if not isinstance(value, dict):
            raise AppGenerationError("AI Board specification must be a JSON object.")
        return value

    def validate_spec(self, spec: dict[str, Any], sources: list[DataSource]) -> dict[str, Any]:
        source_by_id = {str(source.id): source for source in sources}
        title = str(spec.get("title") or "AI Board").strip()[:180]
        if not title:
            raise AppGenerationError("AI Board title cannot be blank.")
        widgets = spec.get("widgets")
        if not isinstance(widgets, list) or not widgets:
            raise AppGenerationError("Generated AI Board must contain at least one widget.")
        if len(widgets) > 12:
            raise AppGenerationError("AI Boards are limited to 12 widgets in the MVP.")
        cleaned_widgets: list[dict[str, Any]] = []
        allowed_types = {"metric", "bar", "line", "pie", "table", "text"}
        for index, item in enumerate(widgets):
            if not isinstance(item, dict):
                continue
            widget_type = str(item.get("type", "table")).lower()
            if widget_type not in allowed_types:
                raise AppGenerationError(f"Unsupported widget type: {widget_type}")
            widget = dict(item)
            widget["id"] = str(widget.get("id") or f"widget-{index + 1}")[:80]
            widget["type"] = widget_type
            widget["title"] = str(widget.get("title") or f"Widget {index + 1}")[:180]
            source_id = str(widget.get("source_id") or (str(sources[0].id) if sources else ""))
            if widget_type != "text":
                source = source_by_id.get(source_id)
                if not source:
                    raise AppGenerationError(f"Widget {widget['title']} references an unselected data source.")
                widget["source_id"] = source_id
                query = widget.get("query") or {}
                if source.kind in {"mysql", "postgresql", "sqlite_file"}:
                    sql = str(widget.get("sql") or query.get("sql") or "").strip()
                    if not sql:
                        raise AppGenerationError(f"Widget {widget['title']} is missing a SQL SELECT query.")
                    widget["sql"] = self.connectors.validate_select(source, sql)
                    widget.pop("query", None)
                elif source.kind == "rest":
                    if not query.get("path"):
                        query = {"path": (source.config_json or {}).get("sample_path", "/"), "params": {}}
                    widget["query"] = {"path": str(query["path"]), "params": query.get("params") or {}}
                    widget.pop("sql", None)
                elif source.kind == "json_file":
                    schema_fields = {col.get("name") for col in (source.config_json or {}).get("app_schema", [])}
                    operation = str(query.get("operation") or ("group_by" if widget_type in {"bar", "line", "pie"} else "count" if widget_type == "metric" else "list"))
                    if operation not in {"list", "count", "sum", "avg", "min", "max", "group_by"}:
                        raise AppGenerationError(f"Unsupported JSON application operation: {operation}")
                    field = str(query.get("field") or "")
                    group_by = str(query.get("group_by") or "")
                    if field and field not in schema_fields:
                        raise AppGenerationError(f"Unknown JSON application field: {field}")
                    if group_by and group_by not in schema_fields:
                        raise AppGenerationError(f"Unknown JSON application group_by field: {group_by}")
                    if operation in {"sum", "avg", "min", "max"} and not field:
                        raise AppGenerationError(f"JSON application {operation} widget requires a field.")
                    if operation == "group_by" and not group_by:
                        raise AppGenerationError("JSON application chart widgets require group_by.")
                    widget["query"] = {"operation": operation, "field": field, "group_by": group_by,
                                        "limit": min(max(int(query.get("limit") or 100), 1), 500),
                                        "filters": query.get("filters") if isinstance(query.get("filters"), dict) else {},
                                        "columns": [c for c in (query.get("columns") or []) if c in schema_fields]}
                    widget.pop("sql", None)
                elif source.kind == "workspace":
                    schema_fields = {col.get("name") for col in (source.schema_json or {}).get("columns", [])}
                    operation = str(query.get("operation") or ("group_by" if widget_type in {"bar", "line", "pie"} else "count" if widget_type == "metric" else "list"))
                    if operation not in {"list", "count", "sum", "avg", "min", "max", "group_by"}:
                        raise AppGenerationError(f"Unsupported workspace operation: {operation}")
                    field = str(query.get("field") or "")
                    group_by = str(query.get("group_by") or "")
                    if field and field not in schema_fields:
                        raise AppGenerationError(f"Unknown workspace field: {field}")
                    if group_by and group_by not in schema_fields:
                        raise AppGenerationError(f"Unknown workspace group_by field: {group_by}")
                    if operation in {"sum", "avg", "min", "max"} and not field:
                        raise AppGenerationError(f"Workspace {operation} widget requires a field.")
                    if operation == "group_by" and not group_by:
                        raise AppGenerationError("Workspace chart widgets require group_by.")
                    widget["query"] = {"operation": operation, "field": field, "group_by": group_by,
                                        "aggregate": str(query.get("aggregate") or "count"),
                                        "limit": min(max(int(query.get("limit") or 100), 1), 500),
                                        "filters": query.get("filters") if isinstance(query.get("filters"), dict) else {},
                                        "columns": [c for c in (query.get("columns") or []) if c in schema_fields]}
                    widget.pop("sql", None)
                elif source.kind == "filesystem":
                    operation = str(query.get("operation") or ("group_by" if widget_type in {"bar", "line", "pie"} else "count_files" if widget_type == "metric" else "list_files"))
                    if operation not in {"list", "list_files", "count_files", "group_by"}:
                        raise AppGenerationError(f"Unsupported filesystem operation: {operation}")
                    if operation == "group_by" and str(query.get("group_by") or "extension") != "extension":
                        raise AppGenerationError("Filesystem charts can currently group only by extension.")
                    widget["query"] = {"operation": operation, "group_by": "extension", "limit": min(max(int(query.get("limit") or 200), 1), 500)}
                    widget.pop("sql", None)
                else:
                    raise AppGenerationError(f"Unsupported data source kind: {source.kind}")
            if widget_type == "table":
                widget["columns"] = [str(col) for col in (widget.get("columns") or [])[:20]]
            cleaned_widgets.append(widget)
        if not cleaned_widgets:
            raise AppGenerationError("No valid widgets were generated.")
        refresh = int(spec.get("refresh_seconds") or 15)
        return {
            "version": 1,
            "title": title,
            "description": str(spec.get("description") or "Generated with Agentoodle AI Board.")[:2000],
            "refresh_seconds": min(30, max(5, refresh)),
            "widgets": cleaned_widgets,
        }

    async def generate(self, prompt: str, sources: list[DataSource]) -> dict[str, Any]:
        source_context = [
            {"id": str(source.id), "name": source.name, "kind": source.kind, "schema": source.schema_json or {}}
            for source in sources
        ]
        system = (
            "You are Agentoodle AppGenerator. Generate a JSON dashboard specification only. "
            "Use only the supplied source IDs and discovered tables/columns. Never invent tables or fields. "
            "For SQL sources use only read-only SELECT statements; never use INSERT, UPDATE, DELETE, DDL, procedures or multiple statements. "
            "Supported widget types: metric, bar, line, pie, table, text. "
            "For REST sources, use query.path and query.params instead of SQL. "
            "For workspace and json_file sources, use query operations list, count, sum, avg, min, max or group_by with only supplied schema fields. "
            "For filesystem sources, use list_files, count_files or group_by by extension. "
            "Return JSON with keys title, description, refresh_seconds, widgets. "
            "Each non-text widget must have source_id. SQL widgets need sql and metric widgets need value_field; "
            "bar/line/pie widgets need category_field and value_field; table widgets can have columns. "
            "Keep the dashboard compact and useful, with at most 8 widgets."
        )
        user = {"request": prompt, "available_sources": source_context,
                "example": {"title": "Sales overview", "description": "...", "refresh_seconds": 15,
                            "widgets": [{"id": "revenue", "type": "metric", "title": "Total revenue", "source_id": "SOURCE_ID",
                                         "sql": "SELECT SUM(amount) AS value FROM orders", "value_field": "value"}]}}
        try:
            response = await self.ollama.chat(
                model=role_model("coding"), messages=[{"role": "system", "content": system}, {"role": "user", "content": json.dumps(user, ensure_ascii=False)}],
                temperature=0.1, response_format="json",
            )
            spec = self._keep_valid_widgets(self._parse_json(response.get("content") or ""), sources)
            if spec["widgets"]:
                return self.validate_spec(spec, sources)
        except Exception:
            pass
        # A schema-aware fallback keeps boards usable when the model is offline or every
        # generated widget is invalid (common with small local models).
        return self.validate_spec(self._fallback(prompt, sources), sources)

    def _keep_valid_widgets(self, spec: dict[str, Any], sources: list[DataSource]) -> dict[str, Any]:
        """Drop individual invalid widgets instead of rejecting the whole board."""
        widgets = spec.get("widgets") if isinstance(spec.get("widgets"), list) else []
        valid = []
        for widget in widgets[:12]:
            try:
                self.validate_spec({**spec, "widgets": [widget]}, sources)
                valid.append(widget)
            except (AppGenerationError, DataSourceError, ValueError, TypeError):
                continue
        return {**spec, "widgets": valid}

    async def update(self, prompt: str, app: GeneratedApp, sources: list[DataSource]) -> dict[str, Any]:
        source_context = [{"id": str(source.id), "name": source.name, "kind": source.kind, "schema": source.schema_json or {}}
                         for source in sources]
        response = await self.ollama.chat(
            model=role_model("coding"), messages=[
                {"role": "system", "content": "Modify the supplied AI Board JSON specification based on the user's change request. Preserve valid existing widgets unless asked to change them. Use only supplied source IDs and schema fields. SQL must be one read-only SELECT. Workspace and json_file sources use query operations list/count/sum/avg/min/max/group_by; filesystem sources use list_files/count_files/group_by. Return JSON only with title, description, refresh_seconds, widgets."},
                {"role": "user", "content": json.dumps({"change_request": prompt, "current_spec": app.app_spec,
                                                            "available_sources": source_context}, ensure_ascii=False)},
            ], temperature=0.1, response_format="json",
        )
        spec = self._keep_valid_widgets(self._parse_json(response.get("content") or ""), sources)
        if not spec["widgets"]:
            raise AppGenerationError("The model's change produced no valid widgets; the board was left unchanged. Try rephrasing the request.")
        return self.validate_spec(spec, sources)


app_generator = AppGenerator()
