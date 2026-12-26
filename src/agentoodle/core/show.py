"""What an agent can put into the chat besides words: a chart, a network or a diagram the person can touch."""
from __future__ import annotations

import uuid
from typing import Any

CHARTS = ("bar", "line", "pie", "scatter", "network")
SPEC = {"type": "function", "function": {
    "name": "show",
    "description": ("Put a drawing into the chat, below your answer, that the person can point at and save as a picture or table. Take it when they want to see something in the chat; a drawing that "
                    "belongs into a file is made with code. `kind`:\n"
                    "- bar, line, pie: `columns` and `rows`, first the name or time, then the number or numbers. - scatter: the name, then the two numbers to compare. "
                    "- network: source, target, and how strong the connection is.\n- diagram: `nodes` and `edges`, the parts and what leads from one to another."),
    "parameters": {"type": "object", "properties": {
        "kind": {"type": "string", "enum": [*CHARTS, "diagram"]}, "title": {"type": "string", "description": "what it shows, with the unit"},
        "columns": {"type": "array", "items": {"type": "string"}}, "rows": {"type": "array", "items": {"type": "array", "items": {"type": ["string", "number", "null"]}}},
        "nodes": {"type": "array", "items": {"type": "object", "properties": {"id": {"type": "string"}, "label": {"type": "string"}, "group": {"type": "string", "description": "its kind, in a word"}},
                                             "required": ["id", "label"]}},
        "edges": {"type": "array", "items": {"type": "object", "properties": {"from": {"type": "string"}, "to": {"type": "string"}, "label": {"type": "string"}}, "required": ["from", "to"]}}},
        "required": ["kind", "title"]}}}


def _numeric(result: dict[str, Any]) -> list[int]:
    rows = result.get("rows") or []
    return [i for i in range(len(result.get("columns") or []))
            if any(r[i] is not None for r in rows) and all(r[i] is None or isinstance(r[i], (int, float)) and not isinstance(r[i], bool) for r in rows)]


def chart(result: dict[str, Any], kind: str, title: str) -> tuple[dict[str, Any] | None, str]:
    """(what the page draws, "") or (None, why these rows cannot be drawn like that)."""
    cols, nums = result["columns"], _numeric(result)
    names = [i for i in range(len(cols)) if i not in nums]
    if kind == "network":
        if len(names) < 2:
            return None, "a network needs two columns of names, source and target"
        weight = cols[nums[0]] if nums else ""
        return {"type": "network", "x": cols[names[0]], "to": cols[names[1]], "y": [weight] if weight else [], "title": title}, ""
    if kind == "scatter":
        if len(nums) < 2:
            return None, "a scatter plot needs two columns of numbers"
        return {"type": "scatter", "x": cols[nums[0]], "y": [cols[nums[1]]], "label": cols[names[0]] if names else "", "title": title}, ""
    if not names and len(nums) > 1:                           # years, ages...: the first number is the axis
        names, nums = nums[:1], nums[1:]
    if not nums or not names:
        return None, "a chart needs a column of names or times and at least one column of plain numbers, without unit or currency sign"
    if kind == "pie" and (min(r[nums[0]] or 0 for r in result["rows"]) < 0 or sum(r[nums[0]] or 0 for r in result["rows"]) <= 0):
        return None, "these numbers are not parts of one whole"
    return {"type": kind, "x": cols[names[0]], "y": [cols[i] for i in (nums[:1] if kind == "pie" else nums)], "title": title}, ""


def make(args: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """(the card for the chat, "") or (None, what is wrong)."""
    kind, title = str(args.get("kind") or ""), str(args.get("title") or "").strip()
    if kind == "diagram":
        nodes = {str(n.get("id")): {"group": "", **n, "id": str(n.get("id"))} for n in args.get("nodes") or [] if isinstance(n, dict) and n.get("id") and n.get("label")}
        edges = [{"label": "", **e, "from": str(e.get("from")), "to": str(e.get("to"))} for e in args.get("edges") or [] if isinstance(e, dict)]
        lost = sorted({x for e in edges for x in (e["from"], e["to"]) if x not in nodes})
        if len(nodes) < 2 or not edges or lost:
            return None, f"edges name parts that are not among the nodes: {', '.join(lost)}" if lost else "a diagram needs at least two nodes (id, label) and an edge (from, to)"
        rows = [[nodes[e["from"]]["label"], nodes[e["to"]]["label"], e["label"]] for e in edges]
        result: dict[str, Any] = {"columns": ["from", "to", "label"], "rows": rows, "chart": {"type": "diagram", "title": title, "nodes": list(nodes.values()), "edges": edges}}
    elif kind in CHARTS:
        cols, rows = [str(c) for c in args.get("columns") or []], [r for r in args.get("rows") or [] if isinstance(r, list) and r]
        if len(cols) < 2 or not rows or any(len(r) != len(cols) for r in rows):
            return None, "columns and rows are needed, and every row must have one value for each column"
        result = {"columns": cols, "rows": rows}
        spec, why = chart(result, kind, title)
        if spec is None:
            return None, why
        result["chart"] = spec
    else:
        return None, f"kind is one of: {', '.join([*CHARTS, 'diagram'])}"
    result.update(row_count=len(result["rows"]), truncated=False)
    return {"id": str(uuid.uuid4()), "question": title, "status": "answered", "answer": title, "sql": "", "result": result, "evidence": {"explanation": "", "tables": []},
            "plan": {"steps": []}, "asked_by": "chat"}, ""
