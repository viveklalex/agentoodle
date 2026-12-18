"""Custom tools: Python functions proposed by agents (or written by users), run in the isolated sandbox.

The code must define `run(**arguments)` and return something JSON-serialisable. It runs with the
sandbox interpreter (`-I`, scrubbed environment without secrets, working directory = workspace,
timeout), never inside the Agentoodle process.
"""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

PREFIX = "custom__"
NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,40}$")
RESULT_MARK = "__AGENTOODLE_RESULT__"

RUNNER = '''
import json, sys
_args = json.load(open(sys.argv[1], encoding="utf-8"))
{code}
_result = run(**_args)
print("{mark}" + json.dumps(_result, default=str, ensure_ascii=False))
'''


_PY_TO_JSON = {"str": "string", "int": "integer", "float": "number", "bool": "boolean", "list": "array", "dict": "object"}


def normalize_parameters(parameters: Any, code: str) -> dict[str, Any]:
    """Accept loose schemas from small models; fall back to the run() signature."""
    if isinstance(parameters, str):
        try:
            parameters = json.loads(parameters)
        except ValueError:
            parameters = None
    if isinstance(parameters, dict) and parameters:
        if parameters.get("type") == "object" and isinstance(parameters.get("properties", {}), dict):
            return {"type": "object", "properties": parameters.get("properties") or {}, **({"required": parameters["required"]} if isinstance(parameters.get("required"), list) else {})}
        if "properties" in parameters and isinstance(parameters["properties"], dict):
            return {"type": "object", "properties": parameters["properties"]}
        if all(isinstance(v, (dict, str)) for v in parameters.values()):
            props = {k: (v if isinstance(v, dict) else {"type": _PY_TO_JSON.get(v, v if v in _PY_TO_JSON.values() else "string")})
                     for k, v in parameters.items()}
            return {"type": "object", "properties": props}
    try:
        tree = ast.parse(code or "")
    except SyntaxError:
        return {"type": "object", "properties": {}}
    target = "run"
    for node in tree.body:  # run = some_function → infer from some_function
        if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Name)
                and any(isinstance(t, ast.Name) and t.id == "run" for t in node.targets)):
            target = node.value.id
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == target:
            args = node.args.args
            defaults = len(node.args.defaults)
            props, required = {}, []
            for index, arg in enumerate(args):
                hint = arg.annotation.id if isinstance(arg.annotation, ast.Name) else "str"
                props[arg.arg] = {"type": _PY_TO_JSON.get(hint, "string")}
                if index < len(args) - defaults:
                    required.append(arg.arg)
            return {"type": "object", "properties": props, **({"required": required} if required else {})}
    return {"type": "object", "properties": {}}


def validate(name: str, description: str, parameters: dict[str, Any], code: str) -> list[str]:
    problems = []
    if not NAME_RE.match(name or ""):
        problems.append("name must be 3–41 lowercase letters, digits or _ and start with a letter")
    if len((description or "").strip()) < 10:
        problems.append("description must explain what the tool does")
    if not isinstance(parameters, dict) or parameters.get("type") != "object":
        problems.append('parameters must be a JSON schema object: {"type": "object", "properties": {...}}')
    try:
        tree = ast.parse(code or "")
        defines_run = any((isinstance(n, ast.FunctionDef) and n.name == "run")
                          or (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "run" for t in n.targets))
                          for n in tree.body)
        if not defines_run:
            problems.append("code must define a top-level function run(**arguments)")
    except SyntaxError as exc:
        problems.append(f"code has a syntax error: {exc}")
    if len(code or "") > 20000:
        problems.append("code is longer than 20,000 characters")
    return problems


def risk_notes(code: str) -> list[str]:
    """Plain-language hints for the human reviewer (not a security boundary)."""
    notes = []
    checks = {
        r"\b(subprocess|os\.system|os\.popen|pty)\b": "starts other programs",
        r"\b(requests|httpx|urllib|socket|aiohttp)\b": "uses the network",
        r"\b(shutil\.rmtree|os\.remove|os\.unlink|\.unlink\(|rmdir)\b": "deletes files",
        r"open\([^)]*['\"][wa]": "writes files",
        r"\b(eval|exec|compile|__import__)\b": "runs dynamic code",
        r"\.\.[/\]|[A-Za-z]:\\|^/|expanduser": "may reach paths outside the workspace",
    }
    for pattern, text in checks.items():
        if re.search(pattern, code or "", re.M):
            notes.append(text)
    return notes


def _sandbox() -> tuple[Path, Path]:
    """Sandbox interpreter + workspace: reuse the Python MCP server's, else the defaults."""
    from agentoodle.config import get_settings
    from agentoodle.integrations.mcp_bridge import mcp_bridge
    from agentoodle.mcp_servers.python_sandbox import ensure_sandbox

    sandbox, workspace = Path("./.python-sandbox"), Path(get_settings().workspace_dir)
    for config in mcp_bridge.servers.values():
        args = [str(a) for a in config.get("args", [])]
        if "agentoodle.mcp_servers.python_sandbox" in args:
            if "--sandbox" in args:
                sandbox = Path(args[args.index("--sandbox") + 1])
            if "--workspace" in args:
                workspace = Path(args[args.index("--workspace") + 1])
            break
    workspace = workspace.resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    return ensure_sandbox(sandbox.resolve(), ""), workspace


def execute(code: str, arguments: dict[str, Any], timeout_seconds: int = 60) -> dict[str, Any]:
    from agentoodle.mcp_servers.python_sandbox import scrubbed_env

    python, workspace = _sandbox()
    env = scrubbed_env(python.parent.parent)
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "tool.py"
        args_file = Path(tmp) / "args.json"
        script.write_text(RUNNER.format(code=code, mark=RESULT_MARK), encoding="utf-8")
        args_file.write_text(json.dumps(arguments or {}), encoding="utf-8")
        started = time.perf_counter()
        try:
            proc = subprocess.run([str(python), "-I", str(script), str(args_file)], cwd=str(workspace), env=env,
                                  capture_output=True, stdin=subprocess.DEVNULL, text=True, encoding="utf-8",
                                  errors="replace", timeout=max(1, min(int(timeout_seconds), 300)))
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"Timed out after {timeout_seconds}s"}
    stdout = proc.stdout or ""
    result = None
    if RESULT_MARK in stdout:
        before, _, tail = stdout.rpartition(RESULT_MARK)
        stdout = before
        try:
            result = json.loads(tail.strip())
        except ValueError:
            result = tail.strip()
    return {"ok": proc.returncode == 0 and RESULT_MARK in (proc.stdout or ""), "result": result,
            "stdout": stdout[-4000:], "stderr": (proc.stderr or "")[-4000:],
            "seconds": round(time.perf_counter() - started, 2)}


def schema_for(tool) -> dict[str, Any]:
    return {"type": "function", "function": {
        "name": PREFIX + tool.name,
        "description": f"[custom tool] {tool.description}",
        "parameters": tool.parameters or {"type": "object", "properties": {}},
    }}
