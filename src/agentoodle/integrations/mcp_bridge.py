"""Persistent MCP client bridge for configured stdio and Streamable HTTP servers.

MCP sessions stay open for the process lifetime so stateful tools (browser and
computer-use sessions) can reuse the same server context across successive calls.
"""
from __future__ import annotations

import asyncio
import logging
import json
import os
import re
import sys
import time
from collections import Counter
from contextlib import AsyncExitStack
from typing import Any
from uuid import UUID

from agentoodle.config import get_settings
from agentoodle.cua_setup import find_cua_driver  # noqa: F401  (re-exported)


def _inner_failure(text_parts: list[str]) -> str:
    """The error a tool reported inside its own JSON result, or "" when it reports none."""
    for text in text_parts[:3]:
        text = (text or "").strip()
        if not text.startswith("{"):
            continue
        try:
            data = json.loads(text)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        failed = data.get("ok") is False or (isinstance(data.get("exit_code"), int) and data["exit_code"] != 0)
        if failed:
            detail = data.get("error") or (str(data.get("stderr") or "")[-800:]) or "the tool reported a failure"
            return str(detail)[:1200]
    return ""


logger = logging.getLogger(__name__)


# What the screen program offers for its own upkeep: how its pointer looks, recording itself, its settings, updates and sessions. No task of a
# person needs them, so agents are not shown them. Any server's configuration can name such tools in "not_offered".
OWN_UPKEEP = ["set_agent_cursor_enabled", "set_agent_cursor_motion", "set_agent_cursor_theme", "set_agent_cursor_badge", "get_agent_cursor_state", "move_cursor",
              "start_recording", "stop_recording", "get_recording_state", "get_config", "set_config", "check_permissions", "health_report", "debug_window_info",
              "check_for_update", "install_extension", "browser_motion_policy", "start_session", "get_session", "list_sessions", "end_session"]


def _offered(tools: Any, config: dict[str, Any]) -> list[Any]:
    left_out = set(config.get("not_offered") or [])
    return [t for t in tools if t.name not in left_out]


class MCPBridgeError(RuntimeError):
    pass


def hints(tool: Any, config: dict[str, Any]) -> dict[str, bool]:
    """What an app says about its own tool: does it only read, does it reach other people, can it destroy something. What it leaves out
    counts as the careful answer (that is also how the MCP standard means it)."""
    said = getattr(tool, "annotations", None)
    reads = getattr(said, "readOnlyHint", None) is True
    return {"account": ((config.get("auth") or {}).get("type") == "signin") or bool(config.get("account")), "reads": reads,
            "reaches_others": not reads and getattr(said, "openWorldHint", None) is not False, "destroys": not reads and getattr(said, "destructiveHint", None) is not False}


HOST_PATH = re.compile(r"^([A-Za-z]:[\\/]|~[\\/]|/(Users|home|mnt|media|Volumes)/)")


def computer_files_config():
    """Where the computer-files scope is kept for native installs (the helper keeps its own copy for Docker)."""
    return get_settings().workspace_dir.resolve().parent / "data" / "computer_files.json"


def portable_command(command: str, args: list[str]) -> tuple[str, list[str]]:
    """Let one MCP_SERVERS_JSON work on Windows, Linux, macOS and in Docker.

    * ``cmd /c X ...`` (needed on Windows to start npx) becomes ``X ...`` elsewhere.
    * ``npx -y <package>[@version] ...`` runs the globally installed package directly when it is installed (the Docker
      image preinstalls the default servers), so no download happens at run time and Playwright keeps its browser.
    """
    import os
    import shutil
    import subprocess
    from pathlib import Path

    if os.name != "nt" and command.lower() in {"cmd", "cmd.exe"} and args[:1] and args[0].lower() in {"/c", "/s"}:
        command, args = args[1], args[2:]
    if command == "npx" and os.name != "nt":
        rest = [a for a in args if a not in {"-y", "--yes"}]
        if rest and not rest[0].startswith("-"):
            spec = rest[0]
            name = spec if not spec[1:].count("@") else spec[: spec.rindex("@")]
            try:
                root = Path(subprocess.run(["npm", "root", "-g"], capture_output=True, text=True, timeout=10).stdout.strip())
                manifest = json.loads((root / name / "package.json").read_text(encoding="utf-8"))
                bins = manifest.get("bin")
                entry = bins if isinstance(bins, str) else (next(iter(bins.values())) if bins else None)
                node = shutil.which("node")
                if entry and node:
                    return node, [str(root / name / entry), *rest[1:]]
            except (OSError, ValueError, subprocess.SubprocessError, StopIteration):
                pass
    return command, args


