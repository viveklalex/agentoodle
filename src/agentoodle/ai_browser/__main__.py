"""CLI entry point for the dedicated AI Browser MCP server."""
from __future__ import annotations

import argparse
import asyncio

from agentoodle.ai_browser.manager import get_browser_manager
from agentoodle.ai_browser.server import build_server


async def _launch_only() -> None:
    mgr = get_browser_manager()
    status = await mgr.ensure_started()
    print(f"AI Browser running (Chrome Stable): profile={status['profile_dir']} tabs={status['tabs_count']}")
    try:
        while mgr.is_running:
            await asyncio.sleep(1.0)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await mgr.shutdown()


def main() -> None:
    parser = argparse.ArgumentParser(description="Agentoodle dedicated AI Browser (Google Chrome Stable + Playwright + MCP)")
    parser.add_argument("--launch", action="store_true", help="Launch the visible persistent Chrome AI Browser window and keep it open")
    args = parser.parse_args()
    if args.launch:
        asyncio.run(_launch_only())
        return
    from agentoodle.mcp_servers import own_input

    own_input.keep()
    build_server().run()


if __name__ == "__main__":
    main()
