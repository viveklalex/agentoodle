"""Output Evaluation Engine: deterministic checks on an agent's output.

One shared engine, configured per agent (agent_output_config + agent_evaluation_rules):

* schema      — JSON Schema validation of the structured output (jsonschema)
* business    — field rules such as ``country != India -> require approval`` or ``match_score < 70 -> fail``
* quality     — completeness, length, required/forbidden terms, sources, confidence, relevance to the task

No LLM is involved: every check is reproducible and explains itself. The result says what to do next:
``pass`` | ``flag`` (record only) | ``require_approval`` (ask a human) | ``retry`` | ``fail``.
"""
from __future__ import annotations

import json
import re
from typing import Any

ACTIONS = ("pass", "flag", "require_approval", "retry", "fail")
_RANK = {a: i for i, a in enumerate(ACTIONS)}
OPS = ("eq", "ne", "lt", "lte", "gt", "gte", "contains", "not_contains", "in", "not_in", "exists", "missing", "matches")
_STOP = {"the", "and", "for", "with", "that", "this", "from", "into", "each", "have", "agents", "agent", "show",
         "shows", "every", "about", "their", "them", "then", "will", "your", "make", "create", "please", "using"}


# ----------------------------------------------------------------------------- parsing
def extract_json(text: str) -> Any:
    """The structured part of an answer: a ```json fence, the whole text, or the first {...} / [...] block."""
    if not text:
        return None
    fence = re.search(r"```(?:json)?\s*(.+?)```", text, flags=re.S | re.I)
    candidates = [fence.group(1)] if fence else []
    candidates.append(text)
    for opener, closer in (("{", "}"), ("[", "]")):
        start, end = text.find(opener), text.rfind(closer)
        if 0 <= start < end:
            candidates.append(text[start:end + 1])
    for raw in candidates:
        try:
            return json.loads(raw.strip())
        except (json.JSONDecodeError, ValueError):
            continue
    return None


def _values(data: Any, path: str) -> list[Any]:
    """Resolve a dotted path; ``items[*].salary`` or a top-level list fan out to every element."""
    if not path:
        return [data]
    current = [data]
    for part in path.replace("[*]", ".*").split("."):
        if not part:
            continue
        nxt: list[Any] = []
        for value in current:
            if part == "*":
                nxt.extend(value if isinstance(value, list) else [])
            elif isinstance(value, list):  # implicit fan-out over lists
                nxt.extend(v.get(part) for v in value if isinstance(v, dict) and part in v)
            elif isinstance(value, dict) and part in value:
                nxt.append(value[part])
        current = nxt
    return current


def _num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        cleaned = re.sub(r"[^\d.\-]", "", value.replace(",", ""))
        try:
            return float(cleaned) if cleaned not in {"", "-", "."} else None
        except ValueError:
            return None
    return None


def compare(value: Any, op: str, expected: Any) -> bool:
    """True when the condition holds."""
    if op == "exists":
        return value not in (None, "", [], {})
    if op == "missing":
        return value in (None, "", [], {})
    if op in {"lt", "lte", "gt", "gte"}:
        a, b = _num(value), _num(expected)
        if a is None or b is None:
            return False
        return {"lt": a < b, "lte": a <= b, "gt": a > b, "gte": a >= b}[op]
    text, exp = str(value if value is not None else "").strip(), expected
    if op == "eq":
        return text.casefold() == str(exp).strip().casefold() if _num(value) is None or _num(exp) is None else _num(value) == _num(exp)
    if op == "ne":
        return not compare(value, "eq", expected)
    if op == "contains":
        return str(exp).casefold() in text.casefold()
    if op == "not_contains":
        return str(exp).casefold() not in text.casefold()
    if op in {"in", "not_in"}:
        options = exp if isinstance(exp, list) else [x.strip() for x in str(exp).split(",")]
        hit = text.casefold() in {str(o).casefold() for o in options}
        return hit if op == "in" else not hit
    if op == "matches":
        try:
            return re.search(str(exp), text, flags=re.I) is not None
        except re.error:
            return False
    raise ValueError(f"Unknown operator {op!r}; use one of {', '.join(OPS)}")


# ----------------------------------------------------------------------------- checks
def check_schema(data: Any, schema: dict[str, Any]) -> dict[str, Any]:
    import jsonschema

    if data is None:
        return {"name": "schema", "kind": "schema", "ok": False, "detail": "output contains no parseable JSON"}
    validator = jsonschema.Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(data), key=lambda e: list(e.path))
    if not errors:
        return {"name": "schema", "kind": "schema", "ok": True, "detail": "matches the output schema"}
    shown = "; ".join(f"{'/'.join(str(p) for p in e.path) or '(root)'}: {e.message[:140]}" for e in errors[:4])
    return {"name": "schema", "kind": "schema", "ok": False, "detail": f"{len(errors)} schema error(s): {shown}"}


def check_rule(data: Any, text: str, rule: dict[str, Any]) -> dict[str, Any]:
    """A business rule *triggers* when its condition holds (e.g. salary < 50000) — then its action applies."""
    field, op = str(rule.get("field") or ""), str(rule.get("op") or "eq")
    name = rule.get("name") or f"{field or 'output'} {op} {rule.get('value', '')}".strip()
    action = rule.get("action") or "require_approval"
    if action not in ACTIONS:
        action = "require_approval"
    values = [text] if field in {"", "$output", "output"} else (_values(data, field) if data is not None else [])
    if not values and op not in {"missing"}:
        return {"name": name, "kind": "business_rule", "ok": True, "detail": f"field {field!r} not present — rule not applicable",
                "action": action}
    hits = [v for v in (values or [None]) if compare(v, op, rule.get("value"))]
    if not hits:
        return {"name": name, "kind": "business_rule", "ok": True, "detail": "condition not met", "action": action}
    sample = ", ".join(str(v)[:60] for v in hits[:3])
    message = rule.get("message") or f"{field} {op} {rule.get('value')}"
    return {"name": name, "kind": "business_rule", "ok": False, "action": action,
            "detail": f"{message} — matched {len(hits)} value(s): {sample}"}


