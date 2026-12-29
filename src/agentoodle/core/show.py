"""What an agent can put into the chat besides words: a chart, a network or a diagram the person can touch."""
from __future__ import annotations

import json
import re
import uuid
from typing import Any

_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((?:https?://[^)\s]+)\)")
_XYCHART_BLOCK_RE = re.compile(r"```(?:mermaid|xychart-beta)?\s*\n\s*xychart-beta\b(.*?)```", re.S | re.I)
_XY_TITLE_RE = re.compile(r'^\s*title\s+"([^"]+)"', re.M | re.I)
_XY_XAXIS_RE = re.compile(r"^\s*x-axis\s+(\[[^\]]+\])", re.M | re.I)
_XY_YAXIS_RE = re.compile(r'^\s*y-axis\s+"([^"]+)"', re.M | re.I)
_XY_SERIES_RE = re.compile(r'^\s*(line|bar)(?:\s+"([^"]+)")?\s+(\[[^\]]+\])', re.M | re.I)


def _clean_title(title: str) -> str:
    cleaned = _MD_LINK_RE.sub(r"\1", str(title or "")).strip()
    return re.sub(r"\s+", " ", cleaned)


def rescue_xychart(text: str) -> tuple[str, list[dict[str, Any]]]:
    """Convert raw `xychart-beta` code blocks into real interactive `show` chart cards."""
    if not text or "xychart-beta" not in text.lower():
        return text, []
    cards: list[dict[str, Any]] = []

    def _repl(match: re.Match[str]) -> str:
        body = match.group(1) or ""
        xm = _XY_XAXIS_RE.search(body)
        series_matches = list(_XY_SERIES_RE.finditer(body))
        if not xm or not series_matches:
            return match.group(0)
        try:
            x_vals = json.loads(xm.group(1))
        except Exception:
            return match.group(0)
        if not isinstance(x_vals, list) or not x_vals:
            return match.group(0)
        parsed_series: list[tuple[str, str, list[Any]]] = []
        for idx, sm in enumerate(series_matches, start=1):
            kind = sm.group(1).lower()
            label = (sm.group(2) or f"Series {idx}").strip()
            try:
                y_vals = json.loads(sm.group(3))
            except Exception:
                continue
            if isinstance(y_vals, list) and len(y_vals) == len(x_vals):
                parsed_series.append((kind, label, y_vals))
        if not parsed_series:
            return match.group(0)
        tm = _XY_TITLE_RE.search(body)
        ym = _XY_YAXIS_RE.search(body)
        title = _clean_title(tm.group(1) if tm else (ym.group(1) if ym else "Chart"))
        x_col = "Label"
        cols = [x_col, *[s[1] for s in parsed_series]]
        rows = [[str(x_vals[i]), *[s[2][i] for s in parsed_series]] for i in range(len(x_vals))]
        chart_kind = "bar" if all(s[0] == "bar" for s in parsed_series) else "line"
        card, err = make({"kind": chart_kind, "title": title, "columns": cols, "rows": rows})
        if card is None or err:
            return match.group(0)
        cards.append(card)
        return ""

    cleaned = _XYCHART_BLOCK_RE.sub(_repl, text)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, cards


_CHART_INTENT_RE = re.compile(r"(?i)\b(line\s+(?:graph|chart)|bar\s+(?:graph|chart)|pie\s+chart|scatter\s+(?:plot|chart)|interactive\s+chart|line\s+plot|chart|graph|plot)\b")
_SEP_ROW_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$")


def _parse_num(cell: str) -> int | float | str | None:
    s = cell.strip()
    if s in ("", "-", "—", "N/A", "n/a", "null"):
        return None
    cleaned = re.sub(r"[,°%$€£\s]+$", "", s).lstrip("$€£").replace(",", "").strip()
    try:
        v = float(cleaned)
        return int(v) if v.is_integer() and "." not in cleaned else v
    except ValueError:
        return s


def rescue_table_chart(goal: str, answer: str) -> dict[str, Any] | None:
    """When the user explicitly asked for a chart/graph and the answer has a numeric GFM table, build a real `show` card."""
    m = _CHART_INTENT_RE.search(goal or "")
    if not m or not answer or "|" not in answer:
        return None
    intent = m.group(1).lower()
    kind = "bar" if "bar" in intent else "pie" if "pie" in intent else "scatter" if "scatter" in intent else "line"
    lines = answer.splitlines()
    for i in range(len(lines) - 2):
        if "|" not in lines[i] or not _SEP_ROW_RE.match(lines[i + 1]):
            continue
        def _split(line: str) -> list[str]:
            t = line.strip()
            if t.startswith("|"):
                t = t[1:]
            if t.endswith("|"):
                t = t[:-1]
            return [c.strip() for c in t.split("|")]
        cols = _split(lines[i])
        if len(cols) < 2:
            continue
        rows: list[list[Any]] = []
        j = i + 2
        while j < len(lines) and "|" in lines[j] and lines[j].strip():
            vals = _split(lines[j])
            if len(vals) != len(cols):
                break
            rows.append([vals[0], *[_parse_num(v) for v in vals[1:]]])
            j += 1
        if len(rows) >= 2:
            title = _clean_title(goal)[:90]
            card, err = make({"kind": kind, "title": title, "columns": cols, "rows": rows})
            if card is not None and not err:
                return card
    return None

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
    kind, title = str(args.get("kind") or ""), _clean_title(str(args.get("title") or ""))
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
