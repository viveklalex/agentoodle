"""Numbers in an answer are calculated, not guessed: a language model writes "401.5" for 17% of 2350 as easily as 399.5.

The model only says which calculations a question needs, as expressions; the platform works them out and the answer is
written with the exact results in front of it.
"""
from __future__ import annotations

import ast
import json
import math
import operator
import re
from typing import Any

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv, ast.Mod: operator.mod,
        ast.FloorDiv: operator.floordiv, ast.Pow: operator.pow}
_FUNCS = {"sqrt": math.sqrt, "round": round, "min": min, "max": max, "abs": abs, "log": math.log, "log10": math.log10, "exp": math.exp}
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def calculate(expression: str) -> float | None:
    """The value of a plain arithmetic expression; None for anything else (no names, no code, no huge powers)."""
    def value(n: ast.AST) -> float:
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and not isinstance(n.value, bool):
            return n.value
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            return -value(n.operand) if isinstance(n.op, ast.USub) else value(n.operand)
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            a, b = value(n.left), value(n.right)
            if isinstance(n.op, ast.Pow) and (abs(b) > 400 or abs(a) > 1e6):
                raise ValueError("too large")
            return _OPS[type(n.op)](a, b)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FUNCS and not n.keywords:
            return _FUNCS[n.func.id](*[value(x) for x in n.args])
        if isinstance(n, ast.Name) and n.id in ("pi", "e"):
            return getattr(math, n.id)
        raise ValueError("not arithmetic")

    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", str(expression or "")).replace("×", "*").replace("÷", "/").replace("^", "**").replace("−", "-")
    if len(text) > 300:
        return None
    try:
        got = value(ast.parse(text.strip(), mode="eval").body)
        return float(got) if math.isfinite(got) else None
    except Exception:  # noqa: BLE001 - whatever is not a plain sum is simply not checked
        return None


def same(stated: float, exact: float, text: str = "") -> bool:
    """Equal at the precision the reply itself uses: 2.8 is right for 2.777…, 401.5 is wrong for 399.5."""
    digits = len(text.split(".")[1]) if "." in text else 0
    return abs(stated - exact) <= max(0.5 * 10 ** -digits, abs(exact) * 1e-9) * 1.001


def numbers(text: str) -> list[str]:
    return [m.replace(",", "") for m in _NUMBER.findall(text or "")]


_SCHEMA = {"type": "object", "properties": {"results": {"type": "array", "maxItems": 6, "items": {"type": "object", "properties": {
    "what": {"type": "string"}, "formula": {"type": "string"}, "expression": {"type": "string"}},
    "required": ["what", "formula", "expression"]}}}, "required": ["results"]}
_SYSTEM = """List the results MESSAGE asks for that have to be calculated, for a calculator. Do not answer it and do not work anything out yourself.
Only the results the person wants to know, not the steps on the way: usually one.
- "what": the result, in a few words
- "formula": the complete known formula for it, in letters and words
- "expression": that whole formula in ONE line with the numbers of MESSAGE filled in (EARLIER only tells what words like "that" mean). Only digits and + - * / ** ( ) sqrt pi. 17% of 2350 is 17/100*2350. No units, no words, no currency signs, no result.
An empty list when the message asks for no calculation. JSON only."""


async def worked_out(question: str, history: list[dict[str, str]], model: str) -> list[dict[str, Any]]:
    """What the answer to a question needs calculated, with the exact results. The model is asked before any answer exists:
    shown one, it bends the calculation until it fits. Only for a message with numbers in it. Unanswered = none."""
    from agentoodle.llm.ollama import OllamaClient

    if not numbers(question):
        return []
    try:
        r = await OllamaClient().chat([{"role": "system", "content": _SYSTEM},
                                       {"role": "user", "content": json.dumps({"EARLIER": [str(h.get("content") or "")[:500] for h in history[-2:]],
                                                                               "MESSAGE": question[:2000]}, ensure_ascii=False)}],
                                      model=model, temperature=0.0, response_format=_SCHEMA, max_tokens=600)
        listed = json.loads(r.get("content") or "{}").get("results") or []
    except Exception:  # noqa: BLE001
        return []
    done = []
    for c in listed:
        exact = calculate(c.get("expression"))
        # A number standing alone is not a calculation.
        if exact is not None and len(numbers(str(c["expression"]))) > 1:
            done.append({"what": str(c.get("what") or "")[:120], "expression": str(c["expression"])[:200], "exact": float(f"{exact:.12g}")})
    return done


def note(sums: list[dict[str, Any]]) -> str:
    return ("\nWorked out exactly with a calculator just now; use these results, do not work them out again:\n" + lines(sums)) if sums else ""


def lines(sums: list[dict[str, Any]]) -> str:
    return "\n".join(f"- {c['what']}: {c['expression']} = {_plain(c['exact'])}" for c in sums)


def _plain(x: float) -> str:
    return f"{x:.6f}".rstrip("0").rstrip(".") if abs(x) >= 1e-4 or x == 0 else f"{x:.6g}"


def has_result(reply: str, sums: list[dict[str, Any]]) -> bool:
    """Whether the reply states every asked result, at its own precision."""
    said = numbers(reply)
    return all(any(same(float(n), abs(c["exact"]), n) for n in said) for c in sums)