def check_quality(text: str, data: Any, quality: dict[str, Any], objective: str = "") -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    q = quality or {}
    length = len(text.strip())
    if q.get("min_length"):
        checks.append({"name": "completeness: length", "kind": "quality", "ok": length >= int(q["min_length"]),
                       "detail": f"{length} characters (minimum {q['min_length']})"})
    if q.get("max_length"):
        checks.append({"name": "length limit", "kind": "quality", "ok": length <= int(q["max_length"]),
                       "detail": f"{length} characters (maximum {q['max_length']})"})
    fields = [f for f in (q.get("required_fields") or []) if f]
    if fields:
        missing = [f for f in fields if not any(v not in (None, "", [], {}) for v in _values(data, f))] if data is not None else fields
        ratio = 1 - len(missing) / len(fields)
        checks.append({"name": "completeness: fields", "kind": "quality", "ok": not missing, "score": ratio,
                       "detail": "all required fields present" if not missing else f"missing: {', '.join(missing)}"})
    lower = text.casefold()
    terms = [t for t in (q.get("required_terms") or []) if t]
    if terms:
        absent = [t for t in terms if t.casefold() not in lower]
        checks.append({"name": "required terms", "kind": "quality", "ok": not absent,
                       "detail": "all present" if not absent else f"missing: {', '.join(absent)}"})
    banned = [t for t in (q.get("forbidden_terms") or []) if t and t.casefold() in lower]
    if q.get("forbidden_terms"):
        checks.append({"name": "forbidden terms", "kind": "quality", "ok": not banned,
                       "detail": "none found" if not banned else f"found: {', '.join(banned)}"})
    if q.get("min_sources"):
        urls = set(re.findall(r"https?://[^\s)\]\"'<>]+", text))
        checks.append({"name": "sources", "kind": "quality", "ok": len(urls) >= int(q["min_sources"]),
                       "detail": f"{len(urls)} distinct source URL(s) (minimum {q['min_sources']})"})
    if q.get("min_confidence"):
        conf = None
        if isinstance(data, dict) and _num(data.get("confidence")) is not None:
            conf = _num(data.get("confidence"))
        else:
            m = re.search(r"confidence[^0-9]{0,12}([0-9]*\.?[0-9]+)\s*(%?)", text, flags=re.I)
            if m:
                conf = float(m.group(1)) / (100 if m.group(2) or float(m.group(1)) > 1 else 1)
        if conf is not None and conf > 1:
            conf /= 100
        need = float(q["min_confidence"])
        need = need / 100 if need > 1 else need
        checks.append({"name": "confidence", "kind": "quality", "ok": conf is not None and conf >= need,
                       "detail": f"stated confidence {conf:.2f} (minimum {need:.2f})" if conf is not None else "no confidence stated"})
    if q.get("min_relevance") and objective:
        words = {w for w in re.findall(r"[a-z][a-z0-9]{2,}", objective.casefold()) if w not in _STOP}
        covered = {w for w in words if w in lower}
        score = len(covered) / len(words) if words else 1.0
        need = float(q["min_relevance"])
        need = need / 100 if need > 1 else need
        checks.append({"name": "relevance", "kind": "quality", "ok": score >= need, "score": round(score, 2),
                       "detail": f"covers {len(covered)}/{len(words)} key terms of the task ({score:.0%}, minimum {need:.0%})"})
    return checks


# ----------------------------------------------------------------------------- engine
def evaluate(text: str, *, output_format: str = "text", schema: dict[str, Any] | None = None,
             rules: list[dict[str, Any]] | None = None, quality: dict[str, Any] | None = None,
             on_fail: str = "request_approval", min_score: float = 0.0, objective: str = "") -> dict[str, Any]:
    """Run every configured check. Failed schema/quality checks take ``on_fail``; business rules take their own action."""
    text = text or ""
    data = extract_json(text) if (output_format == "json" or schema or rules or (quality or {}).get("required_fields")) else None
    checks: list[dict[str, Any]] = []
    fail_action = {"request_approval": "require_approval"}.get(on_fail, on_fail)
    if fail_action not in ACTIONS:
        fail_action = "require_approval"
    if output_format == "json" and not schema:
        checks.append({"name": "json output", "kind": "schema", "ok": data is not None,
                       "detail": "valid JSON" if data is not None else "output is not valid JSON"})
    if schema:
        checks.append(check_schema(data, schema))
    for check in checks:
        check.setdefault("action", fail_action)
    for check in check_quality(text, data, quality or {}, objective):
        check["action"] = fail_action
        checks.append(check)
    for rule in rules or []:
        checks.append(check_rule(data, text, rule))
    scored = [c for c in checks if c["kind"] != "business_rule"]
    score = round(sum(c.get("score", 1.0 if c["ok"] else 0.0) for c in scored) / len(scored), 3) if scored else 1.0
    if scored and min_score and score < float(min_score):
        checks.append({"name": "overall score", "kind": "quality", "ok": False, "action": fail_action,
                       "detail": f"score {score:.2f} below minimum {float(min_score):.2f}"})
    failed = [c for c in checks if not c["ok"]]
    action = max((c.get("action", fail_action) for c in failed), key=lambda a: _RANK[a], default="pass")
    return {"passed": not failed, "score": score, "action": action, "checks": checks,
            "summary": "all checks passed" if not failed else "; ".join(f"{c['name']}: {c['detail']}" for c in failed)[:900],
            "parsed": data is not None}