def save_images(images: list[dict[str, str]], tool: str) -> list[str]:
    """Screens and captures returned by MCP tools (CUA get_desktop_state, zoom…) become workspace files, so a job can
    show them in Deliveries or send them on (Telegram send_file). Returns workspace-relative paths."""
    import base64
    from datetime import datetime

    root = get_settings().workspace_dir.resolve()
    folder = root / "screenshots"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
    short = "".join(c for c in tool.split("__")[-1] if c.isalnum() or c in "-_")[:30] or "image"
    paths = []
    for i, image in enumerate(images[:8]):
        ext = {"image/png": "png", "image/jpeg": "jpg", "image/jpg": "jpg", "image/webp": "webp", "image/gif": "gif"}.get(
            str(image.get("mime_type", "")).lower(), "png")
        try:
            data = base64.b64decode(str(image.get("data") or ""), validate=False)
        except Exception:  # noqa: BLE001
            continue
        if not data:
            continue
        target = folder / f"{short}-{stamp}{'-' + str(i + 1) if i else ''}.{ext}"
        target.write_bytes(data)
        paths.append(str(target.relative_to(root)).replace("\\", "/"))
    return paths


TOGGLES_KEY = "mcp_server_toggles"
DEFAULT_OFF = {"cua"}  # desktop control is opt-in; every other configured server starts switched on


def load_toggles() -> dict[str, bool] | None:
    """On/off switches set in MCP & tools (PlatformSetting), shared by the API and the worker."""
    try:
        from agentoodle.db import SessionLocal
        from agentoodle.models import PlatformSetting

        with SessionLocal() as db:
            row = db.get(PlatformSetting, TOGGLES_KEY)
            return {str(k): bool(v) for k, v in ((row.value or {}) if row else {}).items()}
    except Exception:
        return None


def is_enabled(name: str, toggles: dict[str, bool]) -> bool:
    if name in toggles:
        return toggles[name]
    if name == "cua":
        return get_settings().cua_auto  # CUA_AUTO=true in .env switches CUA on without the UI
    return name not in DEFAULT_OFF


def _told(args: list[str], env: dict[str, Any] | None) -> dict[str, str] | None:
    """What a tool program is told besides the usual. A program started this way gets none of the platform's settings by itself, so the code tool never knew where on
    the person's computer its files lie: agents looked for them in the wrong place and saved them again (2026-12-25). Only our own programs are told the folder."""
    told = {str(k): str(v) for k, v in (env or {}).items()}
    if any(a.startswith("agentoodle.") for a in args) and os.environ.get("AGENTOODLE_OUTPUT_DIR"):
        told.setdefault("AGENTOODLE_OUTPUT_DIR", os.environ["AGENTOODLE_OUTPUT_DIR"])
    return told or None


REST_AFTER = 600             # seconds


