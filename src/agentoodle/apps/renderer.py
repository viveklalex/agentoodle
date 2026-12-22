from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

from agentoodle.apps.connectors import DataConnectorManager, DataSourceError
from agentoodle.models import DataSource, GeneratedApp
from agentoodle.apps.workspace import workspace_manager
from agentoodle.apps.storage import app_storage_manager
from sqlalchemy.orm import Session


class AppRenderer:
    def __init__(self) -> None:
        self.connectors = DataConnectorManager()

    @staticmethod
    def _json_value(value: Any) -> Any:
        if isinstance(value, Decimal):
            return float(value)
        if hasattr(value, "isoformat"):
            return value.isoformat()
        if isinstance(value, bytes):
            return value.decode("utf-8", errors="replace")
        return value

    async def render(self, app: GeneratedApp, sources_by_id: dict[str, DataSource], db: Session | None = None) -> dict[str, Any]:
        if app.status != "active":
            raise DataSourceError("This AI Board is stopped. Resume it to refresh the live dashboard.")
        rendered: list[dict[str, Any]] = []
        for widget in (app.app_spec or {}).get("widgets", []):
            result: dict[str, Any] = {"id": widget["id"], "title": widget["title"], "type": widget["type"], "status": "ok"}
            try:
                if widget["type"] == "text":
                    result["text"] = widget.get("text", widget.get("content", ""))
                else:
                    source_id = str(widget.get("source_id", ""))
                    source = sources_by_id.get(source_id)
                    if not source:
                        raise DataSourceError("Widget data source is no longer connected.")
                    if source.status != "active":
                        raise DataSourceError(f"Data source '{source.name}' is stopped.")
                    if source.kind == "rest":
                        payload = await self.connectors.query_rest(source, widget["query"]["path"], widget["query"].get("params", {}))
                        rows = payload if isinstance(payload, list) else payload.get("data", payload.get("results", [payload])) if isinstance(payload, dict) else []
                    elif source.kind == "filesystem":
                        rows = self.connectors.query_filesystem(source, widget.get("query") or {})
                    elif source.kind == "json_file":
                        rows = app_storage_manager.query_json_source(source, widget.get("query") or {})
                    elif source.kind == "workspace":
                        if db is None:
                            raise DataSourceError("Workspace renderer requires a database session.")
                        rows = workspace_manager.query(db, source, widget.get("query") or {})
                    elif source.kind == "platform":
                        from agentoodle.chatcaps.tables import platform_live

                        got = platform_live(db).query(widget["sql"])
                        rows = [dict(zip(got["columns"], row)) for row in got["rows"]]
                    else:
                        rows = self.connectors.query_sql(source, widget["sql"])
                    rows = [{key: self._json_value(value) for key, value in row.items()} for row in rows]
                    result["rows"] = rows[:500]
                    if widget["type"] == "metric":
                        field = widget.get("value_field", "value")
                        value = rows[0].get(field) if rows else None
                        result["value"] = self._json_value(value)
                        result["value_label"] = widget.get("value_label", field)
                    result["category_field"] = widget.get("category_field")
                    result["value_field"] = widget.get("value_field")
                    result["columns"] = widget.get("columns") or (list(rows[0].keys()) if rows else [])
                    result["source"] = {"id": str(source.id), "name": source.name, "kind": source.kind}
            except Exception as exc:
                result["status"] = "error"
                result["error"] = str(exc)[:500]
                result["rows"] = []
            rendered.append(result)
        app.last_refreshed_at = datetime.now(timezone.utc)
        return {"app_id": str(app.id), "title": app.name, "status": app.status,
                "refresh_seconds": app.refresh_seconds, "updated_at": app.last_refreshed_at.isoformat(), "widgets": rendered}


app_renderer = AppRenderer()
