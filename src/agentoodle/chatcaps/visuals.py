"""Charts, networks, diagrams and counted answers in the chat: the data is read by SQL or from the message, drawn by the
interface (static/viz.js) as a real interactive graphic, and checked before it is shown."""
from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

from agentoodle.chatcaps.tables import Connected, Tables, load_platform, opened, today
from agentoodle.chatcaps.understand import Request
from agentoodle.llm.arithmetic import numbers
from agentoodle.llm.ollama import OllamaClient

MAX_NODES = 60
_SHAPE = {
    "network": "The result is drawn as a network. Return exactly these columns: source, target (the two connected things, as names) and weight "
               "(how many times or how much, COUNT(*) unless the question names a value). One row per pair, strongest first, LIMIT 150.",
    "scatter": "The result is drawn as a scatter plot. Return one row per item: first its name, then the two numbers to compare. LIMIT 300.",
    "pie": "The result is drawn as shares of a whole. Return the category first, then ONE number per category, largest first.",
    "line": "The result is drawn as a line over time. Return the time first (one row per period, in order), then the number(s).",
    "bar": "The result is drawn as bars. Return the category first, then the number(s).",
    "chart": "The result is drawn as a chart. Return the category or time first, then the number(s). One row per bar or point.",
}


def _numeric(result: dict[str, Any]) -> list[int]:
    rows = result.get("rows") or []
    return [i for i in range(len(result.get("columns") or []))
            if any(r[i] is not None for r in rows) and all(r[i] is None or isinstance(r[i], (int, float)) and not isinstance(r[i], bool) for r in rows)]


def chart_spec(result: dict[str, Any], form: str, title: str = "") -> tuple[dict[str, Any] | None, str]:
    """(chart, "") or (None, why this result cannot be drawn like that). The reason goes back to the model that wrote the query."""
    from agentoodle.knowledge.planner import QueryEngine

    cols, rows = result.get("columns") or [], result.get("rows") or []
    if not rows:
        return None, "the query returned no rows"
    nums = _numeric(result)
    names = [i for i in range(len(cols)) if i not in nums]
    if form == "network":
        if len(cols) < 2 or len(names) < 2:
            return None, "a network needs two text columns, source and target"
        weight = cols[nums[0]] if nums else ""
        return {"type": "network", "x": cols[names[0]], "to": cols[names[1]], "y": [weight] if weight else [], "title": title or f"{cols[names[0]]} to {cols[names[1]]}"}, ""
    if form == "scatter":
        if len(nums) < 2:
            return None, "a scatter plot needs two numeric columns"
        return {"type": "scatter", "x": cols[nums[0]], "y": [cols[nums[1]]], "label": cols[names[0]] if names else "",
                "title": title or f"{cols[nums[1]]} against {cols[nums[0]]}"}, ""
    if not nums:
        return None, "a chart needs a numeric column"
    if not names:                                             # years, ages...: the first number is the axis
        if len(nums) < 2:
            return (None, "a chart needs a category or time column besides the number") if len(rows) > 1 else (None, "")
        names, nums = [nums[0]], nums[1:]
    guess = QueryEngine.chart_for(result) or {}
    kind = form if form in {"bar", "line", "pie"} else guess.get("type") or "bar"
    y = [cols[i] for i in nums[:3]]
    if kind == "pie":
        values = [r[nums[0]] or 0 for r in rows]
        if len(rows) > 12 or min(values) < 0 or sum(values) <= 0:
            kind = "bar"                                      # not parts of one whole that a person could still tell apart
        y = y[:1]
    return {"type": kind, "x": cols[names[0]], "y": y, "title": title or f"{y[0]} by {cols[names[0]]}"}, ""


