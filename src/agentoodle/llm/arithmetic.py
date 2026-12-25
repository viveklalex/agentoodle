"""A calculator: a language model writes "401.5" for 17% of 2350 as easily as 399.5, so it is given one.
"""
from __future__ import annotations

import ast
import math
import operator
import re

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


def numbers(text: str) -> list[str]:
    return [m.replace(",", "") for m in _NUMBER.findall(text or "")]
