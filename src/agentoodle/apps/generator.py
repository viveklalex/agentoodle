from __future__ import annotations

import json
import logging
import re
from decimal import Decimal
from typing import Any

from agentoodle.apps.connectors import DataConnectorManager, DataSourceError
from agentoodle.llm.roles import role_model
from agentoodle.llm.ollama import OllamaClient
from agentoodle.models import DataSource, GeneratedApp


logger = logging.getLogger(__name__)


class AppGenerationError(ValueError):
    pass


_UNITS = {"hour", "day", "week", "month", "quarter", "year"}
_CUT = re.compile(r"""date_trunc\s*\(\s*'(\w+)'(?:[^()]|\([^()]*\))*\)(?:::\w+)?\s+as\s+["`]?(\w+)""", re.I)


def own_ids(widgets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The widgets, each with an id of its own. A model gave eight widgets the same one ("widget-1"), and changing or removing one then hit them all."""
    out: list[dict[str, Any]] = []
    taken = {str(w.get("id")) for w in widgets if w.get("id")}
    used: set[str] = set()
    for w in widgets:
        base = name = str(w.get("id") or "widget")[:80]
        n = 2
        while name in used or (name != base and name in taken):
            name, n = f"{base[:74]}-{n}", n + 1
        used.add(name)
        out.append(w if w.get("id") == name else {**w, "id": name})
    return out


def _same_figure(w: dict[str, Any]) -> str:
    return json.dumps([w.get("type"), w.get("title"), w.get("source_id"), w.get("sql"), w.get("query")], sort_keys=True, default=str)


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
            raise AppGenerationError(f"The model did not return a valid JSON AI Board specification: {exc}") from exc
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
        cleaned_widgets: list[dict[str, Any]] = []
        allowed_types = {"metric", "bar", "line", "pie", "scatter", "network", "table", "text"}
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
                if source.kind == "platform":
                    from agentoodle.knowledge.connectors import validate_sql

                    sql = str(widget.get("sql") or query.get("sql") or "").strip()
                    if not sql:
                        raise AppGenerationError(f"Widget {widget['title']} is missing a SQL SELECT query.")
                    try:
                        widget["sql"] = validate_sql(sql, {t["name"] for t in (source.schema_json or {}).get("tables", [])})
                    except ValueError as exc:
                        raise AppGenerationError(f"Widget {widget['title']}: {exc}") from exc
                    widget.pop("query", None)
                elif source.kind in {"mysql", "postgresql", "sqlite_file"}:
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
            "widgets": own_ids(cleaned_widgets),
        }

    _RULES = (
        "Use only the supplied source IDs and discovered tables/columns. Never invent tables, fields or numbers. "
        "For SQL sources use only read-only SELECT statements; never use INSERT, UPDATE, DELETE, DDL, procedures or multiple statements. "
        "Write SQL in the dialect of the source: kind platform is DuckDB (date_trunc(unit, col) with the unit the request names: 'month' per month, 'week' per week, 'day' per day; now() - INTERVAL 7 DAY, COUNT(*) FILTER (WHERE ...)). "
        "Supported widget types: metric (one number), bar, line (over time), pie (up to 8 shares), scatter (columns: a name, then two numbers under their own names such as total_tokens, latency_ms), network (columns: source, target, weight), table, text. "
        "For REST sources, use query.path and query.params instead of SQL. "
        "For workspace and json_file sources, use query operations list, count, sum, avg, min, max or group_by with only supplied schema fields. "
        "For filesystem sources, use list_files, count_files or group_by by extension. "
        "Each non-text widget must have source_id. SQL widgets need sql; metric widgets need value_field; "
        "bar/line/pie widgets need category_field and value_field, named exactly like the columns the query returns; table widgets can have columns. "
        "A title says what is counted, with its unit, and names what the column really holds: a column of cities is titled city, never country. "
    )

    async def _ask(self, system: str, user: dict[str, Any]) -> dict[str, Any]:
        response = await self.ollama.chat(
            model=role_model("coding"), messages=[{"role": "system", "content": system}, {"role": "user", "content": json.dumps(user, ensure_ascii=False)}],
            temperature=0.1, response_format="json")
        return self._parse_json(response.get("content") or "")

    @staticmethod
    def _sources(sources: list[DataSource]) -> list[dict[str, Any]]:
        return [{"id": str(source.id), "name": source.name, "kind": source.kind, "schema": source.schema_json or {}} for source in sources]

    def _rows(self, widget: dict[str, Any], source: DataSource, db) -> list[dict[str, Any]]:
        if source.kind == "platform":
            from agentoodle.chatcaps.tables import platform_live

            got = platform_live(db).query(widget["sql"], limit=50)
            return [dict(zip(got["columns"], row)) for row in got["rows"]]
        return self.connectors.query_sql(source, widget["sql"])[:50]

    def _seen(self, widget: dict[str, Any], sources: list[DataSource], db) -> dict[str, Any]:
        """The widget as it looks, for whoever looks it over. Texts out of the person's own databases stay there: of them only is told that a text stands there."""
        source = next((x for x in sources if str(x.id) == widget.get("source_id")), None)
        seen = {k: widget[k] for k in ("id", "type", "title", "sql", "query", "value", "category_field", "value_field", "columns") if widget.get(k)}
        if db is not None and source is not None and widget.get("sql"):
            own = source.kind == "platform"
            seen |= {"rows_come_from": "what this platform itself did" if own else source.name,
                     "first_rows": [{k: v if own or v is None or isinstance(v, (int, float, Decimal)) else "(a text)" if isinstance(v, str) else str(v) for k, v in row.items()} for row in self._rows(widget, source, db)[:5]]}
        return seen

    async def _look_over(self, prompt: str, new: list[dict[str, Any]], board: list[dict[str, Any]], sources: list[DataSource], db) -> tuple[list[dict[str, Any]], str]:
        """The new widgets once more, by somebody who sees what came out. A board of job offers had shown the platform's own jobs three times under three titles, and one of
        the busiest agents how many agents a job had: every query had worked, and nobody had looked at the result (2026-12-26). (What stays, what the data does not have)."""
        try:
            said = await self._ask(
                "Look over the widgets of an AI Board before the person sees them. Each comes with the first rows its query really returns. Go through them one by one and ask what a row stands for: is it what the title says and what "
                "REQUEST asks for? The same word can name two things: a table of job offers is not made from the jobs this platform ran. Is every figure there once? " + self._RULES +
                'Return JSON {"look": [{"id": "...", "a_row_is": "...", "fits": true/false}], "change": [{"id": "...", "widget": the complete widget after the change}], "remove": [ids of widgets whose data none of the sources has, or that '
                'show again what another one shows], "not_there": "what REQUEST asks for and no source holds, in one sentence for the person; empty when everything is there"}. What is right stays as it is and is named only in look. Of widgets_that_were_there change or remove only what REQUEST is about: is all of it done for them too?',
                {"REQUEST": prompt, "new_widgets": [self._seen(w, sources, db) for w in new], "widgets_that_were_there": [self._seen(w, sources, db) for w in board], "available_sources": self._sources(sources)})
        except Exception:  # noqa: BLE001 - nobody could look: the widgets work, and stay
            return [*board, *new], ""
        kept, changed, _, _ = await self._applied({**said, "add": []}, [*board, *new], prompt, sources, db)
        return kept, str(said.get("not_there") or "").strip()

    def _try_out(self, widget: dict[str, Any], sources: list[DataSource], db) -> dict[str, Any]:
        """The checked widget, run once: a query that fails or a field that is not in its result is an error now, not on the board."""
        widget = self.validate_spec({"title": "check", "widgets": [widget]}, sources)["widgets"][0]
        source = next((x for x in sources if str(x.id) == widget.get("source_id")), None)
        if db is None or source is None or not widget.get("sql"):
            return widget
        for unit, name in _CUT.findall(widget["sql"]):          # one row per day under the name "month" is another figure
            if name.lower().rstrip("s") in _UNITS and name.lower().rstrip("s") != unit.lower():
                raise AppGenerationError(f"Widget {widget['title']}: the query cuts time by {unit} but calls it {name}. Cut by the unit the request names.")
        rows = self._rows(widget, source, db)
        if rows:
            columns = list(rows[0])
            numbers = [c for c in columns if any(isinstance(r[c], (int, float, Decimal)) and not isinstance(r[c], bool) for r in rows)]
            if widget["type"] not in {"table", "text"} and not numbers and widget["type"] != "network":
                raise AppGenerationError(f"Widget {widget['title']}: the query returns no number to show (columns: {', '.join(columns)}).")
            if widget["type"] != "table" and widget.get("value_field") not in columns and numbers:
                widget["value_field"] = numbers[-1]
            if widget["type"] in {"bar", "line", "pie"} and widget.get("category_field") not in columns:
                widget["category_field"] = next((c for c in columns if c != widget["value_field"]), columns[0])
            if widget["type"] == "table":
                widget["columns"] = [c for c in widget.get("columns") or [] if c in columns] or columns
        return widget

    def _sort_out(self, widgets: Any, sources: list[DataSource], db) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        """(widgets that work, what is wrong with the others)"""
        good, bad = [], []
        for widget in (widgets if isinstance(widgets, list) else []):
            try:
                good.append(self._try_out(widget, sources, db))
            except (AppGenerationError, DataSourceError, ValueError, TypeError, KeyError) as exc:
                bad.append({"widget": widget, "error": str(exc)[:300]})
            except Exception as exc:  # noqa: BLE001 - the database refused the query
                bad.append({"widget": widget, "error": str(exc)[:300]})
        return good, bad

    async def _repair(self, bad: list[dict[str, Any]], prompt: str, sources: list[DataSource], db, have: list[dict[str, Any]] = ()) -> list[dict[str, Any]]:
        if not bad:
            return []
        try:
            fixed = await self._ask("These AI Board widgets do not work. Correct each one. " + self._RULES + 'Return JSON {"widgets": [...]}.',
                                    {"request": prompt, "broken": bad, "available_sources": self._sources(sources)})
        except Exception:  # noqa: BLE001
            return []
        titles = {w["title"] for w in have}
        return [w for w in self._sort_out(fixed.get("widgets"), sources, db)[0] if w["title"] not in titles][:len(bad)]

    async def generate(self, prompt: str, sources: list[DataSource], db=None) -> dict[str, Any]:
        system = ("You are Agentoodle AppGenerator. Generate a JSON dashboard specification only. " + self._RULES +
                  "Return JSON with keys title, description, refresh_seconds, widgets. Keep the dashboard compact and useful.")
        user = {"request": prompt, "available_sources": self._sources(sources),
                "example": {"title": "Sales overview", "description": "...", "refresh_seconds": 15,
                            "widgets": [{"id": "revenue", "type": "metric", "title": "Total revenue", "source_id": "SOURCE_ID",
                                         "sql": "SELECT SUM(amount) AS value FROM orders", "value_field": "value"}]}}
        try:
            spec = await self._ask(system, user)
            good, bad = self._sort_out(spec.get("widgets"), sources, db)
            good += await self._repair(bad, prompt, sources, db, good)
            good, missing = await self._look_over(prompt, own_ids(good), [], sources, db) if good else ([], "")
        except Exception:  # noqa: BLE001
            logger.exception("a board could not be written")
            good, missing = [], ""
        if good:
            return {**self.validate_spec({**spec, "widgets": good}, sources), **({"not_there": missing} if missing else {})}
        if missing:
            raise AppGenerationError(f"The connected data does not have what this board is to show: {missing} Bring the data together first (a table of its own that an agent fills, or a file), then make the board on it.")
        # A schema-aware fallback keeps boards usable when the model is offline or every
        # generated widget is invalid (common with small local models).
        return self.validate_spec(self._fallback(prompt, sources), sources)

    async def update(self, prompt: str, app: GeneratedApp, sources: list[DataSource], db=None) -> dict[str, Any]:
        """The board with the change applied. The model only says what to add, change and remove; everything it does not name stays
        exactly as it is (asked for the whole board, a small model quietly dropped or rewrote other widgets)."""
        current = app.app_spec or {}
        widgets = own_ids([dict(w) for w in current.get("widgets") or []])
        system = ("Change an AI Board as the person asks. " + self._RULES +
                  'Return JSON {"add": [complete new widgets], "change": [{"id": id of a widget that is there, "widget": the complete widget after the change}], '
                  '"remove": [ids], "title": new board title or "", "description": new description or ""}. Name only what the request is about. '
                  "remove only what the person wants gone.")
        plan = await self._ask(system, {"change_request": prompt, "board": {"title": current.get("title"), "description": current.get("description"), "widgets": widgets},
                                        "available_sources": self._sources(sources)})
        result, changed, more, errors = await self._applied(plan, widgets, prompt, sources, db)
        before = {w["id"]: w for w in widgets}
        new = [w for w in result if before.get(w["id"]) != w]
        missing = ""
        if new:
            looked, missing = await self._look_over(prompt, new, [w for w in result if w not in new], sources, db)
            now = {w["id"]: w for w in looked}
            result = [now[w["id"]] for w in result if w["id"] in now]              # in the order they had
        gone = [i for i in before if i not in {w["id"] for w in result}]
        title = str(plan.get("title") or "").strip() or current.get("title") or app.name
        description = str(plan.get("description") or "").strip() or current.get("description")
        if not (gone or changed or more or title != (current.get("title") or app.name) or description != current.get("description")):
            raise AppGenerationError("nothing on the board could be changed as asked" + (f" ({'; '.join(errors)[:300]})" if errors else "") + ".")
        if not result:
            raise AppGenerationError(missing or "that would leave the board empty; ask to delete the board instead.")
        return {**self.validate_spec({**current, "title": title, "description": description, "widgets": result}, sources), **({"not_there": missing} if missing else {})}

    async def _applied(self, plan: dict[str, Any], widgets: list[dict[str, Any]], prompt: str, sources: list[DataSource], db) -> tuple[list[dict[str, Any]], dict[str, Any], bool, list[str]]:
        """(the widgets after "add", "change" and "remove", the changed ones, whether some came in, what did not work)"""
        there = {w["id"] for w in widgets}
        gone = {str(i) for i in plan.get("remove") or []} & there
        changed: dict[str, dict[str, Any]] = {}
        errors: list[str] = []
        for item in plan.get("change") or []:
            if isinstance(item, dict) and item.get("id") in there and isinstance(item.get("widget"), dict):
                old = next(w for w in widgets if w["id"] == item["id"])
                candidate = {**old, **item["widget"], "id": item["id"]}
                good, bad = self._sort_out([candidate], sources, db)
                good = good or await self._repair(bad, prompt, sources, db)
                if good:
                    changed[item["id"]] = {**good[0], "id": item["id"]}
                else:
                    errors.append(bad[0]["error"])
        good, bad = self._sort_out(plan.get("add"), sources, db)
        fixed = await self._repair(bad, prompt, sources, db, [*good, *[w for w in widgets if w["id"] not in gone]])
        errors += [b["error"] for b in bad][len(fixed):]
        kept = [changed.get(w["id"], w) for w in widgets if w["id"] not in gone]
        shown = {_same_figure(w) for w in kept}                  # a figure that is on the board already is not added a second time
        more = [w for w in [*good, *fixed] if _same_figure(w) not in shown]
        return own_ids(kept + more), changed, bool(more), errors


app_generator = AppGenerator()