async def ask_tables(tables: Tables, question: str, form: str, history: list[dict[str, str]] | None = None) -> dict[str, Any]:
    """{sql, result, explanation} for a question about these tables; a query that fails or cannot be drawn is written again."""
    from agentoodle.knowledge.planner import engine

    schema = tables.schema() + ("\n\n" + _SHAPE[form] if form in _SHAPE else "")
    earlier = [str(h.get("content") or "")[:200] for h in (history or [])[-4:] if h.get("role") == "user"]
    asked = question + (f"\n(asked before in this conversation: {' | '.join(earlier)})" if earlier else "")
    sql, error, steps, last = None, None, [], None
    for attempt in range(3):
        got = await engine.generate_sql(asked, schema, sql, error, dialect=tables.dialect)
        sql = got["sql"]
        try:
            result = tables.query(sql)
            why = engine.alias_mismatch(sql) or ""
            if not why and form in _SHAPE:
                _, why = chart_spec(result, form)
            steps.append({"step": "query", "ok": not why, "rows": result["row_count"], **({"error": why} if why else {})})
            last = {"sql": sql, "result": result, "explanation": got["explanation"], "steps": steps}
            if not why:
                return last
            error = why
        except Exception as exc:  # noqa: BLE001 - the database's message is what repairs the query
            error = str(exc)[:400]
            steps.append({"step": "query", "ok": False, "error": error})
    if last:
        return last
    raise ValueError(f"no working query: {error}")


async def measures_what_was_asked(question: str, got: dict[str, Any], where: str, model: str | None = None) -> bool:
    """A query that runs can still answer another question (jobs counted where revenue was asked for). Checked before it is shown."""
    result = got["result"]
    head = json.dumps({"columns": result["columns"], "first_rows": result["rows"][:2]}, default=str)[:500]
    one = {"type": "string"}
    async def same() -> bool:
        reply = await asyncio.wait_for(OllamaClient().chat([
            {"role": "system", "content": "A question was turned into a query. Compare what is counted or listed. JSON: asked_about = the figure or things the QUESTION wants "
             "(a few words); shown = what the QUERY really adds up, counts or lists (a few words, read from the SQL and not from the column titles); same = true when "
             "that is the figure or things asked about, however it is grouped, named or totalled; false when the query counts other things than those asked about."},
            {"role": "user", "content": f"QUESTION: {question[:600]}\n{today()}\nDATA: {where}\nQUERY: {got['sql'][:900]}\nRESULT: {head}"}],
            model=model, temperature=0.0, max_tokens=120,
            response_format={"type": "object", "properties": {"asked_about": one, "shown": one, "same": {"type": "boolean"}},
                             "required": ["asked_about", "shown", "same"], "additionalProperties": False}), 9)
        return json.loads(reply.get("content") or "{}").get("same") is not False

    try:
        return await same() or await same()                   # refused only when two readings agree
    except Exception:  # noqa: BLE001 - no verdict is not a wrong result; the query and table are shown with the answer
        return True


def network_text(result: dict[str, Any], spec: dict[str, Any]) -> str:
    """What the drawing shows, counted from the rows."""
    a, b = result["columns"].index(spec["x"]), result["columns"].index(spec["to"])
    pairs = [(str(r[a]), str(r[b])) for r in result["rows"] if r[a] is not None and r[b] is not None and r[a] != r[b]]
    links = Counter(n for p in set(pairs) for n in p)
    if not links:
        return "No connections between different items in the data."
    top = links.most_common(1)[0][1]
    most = [n for n, k in links.items() if k == top]
    return (f"{len(links)} points and {len(set(pairs))} connections. " + (f"Most connected: {', '.join(most[:4])} ({top} each)." if len(most) < len(links) and len(most) > 1
            else f"Most connected: {most[0]} ({top})." if len(most) == 1 else f"Each has {top}."))


def scatter_text(result: dict[str, Any]) -> str:
    """What the points show, calculated from the rows."""
    from agentoodle.knowledge.planner import engine

    return f"{len(result['rows'])} points.\n" + engine.facts(result).replace("_", " ")


