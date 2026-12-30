"""Dedicated cross-platform AI Browser (Google Chrome Stable + Async Playwright + MCP)."""
from agentoodle.ai_browser.config import AIBrowserConfig, default_download_dir, default_profile_dir
from agentoodle.ai_browser.manager import BrowserManager, get_browser_manager

__all__ = [
    "AIBrowserConfig",
    "BrowserManager",
    "default_download_dir",
    "default_profile_dir",
    "get_browser_manager",
]
