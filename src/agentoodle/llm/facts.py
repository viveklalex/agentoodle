"""Exact facts a model cannot know by itself: the time anywhere, and what this platform has. The one who answers looks them up.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, available_timezones

from agentoodle.whereabouts import zone


def local_now(tz_name: str | None) -> datetime:
    """The owner's time. Without a zone: where their device is, not that of the container, whose UTC put "yesterday" on the wrong day."""
    try:
        return datetime.now(ZoneInfo(tz_name or zone()))
    except Exception:  # noqa: BLE001 — unknown zone name: fall back to this computer's zone
        return datetime.now().astimezone()


def clock_line(tz_name: str | None) -> str:
    now = local_now(tz_name)
    offset = f"{now:%z}"
    return f"{now:%A, %d %B %Y, %H:%M} ({now.tzinfo}, UTC{offset[:3]}:{offset[3:]})"


def time_in(zone: str) -> str:
    now = local_now(zone)
    offset = f"{now:%z}"
    return f"{now:%H:%M} ({now:%I:%M %p}) on {now:%A, %d %B %Y}, {zone} (UTC{offset[:3]}:{offset[3:]})"


def is_zone(name: Any) -> bool:
    return str(name or "") in available_timezones()


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2}


def in_catalog(name: str, db: Any) -> str:
    """Whether a named app or plugin is in the catalog, installed and connected."""
    from sqlalchemy import select

    from agentoodle.integrations.mcp_bridge import mcp_bridge
    from agentoodle.models import PluginInstall
    from agentoodle.plugins.catalog import CATALOG

    asked = _words(name)
    hits = []
    for entry in CATALOG:
        names = _words(" ".join(str(entry.get(k) or "") for k in ("id", "name", "title")))
        if asked & names:
            hits.append(entry)
    try:
        from agentoodle.capabilities.registry import search as catalog_search

        hits += [c for c in catalog_search(" ".join(asked)) if c["id"] not in {h.get("id") for h in hits}][:3]
    except Exception:  # noqa: BLE001 — the capability catalog is optional here
        pass
    if not hits:
        return f"“{name}” is not in the catalog of plugins and capabilities, and nothing with that name is connected."
    installed = {p.catalog_id or p.name: p for p in db.scalars(select(PluginInstall))}
    running = set(mcp_bridge.servers) - set(mcp_bridge.disabled_servers)
    lines = []
    for entry in hits[:5]:
        title = entry.get("title") or entry.get("name") or entry["id"]
        if entry.get("placeholder"):
            lines.append(f"- **{title}**: listed in the catalog but not built yet (planned).")
            continue
        install = installed.get(entry["id"])
        if entry.get("kind") in {"package", "application", "model", "environment"}:
            lines.append(f"- **{title}**: {entry.get('summary', '')} — in the capability catalog; it is installed when a "
                         "job needs it (you approve the install).")
        elif install and (entry.get("name") in running or install.name in running):
            lines.append(f"- **{title}**: installed and connected — agents can use it now.")
        elif install:
            lines.append(f"- **{title}**: installed but not connected (switched off or failing) — see MCP & tools → Installed.")
        else:
            needs = " It needs your account/API key, which you enter when installing." if entry.get("secrets") else ""
            lines.append(f"- **{title}** ({entry.get('publisher', 'catalog')}): available in the catalog, not installed yet. "
                         f"Install it from **MCP & tools → Catalog**.{needs}")
    return "\n".join(lines)
