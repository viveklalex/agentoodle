"""Is a path the user mentioned inside the computer-files scope they allowed? Used by the planner to stop a job before it
runs (with a clear fix) instead of letting an agent fail and guess why."""
from __future__ import annotations

import os
import re


def _norm(path: str) -> str:
    path = path.strip().strip("\"'`").replace("\\", "/")
    path = re.sub(r"/{2,}", "/", path).rstrip("/")
    return path.lower() if re.match(r"^[a-z]:", path, re.I) or os.name == "nt" else path


def outside_scope(path: str) -> str | None:
    from agentoodle.db import SessionLocal
    from agentoodle.models import PlatformSetting

    try:
        with SessionLocal() as db:
            row = db.get(PlatformSetting, "computer_files")
            scope = (row.value if row and row.value else None) or {"mode": "computer"}
    except Exception:  # noqa: BLE001 — without the setting, the files server itself enforces the scope
        return None
    if scope.get("mode", "computer") == "computer" or path.startswith("~"):
        return None
    target = _norm(path)
    for folder in scope.get("folders", []):
        if not folder.get("enabled", True):
            continue
        root = _norm(str(folder.get("path", "")))
        if root and (target == root or target.startswith(root + "/")):
            return None
    return (f"'{path}' is outside the folders agents may use. Add it (or a parent folder) under MCP & tools → "
            "Built-in tools → Computer files, or switch the scope to Whole computer.")
