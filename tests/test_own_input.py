"""A tool program answers its first call, also when that call loads a library that looks at the standard input or starts a program."""
import asyncio
import json
import os
import sys

import openpyxl
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def test_the_first_workbook_after_a_start_is_read(tmp_path):
    book = openpyxl.Workbook()
    book.active.append(["Total", 539])
    book.save(tmp_path / "a.xlsx")
    (tmp_path / "scope.json").write_text(json.dumps({"mode": "computer", "folders": []}), encoding="utf-8")

    async def go(module: str, args: list[str], tool: str, given: dict) -> str:
        server = StdioServerParameters(command=sys.executable, args=["-m", module, *args], env={**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)})
        async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            return str(await asyncio.wait_for(session.call_tool(tool, given), 30))

    said = asyncio.run(go("agentoodle.mcp_servers.local_files", ["--config", str(tmp_path / "scope.json")], "files", {"action": "read", "path": str(tmp_path / "a.xlsx")}))
    assert "539" in said, said
    said = asyncio.run(go("agentoodle.mcp_servers.terminal", ["--workspace", str(tmp_path)], "run_command", {"command": f'"{sys.executable}" -c "print(6*7)"' if os.name != "nt" else "python -c \"print(6*7)\""}))
    assert "42" in said, said