def card(question: str, answer: str, result: dict[str, Any], started: float, sql: str = "", explanation: str = "", steps: list | None = None,
         used: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """The analysis card the chat already knows (knowledge.planner.serialize), for data that is not in the knowledge base."""
    return {"id": str(uuid.uuid4()), "question": question, "status": "answered" if result.get("rows") else "empty", "answer": answer, "sql": sql,
            "result": result, "evidence": {"explanation": explanation, "tables": used or []}, "plan": {"steps": steps or []}, "asked_by": "chat",
            "latency_ms": round((time.perf_counter() - started) * 1000, 1)}


async def _text(value: str) -> str:
    return value


async def show(db, r: Request) -> dict[str, Any] | None:
    from agentoodle.llm import progress

    started = time.perf_counter()
    if r.show_as == "diagram":
        progress.phase("Drawing the diagram")
        return await _diagram(r, started)
    form = r.show_as if r.show_as != "chart" else (r.chart_kind if r.chart_kind != "unspecified" else "chart")
    if r.data_from == "the_message":
        progress.phase("Drawing it")
        return await _from_message(r, form, started)
    progress.phase("Reading the data")
    with opened() as tables:
        where = r.source.name if r.source is not None else _fill(tables, db, r)
        tables = Connected(r.source) if r.source is not None else tables
        if not tables.names:
            return None
        got = await ask_tables(tables, r.text, form, r.history)
        used = [{"table": t.name, "rows": t.row_count, "file": where} for t in tables.describe() if f'"{t.name}"' in got["sql"] or re.search(rf"\b{re.escape(t.name)}\b", got["sql"])]
    result = got["result"]
    why = ""
    if form != "words":
        spec, why = chart_spec(result, form)
        if spec:
            result["chart"] = {**spec, **({"title": r.text.strip().rstrip(".?!")[:90]} if spec["type"] == "network" else {})}
    from agentoodle.knowledge.planner import engine

    spec = result.get("chart") or {}
    counted = {"network": lambda: network_text(result, spec), "scatter": lambda: scatter_text(result)}.get(spec.get("type"))
    text = _text(counted()) if counted else engine.summarise(r.text, result, got["explanation"])
    answer, fits = await asyncio.gather(text, measures_what_was_asked(r.text, got, where, r.model))
    if not fits:
        return None                                           # the data at hand is not about this: the chat goes on as usual
    if why and result.get("rows"):
        answer += f"\n\nI could not draw it as asked ({why}), so here is the table."
    return {"kind": "analysis", "message": answer,
            "analysis": card(r.text, answer, result, started, got["sql"], got["explanation"], got["steps"], used)}


def _fill(tables: Tables, db, r: Request) -> str:
    if r.data_from == "this_platform":
        load_platform(tables, db)
        return "Agentoodle's own records"
    if r.data_from == "shown_earlier" and r.earlier:
        res = r.earlier["result"]
        rows = res.get("rows") or []
        kinds = {c: "DOUBLE" if i in _numeric(res) else "VARCHAR" for i, c in enumerate(res["columns"])}
        tables.add_rows("earlier_result", kinds, [tuple(x) for x in rows])
        return "shown earlier in this chat"
    from agentoodle.api.routes.chat import _workspace_root

    root = _workspace_root()
    for a in r.attachments:
        tables.add_file(Path(root) / a.rel_path, a.filename)
    return ", ".join(a.filename for a in r.attachments)


_TABLE_SCHEMA = {"type": "object", "properties": {
    "title": {"type": "string"}, "columns": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 6},
    "rows": {"type": "array", "maxItems": 200, "items": {"type": "array", "items": {"type": ["string", "number"]}}}},
    "required": ["title", "columns", "rows"]}


