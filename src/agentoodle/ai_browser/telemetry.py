"""Per-tab network request/response ring buffers and download tracking (secrets redacted)."""
from __future__ import annotations

import itertools
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agentoodle.ai_browser.security import redact_headers


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass
class TabTelemetry:
    """Bounded per-tab log of network requests and responses."""

    max_entries: int = 300
    messages: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=300))      # what the page wrote to its console, its errors, and what did not load
    requests: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=300))
    responses: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=300))
    _by_req_id: dict[str, dict[str, Any]] = field(default_factory=dict)
    _by_resp_id: dict[str, dict[str, Any]] = field(default_factory=dict)
    _seq: Any = field(default_factory=lambda: itertools.count(1))

    def __post_init__(self) -> None:
        self.messages = deque(maxlen=self.max_entries)
        self.requests = deque(maxlen=self.max_entries)
        self.responses = deque(maxlen=self.max_entries)

    def record_message(self, kind: str, text: str, where: str = "") -> None:
        self.messages.append({"ts": _now_iso(), "type": kind, "text": text, **({"where": where} if where else {})})

    def record_request(self, req: Any) -> dict[str, Any]:
        rid = f"req_{next(self._seq)}"
        headers: dict[str, Any] = {}
        try:
            headers = dict(req.headers or {})
        except Exception:
            pass
        entry = {
            "request_id": rid,
            "ts": _now_iso(),
            "method": str(getattr(req, "method", "") or ""),
            "url": str(getattr(req, "url", "") or ""),
            "resource_type": str(getattr(req, "resource_type", "") or ""),
            "headers": redact_headers(headers),
        }
        self.requests.append(entry)
        self._by_req_id[rid] = entry
        if len(self._by_req_id) > self.max_entries * 2:
            oldest = next(iter(self._by_req_id))
            self._by_req_id.pop(oldest, None)
        return entry

    def record_response(self, resp: Any) -> dict[str, Any]:
        rid = f"resp_{next(self._seq)}"
        headers: dict[str, Any] = {}
        try:
            headers = dict(resp.headers or {})
        except Exception:
            pass
        entry = {
            "response_id": rid,
            "ts": _now_iso(),
            "status": int(getattr(resp, "status", 0) or 0),
            "status_text": str(getattr(resp, "status_text", "") or ""),
            "url": str(getattr(resp, "url", "") or ""),
            "headers": redact_headers(headers),
        }
        self.responses.append(entry)
        self._by_resp_id[rid] = entry
        if len(self._by_resp_id) > self.max_entries * 2:
            oldest = next(iter(self._by_resp_id))
            self._by_resp_id.pop(oldest, None)
        return entry

    def list_requests(self, *, url_contains: str = "", limit: int = 50) -> list[dict[str, Any]]:
        q = (url_contains or "").strip().lower()
        items = list(self.requests)
        if q:
            items = [r for r in items if q in r["url"].lower()]
        return [
            {k: r[k] for k in ("request_id", "ts", "method", "url", "resource_type")}
            for r in items[-max(1, min(limit, self.max_entries)):]
        ]

    def list_responses(self, *, url_contains: str = "", status: int | None = None, limit: int = 50) -> list[dict[str, Any]]:
        q = (url_contains or "").strip().lower()
        items = list(self.responses)
        if q:
            items = [r for r in items if q in r["url"].lower()]
        if status is not None:
            items = [r for r in items if r["status"] == status]
        return [
            {k: r[k] for k in ("response_id", "ts", "status", "status_text", "url")}
            for r in items[-max(1, min(limit, self.max_entries)):]
        ]

    def get_request(self, request_id: str) -> dict[str, Any] | None:
        return self._by_req_id.get(str(request_id or "").strip())

    def get_response(self, response_id: str) -> dict[str, Any] | None:
        return self._by_resp_id.get(str(response_id or "").strip())


class DownloadRegistry:
    """Tracks browser downloads inside the configured AI Browser download directory."""

    def __init__(self, download_dir: Path, max_entries: int = 200) -> None:
        self.download_dir = download_dir
        self._items: deque[dict[str, Any]] = deque(maxlen=max_entries)
        self._seq = itertools.count(1)

    def register(self, suggested_filename: str, url: str = "") -> dict[str, Any]:
        did = f"dl_{next(self._seq)}"
        safe_name = Path(suggested_filename or "download").name
        target = self.download_dir / safe_name
        # Avoid clobbering an existing file with the same name.
        if target.exists():
            stem, suf = target.stem, target.suffix
            idx = 1
            while (self.download_dir / f"{stem} ({idx}){suf}").exists():
                idx += 1
            target = self.download_dir / f"{stem} ({idx}){suf}"
        entry = {
            "download_id": did,
            "filename": target.name,
            "path": str(target),
            "url": str(url or ""),
            "status": "in_progress",
            "started_at": _now_iso(),
            "completed_at": None,
            "error": None,
        }
        self._items.append(entry)
        return entry

    def mark_complete(self, entry: dict[str, Any]) -> None:
        entry["status"] = "completed"
        entry["completed_at"] = _now_iso()
        try:
            entry["size_bytes"] = Path(entry["path"]).stat().st_size
        except OSError:
            pass

    def mark_failed(self, entry: dict[str, Any], error: str) -> None:
        entry["status"] = "failed"
        entry["completed_at"] = _now_iso()
        entry["error"] = error[:300]

    def list_downloads(self, *, limit: int = 50) -> list[dict[str, Any]]:
        return list(self._items)[-max(1, min(limit, 200)):]
