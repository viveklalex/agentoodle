"""Configuration, cross-OS profile paths, and structured JSON logging for AI Browser."""
from __future__ import annotations

import json
import logging
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


# What people call a browser. A web address goes to the one browser of the platform, whichever of these names stands beside it.
BROWSER_NAMES = frozenset({"", "browser", "web browser", "edge", "msedge", "microsoft edge", "chrome", "google chrome", "chromium", "firefox", "mozilla firefox", "safari", "webkit",
                           "brave", "brave browser", "opera", "opera browser", "opera gx", "vivaldi"})


def default_profile_dir() -> Path:
    """Dedicated persistent Chrome Stable profile path (never the user's personal profile)."""
    env_override = (os.environ.get("AI_BROWSER_PROFILE_DIR") or "").strip()
    if env_override:
        return Path(os.path.expandvars(os.path.expanduser(env_override)))
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "Agentoodle" / "AIBrowser" / "ChromeProfile"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Agentoodle" / "AIBrowser" / "ChromeProfile"
    xdg = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(xdg) / "agentoodle" / "ai-browser" / "chrome-profile"


def default_download_dir() -> Path:
    env_override = (os.environ.get("AI_BROWSER_DOWNLOAD_DIR") or "").strip()
    if env_override:
        return Path(os.path.expandvars(os.path.expanduser(env_override)))
    return Path.home() / "Downloads" / "AgentoodleAIBrowser"


def default_workspace_dir() -> Path:
    """Shared host/container workspace directory so Python sandbox can read AI Browser data_path files directly."""
    for key in ("AI_BROWSER_WORKSPACE_DIR", "DESKTOP_HOST_WORKSPACE", "WORKSPACE_DIR"):
        val = (os.environ.get(key) or "").strip()
        if val:
            return Path(os.path.expandvars(os.path.expanduser(val)))
    return Path(__file__).resolve().parents[3] / "workspace"


def default_state_dir(profile_dir: Path) -> Path:
    """Metadata/lock/tabs directory beside the Chrome profile (never inside Chrome's own User Data dir)."""
    return profile_dir.parent / "state"


class StructuredJsonFormatter(logging.Formatter):
    """Structured JSON log formatter required for AI Browser observability."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
        }
        extra = getattr(record, "ai_browser_data", None)
        if isinstance(extra, dict):
            payload.update(extra)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def get_logger(name: str = "agentoodle.ai_browser") -> logging.Logger:
    logger = logging.getLogger(name)
    if not getattr(logger, "_ai_browser_configured", False):
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(StructuredJsonFormatter())
        logger.addHandler(handler)
        logger.setLevel(getattr(logging, (os.environ.get("AI_BROWSER_LOG_LEVEL") or "INFO").upper(), logging.INFO))
        logger.propagate = False
        logger._ai_browser_configured = True  # type: ignore[attr-defined]
    return logger


@dataclass(frozen=True)
class AIBrowserConfig:
    """Immutable configuration sourced strictly from environment variables."""

    profile_dir: Path = field(default_factory=default_profile_dir)
    download_dir: Path = field(default_factory=default_download_dir)
    workspace_dir: Path = field(default_factory=default_workspace_dir)
    action_timeout_ms: int = field(default_factory=lambda: max(1000, int(os.environ.get("AI_BROWSER_TIMEOUT_MS") or "15000")))
    nav_timeout_ms: int = field(default_factory=lambda: max(3000, int(os.environ.get("AI_BROWSER_NAV_TIMEOUT_MS") or "30000")))
    network_buffer_size: int = field(default_factory=lambda: max(50, int(os.environ.get("AI_BROWSER_NETWORK_BUFFER") or "300")))
    max_text_chars: int = field(default_factory=lambda: max(1000, int(os.environ.get("AI_BROWSER_MAX_TEXT_CHARS") or "25000")))
    channel: str = "chrome"  # Google Chrome Stable only (per product spec)
    headless: bool = False  # Headful visible browser only (per product spec)

    @property
    def state_dir(self) -> Path:
        return default_state_dir(self.profile_dir)

    @property
    def lock_file(self) -> Path:
        return self.state_dir / "browser.lock"

    @property
    def tabs_file(self) -> Path:
        return self.state_dir / "tabs.json"

    @property
    def screenshot_dir(self) -> Path:
        return self.state_dir / "screenshots"

    @property
    def data_dir(self) -> Path:
        """Shared workspace subfolder for full untruncated browser extraction files (host <-> Docker)."""
        return self.workspace_dir / "_browser_data"

    def ensure_dirs(self) -> None:
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self.download_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.screenshot_dir.mkdir(parents=True, exist_ok=True)
        self.data_dir.mkdir(parents=True, exist_ok=True)
