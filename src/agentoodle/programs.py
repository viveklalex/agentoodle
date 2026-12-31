"""Whether a Python program is proved to do nothing but read the job's own files, reckon and print.

A terminal command that only reads runs at once (fsguard.command_effects); a program did not, and every sum waited some 8 seconds for a look at it (measured 2026-12-31).
This is a proof, not a guess: one thing in the program that is not known to be harmless, and it is looked at like any other. No model is told anything here, and nothing is refused.
"""
from __future__ import annotations

import ast
import importlib
from functools import lru_cache
from pathlib import Path
from types import ModuleType

# They reckon and shape text, and hold no way to a file, a program, the network or the inside of Python.
PURE = frozenset("json re math cmath statistics datetime collections itertools functools csv decimal fractions random textwrap unicodedata calendar html bisect heapq time zoneinfo".split())
WORKBOOK = {"data_only", "read_only", "keep_links", "rich_text"}      # openpyxl.load_workbook reads one; what it gives can only be written with save()
ONLY = {"openpyxl": frozenset(), "functools": frozenset("reduce partial lru_cache cache cmp_to_key total_ordering".split())}      # the rest of it reaches things by their name (update_wrapper)
# They run text as a program, reach things by a name put together at run time, hand out the class of an open file, or wait for somebody.
CLOSED = frozenset("eval exec compile globals locals vars getattr setattr delattr type input breakpoint help memoryview exit quit copyright credits license".split())
WRITES = frozenset("save vba_archive".split())
INSIDE = ("_", "gi_", "cr_", "ag_", "f_", "tb_", "co_")      # what leads into Python itself: frames, code, the names of a module


def _holds(module: str, name: str) -> bool:
    """A name of such a module that is not itself another module (json.codecs leads to open())."""
    if name not in ONLY.get(module, {name}):
        return False
    there = getattr(importlib.import_module(module), name, None)
    return there is not None and not name.startswith("_") and not isinstance(there, ModuleType)


def _own_file(call: ast.Call, workspace: Path, workbook: bool = False) -> bool:
    """open(...) for reading, on a file of the workspace whose name stands in the program."""
    given = {k.arg: k.value for k in call.keywords}
    if workbook:
        if len(call.args) != 1 or set(given) - WORKBOOK:
            return False
        given = {}
    if not call.args or set(given) - {"mode", "encoding", "newline", "errors"} or len(call.args) > 2:
        return False
    path, mode = call.args[0], call.args[1] if len(call.args) == 2 else given.get("mode", ast.Constant("r"))
    if not all(isinstance(x, ast.Constant) and isinstance(x.value, str) for x in (path, mode)) or mode.value not in {"r", "rt", "rb", "tr", "br"}:
        return False
    try:
        there = (workspace / path.value).resolve()
        inside = there.relative_to(workspace.resolve())
    except (OSError, ValueError):
        return False
    return not any(part.startswith(".") for part in inside.parts)


@lru_cache(maxsize=256)
def only_reads(code: str, workspace: str) -> bool:
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    modules: dict[str, str] = {}
    opened = set()                                      # each place where open() itself is called the harmless way
    books = set()                                       # the names load_workbook has here
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "openpyxl" and not node.level:
            books.update(a.asname or a.name for a in node.names if a.name == "load_workbook")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(a.name not in PURE | {"openpyxl"} for a in node.names):
                return False
            modules.update({a.asname or a.name: a.name for a in node.names})
        elif isinstance(node, ast.ImportFrom) and node.module == "openpyxl" and not node.level:
            if any(a.name != "load_workbook" for a in node.names):
                return False
        elif isinstance(node, ast.ImportFrom):
            if node.level or node.module not in PURE or not all(_holds(node.module, a.name) for a in node.names):
                return False
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "open":
            if not _own_file(node, Path(workspace)):
                return False
            opened.add(id(node.func))
        elif isinstance(node, ast.Call) and (isinstance(node.func, ast.Name) and node.func.id in books
                                             or isinstance(node.func, ast.Attribute) and node.func.attr == "load_workbook"):
            if not _own_file(node, Path(workspace), workbook=True):
                return False
            opened.add(id(node.func))
    asked = {id(a.value) for a in ast.walk(tree) if isinstance(a, ast.Attribute)}
    for node in ast.walk(tree):
        if isinstance(node, ast.MatchClass):            # case x(name=y) takes an attribute without writing it as one
            return False
        if isinstance(node, ast.Name):
            if node.id in CLOSED or node.id.startswith("__") and node.id != "__name__" or node.id in {"open", *books} and id(node) not in opened:
                return False
            if node.id in modules and isinstance(node.ctx, ast.Load) and id(node) not in asked:
                return False                            # a module handed on under another name: what is taken from it there is not seen here
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith(INSIDE) or node.attr in WRITES:
                return False
            if isinstance(node.value, ast.Name) and node.value.id in modules and id(node) not in opened and not _holds(modules[node.value.id], node.attr):
                return False
    return True


def opens_nothing(code: str) -> bool:
    """It reckons and prints, and reads no file at all: what comes out of it stood in it."""
    return "open" not in code and "load_workbook" not in code and only_reads(code, ".")