class MCPBridge:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.servers: dict[str, dict[str, Any]] = {}
        self.external_tools: dict[str, dict[str, Any]] = {}
        self._sessions: dict[str, Any] = {}
        self._owners: dict[str, tuple[asyncio.Task, asyncio.Event]] = {}     # one task per connection, see _connect
        self.disabled_servers: set[str] = set()
        self._retry_at: dict[str, float] = {}
        self._used: dict[str, float] = {}              # when a plugin's program was last asked something
        self._asked = Counter()                        # how many calls it is answering right now
        self._missed_since: dict[str, float] = {}      # when a step first had to wait for a server that is offline
        self._started = time.monotonic()
        self.env_servers: dict[str, dict[str, Any]] = {}
        self.installed: dict[str, dict[str, Any]] = {}  # UI-installed plugins (PostgreSQL), keyed by server name
        if self.settings.mcp_servers_json.strip():
            try:
                parsed = json.loads(self.settings.mcp_servers_json)
                if isinstance(parsed, dict):
                    from agentoodle.tools.replaced import second_workspace_server

                    self.servers = {k: v for k, v in parsed.items() if not second_workspace_server(v)}
                    self.env_servers = dict(self.servers)
                else:
                    raise MCPBridgeError("MCP_SERVERS_JSON must be a JSON object")
            except json.JSONDecodeError as exc:
                raise MCPBridgeError(f"MCP_SERVERS_JSON is invalid JSON: {exc}") from exc
        # Built-in servers (no install step). An entry of the same name in MCP_SERVERS_JSON overrides each one.
        builtins: dict[str, dict[str, Any]] = {}
        if "cua" not in self.servers and self.settings.desktop_host_url:
            builtins["cua"] = {"transport": "http", "url": self.settings.desktop_host_url.rstrip("/") + "/mcp/",
                               "headers": {"Authorization": f"Bearer {self.settings.desktop_host_token}"}}
        elif "cua" not in self.servers:
            if (self.settings.desktop_backend or "omni").strip().lower() != "cua":
                builtins["cua"] = {"transport": "stdio", "command": "${PYTHON}",
                                   "args": ["-m", "agentoodle.mcp_servers.omni_desktop"]}
            else:
                driver = find_cua_driver(self.settings.cua_driver_path)
                if driver:
                    builtins["cua"] = {"transport": "stdio", "command": driver, "args": ["mcp"]}
        if self.settings.terminal_exec and "terminal" not in self.servers and self.settings.desktop_host_url \
                and self.settings.terminal_on_host:
            # Docker: run commands on the computer (its shells, git, installers), not inside the container.
            builtins["terminal"] = {"transport": "http", "url": self.settings.desktop_host_url.rstrip("/") + "/terminal/mcp/",
                                    "headers": {"Authorization": f"Bearer {self.settings.desktop_host_token}"}}
        elif self.settings.terminal_exec and "terminal" not in self.servers:
            builtins["terminal"] = {"transport": "stdio", "command": "${PYTHON}",
                                    "args": ["-m", "agentoodle.mcp_servers.terminal", "--workspace", str(self.settings.workspace_dir),
                                             "--max-seconds", str(self.settings.terminal_max_seconds)]}
        if self.settings.computer_files and "computer_files" not in self.servers:
            if self.settings.desktop_host_url:
                builtins["computer_files"] = {"transport": "http", "url": self.settings.desktop_host_url.rstrip("/") + "/files/mcp/",
                                              "headers": {"Authorization": f"Bearer {self.settings.desktop_host_token}"}}
            else:
                builtins["computer_files"] = {"transport": "stdio", "command": "${PYTHON}",
                                              "args": ["-m", "agentoodle.mcp_servers.local_files", "--config", str(computer_files_config())]}
        if self.settings.desktop_host_url and self.settings.browser_on_host:
            # Docker: connect to the single-owner AI Browser Manager running on the host (Google Chrome Stable + persistent profile).
            builtins["ai_browser"] = {"transport": "http", "url": self.settings.desktop_host_url.rstrip("/") + "/ai-browser/mcp/",
                                      "headers": {"Authorization": f"Bearer {self.settings.desktop_host_token}"}}
            self.servers.pop("ai_browser", None)
            self.servers.pop("playwright", None)
        elif self.settings.browser_on_host and "ai_browser" not in self.servers:
            builtins["ai_browser"] = {"transport": "stdio", "command": "${PYTHON}",
                                      "args": ["-m", "agentoodle.ai_browser"]}
            self.servers.pop("playwright", None)
        if self.settings.computer_use and "computer" not in self.servers:
            builtins["computer"] = {"transport": "stdio", "command": "${PYTHON}",
                                    "args": ["-m", "agentoodle.mcp_servers.computer", "--workspace", str(self.settings.workspace_dir)]}
        self.servers.update(builtins)
        self.env_servers.update(builtins)
        if isinstance(self.servers.get("cua"), dict):
            self.servers["cua"].setdefault("not_offered", OWN_UPKEEP)

    async def _close_server(self, server_name: str) -> None:
        task, close = self._owners.pop(server_name, (None, None))
        self._sessions.pop(server_name, None)
        if task is not None:
            close.set()
            _, open_ = await asyncio.wait({task}, timeout=5)    # a failed shutdown never holds up the others
            for t in open_:
                t.cancel()

    async def close(self) -> None:
        for name in list(self._owners):
            await self._close_server(name)

    async def _connect(self, server_name: str, config: dict[str, Any]):
        """Open the connection in a task of its own, which also closes it. The MCP client cancels the task that opened a
        connection when that connection breaks; opened from the worker's main task, one timed-out tool call used to
        restart the whole worker in the middle of a job."""
        ready: asyncio.Future = asyncio.get_running_loop().create_future()
        close = asyncio.Event()

        async def own() -> None:
            try:
                async with AsyncExitStack() as stack:
                    session = await self._enter(stack, server_name, config)
                    if not ready.done():
                        ready.set_result(session)
                    await close.wait()
            except BaseException as exc:  # noqa: BLE001 - reported to whoever is waiting; it stays inside this task
                if not ready.done():
                    ready.set_exception(exc if isinstance(exc, Exception)
                                        else MCPBridgeError(f"The connection to '{server_name}' was closed"))
                elif not close.is_set():
                    logger.warning("The connection to %s was lost (%s); the next call opens a new one", server_name, type(exc).__name__)
            finally:
                if self._owners.get(server_name, (None,))[0] is asyncio.current_task():
                    self._owners.pop(server_name, None)
                    self._sessions.pop(server_name, None)

        task = asyncio.create_task(own(), name=f"mcp-{server_name}")
        try:
            session = await ready
        except asyncio.CancelledError:
            task.cancel()
            raise
        self._owners[server_name], self._sessions[server_name] = (task, close), session
        return session

    async def _enter(self, stack: AsyncExitStack, server_name: str, config: dict[str, Any]):
        try:
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client
        except ImportError as exc:
            raise MCPBridgeError("Install the MCP dependency with: pip install -e '.[mcp]'") from exc

        transport = config.get("transport", "stdio")
        if transport == "stdio":
            command = config.get("command")
            if not command:
                raise MCPBridgeError(f"MCP stdio server '{server_name}' needs a command")
            if str(command) in {"${PYTHON}", "$PYTHON"}:
                # Run first-party Python MCP servers with the interpreter Agentoodle itself uses.
                command = sys.executable
            command, args = portable_command(str(command), [str(arg) for arg in config.get("args", [])])
            params = StdioServerParameters(
                command=command,
                args=args,
                env=_told(args, config.get("env")),
                cwd=config.get("cwd"),
            )
            read_stream, write_stream = await stack.enter_async_context(stdio_client(params))
        elif transport in {"http", "streamable_http", "streamable-http"}:
            # Fail fast and cleanly when the server is down: a failed connect inside streamablehttp_client leaves
            # anyio cancel scopes half-open, which can break the whole process (e.g. API startup).
            import httpx as _httpx
            _url = str(config.get("url") or "")
            try:
                async with _httpx.AsyncClient(timeout=3) as _probe:
                    await _probe.get(_url)
            except _httpx.HTTPError as exc:
                raise MCPBridgeError(f"MCP server '{server_name}' is not reachable at {_url}: {type(exc).__name__}") from exc
            from mcp.client.streamable_http import streamablehttp_client

            url = config.get("url")
            if not url:
                raise MCPBridgeError(f"MCP HTTP server '{server_name}' needs a url")
            from agentoodle.integrations.auth import http_auth_headers

            try:
                headers = await http_auth_headers(config)
            except Exception as exc:
                raise MCPBridgeError(f"MCP HTTP server '{server_name}' auth: {exc}") from exc
            auth = config.get("auth") or {}
            signed = None
            if auth.get("type") == "signin":              # the token is put on each request, renewed when it runs out
                from agentoodle.integrations.signin import SignedIn, access_token

                try:
                    await asyncio.to_thread(access_token, UUID(str(auth["connection"])))
                except Exception as exc:
                    raise MCPBridgeError(str(exc)) from exc
                signed = SignedIn(auth["connection"], str(url))
            read_stream, write_stream, *_ = await stack.enter_async_context(
                streamablehttp_client(str(url), headers=headers or None, auth=signed)
            )
        else:
            raise MCPBridgeError(f"Unsupported MCP transport for '{server_name}': {transport}")

        session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
        await session.initialize()
        return session

    async def _open(self, server_name: str, config: dict[str, Any]):
        """Connect and read the tool list within a time limit. One server that never answers (a lost reply, a wedged
        helper) is then reported as offline and tried again later; it cannot hold up the app's start or the other servers."""
        limit = float(os.environ.get("MCP_CONNECT_TIMEOUT_SECONDS", "45") or 45)
        try:
            async with asyncio.timeout(limit):
                session = await self._connect(server_name, config)
                return await session.list_tools()
        except BaseException as exc:
            await self._close_server(server_name)
            if isinstance(exc, TimeoutError):
                raise MCPBridgeError(f"MCP server '{server_name}' did not answer within {limit:g} s") from exc
            raise

    @staticmethod
    def _installed_from_db() -> dict[str, dict[str, Any]] | None:
        try:
            from agentoodle.db import SessionLocal
            from agentoodle.plugins.service import installed_server_configs

            with SessionLocal() as db:
                return installed_server_configs(db)
        except Exception:
            return None

    def _apply_installed(self, configs: dict[str, dict[str, Any]]) -> None:
        for name in list(self.installed):
            if name not in configs and name not in self.env_servers:
                self.servers.pop(name, None)
        self.installed = {k: v for k, v in configs.items() if k not in self.env_servers}
        self.servers.update(self.installed)

    def _apply_toggle_defaults(self) -> None:
        toggles = load_toggles()
        if toggles is None:
            toggles = {}
        for name in self.servers:
            if is_enabled(name, toggles):
                self.disabled_servers.discard(name)
            else:
                self.disabled_servers.add(name)

    async def let_rest(self) -> list[str]:
        """Close the programs of plugins that nobody has asked anything for a while; what they can do stays known, and the next call starts them again.
        Each took its memory in every program of the platform for as long as that ran, so a few dozen plugins would have filled the computer."""
        idle = [n for n in self._sessions if n in self.installed and self.servers.get(n, {}).get("transport", "stdio") == "stdio" and not self._asked[n]
                and time.monotonic() - self._used.setdefault(n, time.monotonic()) > REST_AFTER]
        for name in idle:
            self._used.pop(name, None)
            await self._close_server(name)
        return idle

    async def sync_toggles(self) -> dict[str, list[str]]:
        """Apply on/off switches changed in another process (the UI talks to the API; agents run in the worker)."""
        # No saved switches = every server at its default; failed servers must still be retried (a helper that was
        # down when this process started used to leave them offline until a restart).
        toggles = load_toggles() or {}
        started, stopped = [], []
        for name in list(self.servers):
            want = is_enabled(name, toggles)
            failed = f"__error__{name}" in self.external_tools
            if want and failed and time.monotonic() - self._retry_at.get(name, 0) > 30:
                self._retry_at[name] = time.monotonic()
                try:
                    await self.resume_server(name)
                    started.append(name)
                except MCPBridgeError:
                    pass
            elif want and name in self.disabled_servers:
                try:
                    await self.resume_server(name)
                except MCPBridgeError:
                    pass  # recorded under __error__<name>
                started.append(name)
            elif not want and name not in self.disabled_servers:
                await self.stop_server(name)
                stopped.append(name)
        await self.let_rest()
        return {"started": started, "stopped": stopped}

    def connected(self) -> set[str]:
        """Servers whose tools can be used now."""
        return {str(item["server"]) for item in self.external_tools.values() if item.get("server")} - self.disabled_servers

    def offline(self, tools: Any) -> list[str]:
        """The switched-on servers these tools belong to that are not connected at the moment."""
        return [n for n in self.servers if n not in self.disabled_servers and f"__error__{n}" in self.external_tools
                and any(str(t).startswith(f"mcp__{n}__") for t in tools or [])]

    async def wait_for(self, tools: Any, most: float = 240.0) -> list[str]:
        """Wait until the servers of these tools are connected, and say which are still not. A computer that wakes up needs minutes before its
        helper answers; a job that began in the first second was told that the tool for the person's files does not exist (2026-12-24).
        The regular sync does the reconnecting. A server that has been away longer than `most` holds up nobody any more."""
        while True:
            down = self.offline(tools)
            for name in [n for n in self._missed_since if f"__error__{n}" not in self.external_tools]:
                self._missed_since.pop(name)
            if not any(time.monotonic() - self._missed_since.setdefault(n, time.monotonic()) < most for n in down):
                return down
            await asyncio.sleep(2)

    async def sync_installed(self) -> dict[str, list[str]]:
        """Pick up plugins installed/removed through the UI without restarting the process."""
        configs = self._installed_from_db()
        if configs is None:
            return {"added": [], "removed": []}
        configs = {k: v for k, v in configs.items() if k not in self.env_servers}
        added = [k for k, v in configs.items() if self.installed.get(k) != v]
        removed = [k for k in self.installed if k not in configs]
        for name in removed:
            try:
                await self.delete_server(name)
            except MCPBridgeError:
                pass
            self.installed.pop(name, None)
        toggles = load_toggles() or {}
        for name in added:
            self.installed[name] = configs[name]
            self.servers[name] = configs[name]
            if not is_enabled(name, toggles):
                self.disabled_servers.add(name)
                continue
            try:
                await self.resume_server(name)
            except MCPBridgeError:
                pass  # error is recorded under __error__<name> and shown in the UI
        changed = await self.sync_toggles()
        return {"added": added, "removed": removed, **changed}

    async def refresh(self) -> int:
        """Reconnect providers, discover tools and retain their MCP sessions."""
        configs = self._installed_from_db()
        if configs is not None:
            self._apply_installed(configs)
        await self.close()
        self.external_tools.clear()
        self._apply_toggle_defaults()
        wanted = [(name, config) for name, config in self.servers.items() if name not in self.disabled_servers]
        # All at once: each connection lives in a task of its own, and one slow server kept everybody waiting for twenty seconds at every start.
        opened = await asyncio.gather(*(self._open(name, config) for name, config in wanted), return_exceptions=True)
        for (server_name, config), result in zip(wanted, opened):
            try:
                if isinstance(result, BaseException):
                    raise result
                for tool in _offered(result.tools, config):
                    public_name = f"mcp__{server_name}__{tool.name}"
                    schema = tool.inputSchema or {"type": "object", "properties": {}}
                    self.external_tools[public_name] = {
                        "server": server_name,
                        "remote_name": tool.name,
                        "hints": hints(tool, config),
                        "config": config,
                        "schema": {
                            "type": "function",
                            "function": {
                                "name": public_name,
                                "description": tool.description or f"External MCP tool {tool.name}",
                                "parameters": schema,
                            },
                        },
                    }
            except Exception as exc:
                self.external_tools[f"__error__{server_name}"] = {"error": str(exc)[:1200]}
        return sum(1 for name in self.external_tools if not name.startswith("__error__"))


    async def stop_server(self, server_name: str) -> dict[str, Any]:
        if server_name not in self.servers:
            raise MCPBridgeError(f"MCP server '{server_name}' is not configured")
        self.disabled_servers.add(server_name)
        await self._close_server(server_name)
        for tool_name in [name for name, item in self.external_tools.items() if item.get("server") == server_name]:
            self.external_tools.pop(tool_name, None)
        return {"name": server_name, "status": "stopped"}

    async def resume_server(self, server_name: str) -> dict[str, Any]:
        if server_name not in self.servers and (configs := self._installed_from_db()) is not None:
            self._apply_installed(configs)              # a process that opens apps only when it needs one (the Overseer, also for Telegram) learns of them here
        if server_name not in self.servers:
            raise MCPBridgeError(f"MCP server '{server_name}' is not configured")
        self.disabled_servers.discard(server_name)
        await self._close_server(server_name)
        config = self.servers[server_name]
        try:
            result = await self._open(server_name, config)
            for stale in [n for n, item in self.external_tools.items() if item.get("server") == server_name]:
                self.external_tools.pop(stale, None)
            for tool in _offered(result.tools, config):
                public_name = f"mcp__{server_name}__{tool.name}"
                self.external_tools[public_name] = {
                    "server": server_name,
                    "remote_name": tool.name,
                    "hints": hints(tool, config),
                    "config": config,
                    "schema": {"type": "function", "function": {
                        "name": public_name,
                        "description": tool.description or f"External MCP tool {tool.name}",
                        "parameters": tool.inputSchema or {"type": "object", "properties": {}},
                    }},
                }
            self.external_tools.pop(f"__error__{server_name}", None)
            return {"name": server_name, "status": "online", "tool_count": len(result.tools)}
        except Exception as exc:
            self.external_tools[f"__error__{server_name}"] = {"error": str(exc)[:1200]}
            raise MCPBridgeError(f"Could not resume MCP server '{server_name}': {exc}") from exc

    async def delete_server(self, server_name: str) -> dict[str, Any]:
        if server_name not in self.servers:
            raise MCPBridgeError(f"MCP server '{server_name}' is not configured")
        await self._close_server(server_name)
        self.servers.pop(server_name, None)
        self.disabled_servers.discard(server_name)
        for tool_name in [name for name, item in self.external_tools.items()
                          if item.get("server") == server_name or name == f"__error__{server_name}"]:
            self.external_tools.pop(tool_name, None)
        return {"name": server_name, "status": "removed_from_runtime"}

    async def call(self, public_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        item = self.external_tools.get(public_name)
        if not item or public_name.startswith("__error__"):
            raise MCPBridgeError(f"External MCP tool '{public_name}' is not loaded")
        server_name = str(item["server"])
        if server_name in self.disabled_servers:
            raise MCPBridgeError(f"MCP server '{server_name}' is stopped")
        if server_name == "filesystem":
            host_path = next((str(v) for v in (arguments or {}).values() if isinstance(v, str) and HOST_PATH.match(v.strip().strip("\"'"))), None)
            if host_path:
                return {"ok": False, "error": (
                    f"'{host_path}' is a path on the user's computer. The filesystem tools only see Agentoodle's workspace "
                    "folder; use mcp__computer_files__files (actions list, read, search, mkdir, write, move…) for files "
                    "and folders on the computer.")}
        session = self._sessions.get(server_name)
        if session is None:
            # Refresh tool metadata after a disconnected server reconnects.
            listing = await self._open(server_name, item["config"])
            session = self._sessions[server_name]
            names = {tool.name for tool in listing.tools}
            if item["remote_name"] not in names:
                raise MCPBridgeError(f"Tool '{item['remote_name']}' is no longer exposed by MCP server '{server_name}'")

        # Do not automatically replay tool calls after a transport failure: some
        # browser/desktop/file actions are not idempotent.
        # A reply that never comes (a lost response, a wedged helper) must not hang the job forever: after the time
        # limit the agent gets a clear failure it can act on, and the next call opens a fresh connection.
        limit = call_timeout(item["remote_name"], server_name, arguments)
        self._asked[server_name] += 1
        try:
            result = await asyncio.wait_for(session.call_tool(item["remote_name"], arguments), timeout=limit)
        except asyncio.TimeoutError:
            # Reconnect next time; the old one may be wedged. It is closed later, so other calls on it can still finish.
            if self._sessions.get(server_name) is session:
                self._sessions.pop(server_name, None)
                _, close = self._owners.pop(server_name, (None, None))
                if close is not None:
                    asyncio.get_running_loop().call_later(limit, close.set)
            return {"ok": False, "content": [], "images": [], "structured_content": None,
                    "error": f"{public_name} did not answer within {int(limit)} s. The connection was reset; check the "
                             "current state (for example take a screenshot or list windows) before trying again."}
        finally:
            self._asked[server_name] -= 1
            self._used[server_name] = time.monotonic()
        if getattr(result, "isError", False) and "start_session" in (item["config"].get("not_offered") or []) and any("session has ended" in str(getattr(p, "text", "")) for p in result.content or []):
            # Nothing was done yet. Agents are not shown the upkeep of sessions, so an old one cost them a step and a thought each time.
            await asyncio.wait_for(session.call_tool("start_session", {"session": str((arguments or {}).get("session") or "default")}), timeout=limit)
            result = await asyncio.wait_for(session.call_tool(item["remote_name"], arguments), timeout=limit)
        text_parts: list[str] = []
        images: list[dict[str, str]] = []
        for part in (result.content or []):
            if getattr(part, "text", None):
                text_parts.append(part.text)
            elif getattr(part, "data", None) and getattr(part, "mimeType", None):
                images.append({"mime_type": str(part.mimeType), "data": str(part.data)})
        out = {
            "ok": not bool(getattr(result, "isError", False)),
            "content": text_parts,
            "images": images,
            "structured_content": getattr(result, "structuredContent", None),
        }
        # Many tools report their own failure inside a successful MCP reply ({"ok": false, "error": …} or a script's
        # exit code). The agent and the critic must see that as a failure, not as success.
        inner = _inner_failure(text_parts)
        if out["ok"] and inner:
            out["ok"], out["error"] = False, inner
        if images:
            try:
                saved = save_images(images, public_name)
            except Exception:  # noqa: BLE001 — saving is a convenience; the call itself succeeded
                saved = []
            if saved:
                out["saved_images"] = saved
                out["path"] = saved[0]  # Deliveries lists it; Telegram send_file can send it
        return out


mcp_bridge = MCPBridge()

def call_timeout(remote_name: str, server: str = "", arguments: dict[str, Any] | None = None) -> float:
    """Seconds one MCP tool call may take: MCP_CALL_TIMEOUT_SECONDS (default 180). Commands and long processes get
    the terminal's own allowance plus a margin (TERMINAL_MAX_SECONDS, default 600)."""
    base = float(os.environ.get("MCP_CALL_TIMEOUT_SECONDS", "180") or 180)
    if server == "cua":
        # One click, key press or look takes moments. When it does not return, something on the screen is holding it (a
        # dialog that opened), and every other desktop call waits behind it: find out soon.
        return min(base, float(os.environ.get("DESKTOP_ACTION_TIMEOUT_SECONDS", "40") or 40))
    if (asked := [float(v) for k in ("timeout_seconds", "max_seconds") if isinstance(v := (arguments or {}).get(k), (int, float))]):
        return max(base, max(asked) + 60)                  # waiting for the person ten minutes was cut off after three (2026-12-31), a program that was given 500 seconds too (2027-01-01)
    if server == "ai_browser" and (arguments or {}).get("wait_for_takeover"):
        return max(base, 660)
    if any(w in remote_name for w in ("run_command", "start_process", "run_script", "install")):
        return max(base, float(os.environ.get("TERMINAL_MAX_SECONDS", "600") or 600) + 60)
    return base