async def _from_message(r: Request, form: str, started: float) -> dict[str, Any] | None:
    system = ("Copy the data in MESSAGE into a table; add, estimate or round nothing. First column: the name, category or time of each item. Then its "
              "number(s), as plain numbers without unit or currency. " + ("For connections: columns source, target, weight; one row per connection, weight 1 "
              "when none is given. " if form == "network" else "") + '"title": a short name for the data, unit included. JSON only.')
    reply = await OllamaClient().chat([{"role": "system", "content": system}, *r.history[-2:], {"role": "user", "content": r.text}],
                                      model=r.model, temperature=0.0, response_format=_TABLE_SCHEMA, max_tokens=3000)
    got = json.loads(reply.get("content") or "{}")
    cols = [str(c) for c in got.get("columns") or []]
    rows = [[*x, *[None] * (len(cols) - len(x))][:len(cols)] for x in got.get("rows") or [] if x]
    said = " ".join([r.text, *[str(h.get("content") or "") for h in r.history[-2:]]])
    known = {float(n) for n in numbers(said)}
    invented = {v for x in rows for v in x[1:] if isinstance(v, (int, float)) and not any(abs(v - k) < 1e-9 for k in known)} - ({1} if form == "network" else set())
    if not rows or invented:
        return None
    result = {"columns": cols, "rows": rows, "row_count": len(rows), "truncated": False}
    spec, why = chart_spec(result, form, str(got.get("title") or "")[:120])
    if spec is None:
        return None
    result["chart"] = spec
    answer = f"Here is **{spec['title']}** as a {spec['type'] if spec['type'] == 'network' else spec['type'] + ' chart'}, with the {len(rows)} entries you gave."
    return {"kind": "analysis", "message": answer, "analysis": card(r.text, answer, result, started, explanation="The numbers are copied from your message.")}


_DIAGRAM_SCHEMA = {"type": "object", "properties": {
    "title": {"type": "string"},
    "nodes": {"type": "array", "minItems": 2, "maxItems": 30, "items": {"type": "object", "properties": {
        "id": {"type": "string"}, "label": {"type": "string"}, "group": {"type": "string"}}, "required": ["id", "label", "group"]}},
    "edges": {"type": "array", "maxItems": 60, "items": {"type": "object", "properties": {
        "from": {"type": "string"}, "to": {"type": "string"}, "label": {"type": "string"}}, "required": ["from", "to", "label"]}}},
    "required": ["title", "nodes", "edges"]}


async def _diagram(r: Request, started: float) -> dict[str, Any] | None:
    system = ("Describe the diagram the person asks for as boxes and arrows. nodes: every part exactly once (short id, label of at most 5 words, group = "
              "the kind of part in one word, such as client, service, database, step, decision). edges: from and to are node ids, in the direction things "
              "flow; label: at most 4 words, or \"\". What the person describes is complete: add no parts of your own to it. When they only name a "
              "subject, draw what is generally true of it. JSON only.")
    note = ""
    for _ in range(2):
        reply = await OllamaClient().chat([{"role": "system", "content": system + note}, *r.history[-4:], {"role": "user", "content": r.text}],
                                          model=r.model, temperature=0.1, response_format=_DIAGRAM_SCHEMA, max_tokens=2500)
        got = json.loads(reply.get("content") or "{}")
        nodes = {n["id"]: n for n in got.get("nodes") or [] if n.get("id") and n.get("label")}
        edges = [e for e in got.get("edges") or [] if e.get("from") in nodes and e.get("to") in nodes and e["from"] != e["to"]]
        joined = {x for e in edges for x in (e["from"], e["to"])}
        loose = [n["label"] for i, n in nodes.items() if i not in joined]
        if len(nodes) > 1 and edges and not loose:
            break
        note = "\nA first try was refused: " + (f"nothing leads to or from {', '.join(loose[:5])}." if loose else "edges must use the ids of nodes.")
    if len(nodes) < 2 or not edges:
        return None
    label = lambda i: nodes[i]["label"]  # noqa: E731
    result = {"columns": ["from", "to", "label"], "rows": [[label(e["from"]), label(e["to"]), e.get("label") or ""] for e in edges],
              "row_count": len(edges), "truncated": False,
              "chart": {"type": "diagram", "title": str(got.get("title") or "Diagram")[:120], "nodes": list(nodes.values())[:MAX_NODES], "edges": edges}}
    answer = f"Here is the diagram **{result['chart']['title']}**: {len(nodes)} parts and {len(edges)} connections. Drag a box to move it, hover to follow its connections."
    return {"kind": "analysis", "message": answer, "analysis": card(r.text, answer, result, started)}
