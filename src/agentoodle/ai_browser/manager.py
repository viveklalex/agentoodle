"""Singleton Browser Manager owning the dedicated Google Chrome Stable persistent instance."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agentoodle.ai_browser import page as pages
from agentoodle.ai_browser.audit import ExecutionAuditLog
from agentoodle.ai_browser.config import AIBrowserConfig, get_logger
from agentoodle.ai_browser.sessions import PERSON, ManagedTab, TabRegistry
from agentoodle.ai_browser.telemetry import DownloadRegistry

logger = get_logger("agentoodle.ai_browser.manager")


class ProfileLockError(RuntimeError):
    """Raised when another AI Browser Manager process already owns the persistent Chrome profile."""


class _ProfileFileLock:
    """Cross-OS non-blocking advisory lock protecting the single persistent Chrome profile."""

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self._fh: Any = None

    def acquire(self) -> None:
        if self._fh is not None:
            return
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.lock_path, "a+", encoding="utf-8")
        try:
            if sys.platform == "win32":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fh.seek(0)
            fh.truncate()
            fh.write(json.dumps({"pid": os.getpid(), "started_at": datetime.now(timezone.utc).isoformat()}))
            fh.flush()
            self._fh = fh
        except OSError as exc:
            fh.close()
            raise ProfileLockError(
                f"AI Browser profile is already owned by another running process ({self.lock_path}). "
                "Connect to the existing AI Browser Manager instead of launching a second Chrome instance."
            ) from exc

    def release(self) -> None:
        fh = self._fh
        self._fh = None
        if fh is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            try:
                fh.close()
            except OSError:
                pass


class BrowserManager:
    """Single owner of one visible, persistent Google Chrome Stable context (Windows, macOS, Linux)."""

    def __init__(self, config: AIBrowserConfig | None = None) -> None:
        self.config = config or AIBrowserConfig()
        self.tabs = TabRegistry(network_buffer_size=self.config.network_buffer_size)
        self.downloads = DownloadRegistry(self.config.download_dir)
        self.audit = ExecutionAuditLog()
        self.recent_dialogs: list[dict[str, Any]] = []
        self._active_jobs: set[str] = set()
        self._visited_by_job: dict[str, dict[str, set[str]]] = {}
        self._user_hold: dict[str, Any] | None = None
        self._waiters: list[asyncio.Event] = []            # jobs that wait until the person is done, each with a tab of its own
        self._lock = asyncio.Lock()
        self._profile_lock = _ProfileFileLock(self.config.lock_file)
        self._pw: Any = None
        self._context: Any = None
        self._started_at: float | None = None
        self._restart_count: int = 0
        self._last_error: str = ""
        self._shutting_down: bool = False
        self._behind: set[asyncio.Task[Any]] = set()

    @property
    def is_running(self) -> bool:
        if self._context is None:
            return False
        try:
            # Calling .pages succeeds while the Playwright browser context is alive.
            _ = self._context.pages
            return True
        except Exception:
            return False

    def _attach_page_listeners(self, tab: ManagedTab) -> None:
        if tab.listeners_attached:
            return
        page = tab.page
        pages.watch(page)

        def _on_request(req: Any) -> None:
            try:
                tab.telemetry.record_request(req)
            except Exception:
                pass

        def _on_response(resp: Any) -> None:
            try:
                tab.telemetry.record_response(resp)
            except Exception:
                pass

        def _on_console(said: Any) -> None:
            at = getattr(said, "location", None) or {}
            tab.telemetry.record_message(str(said.type), str(said.text), f"{at.get('url')}:{int(at.get('lineNumber') or 0) + 1}" if at.get("url") else "")

        def _on_failed(req: Any) -> None:
            tab.telemetry.record_message("not loaded", str(req.failure or ""), str(req.url))

        def _on_download(dl: Any) -> None:
            entry = self.downloads.register(getattr(dl, "suggested_filename", "download"), getattr(dl, "url", ""))
            tab.downloads.append(entry)
            logger.info("download_started", extra={"ai_browser_data": {"download_id": entry["download_id"], "filename": entry["filename"]}})

            async def _save() -> None:
                try:
                    await dl.save_as(entry["path"])
                    self.downloads.mark_complete(entry)
                    logger.info("download_completed", extra={"ai_browser_data": {"download_id": entry["download_id"], "path": entry["path"]}})
                except Exception as exc:  # noqa: BLE001
                    self.downloads.mark_failed(entry, str(exc))
                    logger.warning("download_failed", extra={"ai_browser_data": {"download_id": entry["download_id"], "error": str(exc)[:200]}})

            try:
                asyncio.get_running_loop().create_task(_save())
            except RuntimeError:
                pass

        def _on_dialog(dialog: Any) -> None:
            kind, said = str(getattr(dialog, "type", "") or "").lower(), str(getattr(dialog, "message", "") or "")
            info = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "tab_id": tab.tab_id, "type": kind, "message": said[:200]}
            self.recent_dialogs.append(info)
            if len(self.recent_dialogs) > 30:
                self.recent_dialogs.pop(0)
            logger.info("dialog_detected", extra={"ai_browser_data": info})
            if tab.owner_agent_id == "user":               # the person has the tab: they answer in the window
                return
            if kind in {"alert", "beforeunload"}:          # nothing to decide: a notice is closed and told with the step, and a page the job leaves is left
                if kind == "alert":
                    tab.said.append(said)
                asyncio.get_running_loop().create_task(dialog.accept())
                return
            # The page stands still until this is answered. Left alone, every later step hung on it for minutes (2026-12-31).
            tab.question = {"type": kind, "message": said, **({"suggested_text": dialog.default_value} if kind == "prompt" else {})}
            tab.answer_to = dialog

        def _on_close(*_: Any) -> None:
            self.tabs.remove(tab.tab_id)
            self._save_tabs_snapshot()

        try:
            page.on("request", _on_request)
            page.on("response", _on_response)
            page.on("console", _on_console)
            page.on("pageerror", lambda error: tab.telemetry.record_message("page error", str(error)))
            page.on("requestfailed", _on_failed)
            page.on("download", _on_download)
            page.on("dialog", _on_dialog)
            page.on("close", _on_close)
            tab.listeners_attached = True
        except Exception:
            pass

    def _save_tabs_snapshot(self) -> None:
        """Persist open HTTP(S) tab URLs so a crash/restart restores the user's tabs."""
        try:
            self.config.state_dir.mkdir(parents=True, exist_ok=True)
            urls = [
                url for t in self.tabs.all()
                if (url := t.coming or str(t.meta()["url"] or "")).startswith(("http://", "https://"))
            ]
            tmp = self.config.tabs_file.with_suffix(".tmp")
            tmp.write_text(json.dumps({"urls": urls, "saved_at": datetime.now(timezone.utc).isoformat()}, indent=2), encoding="utf-8")
            tmp.replace(self.config.tabs_file)
        except OSError:
            pass

    def _load_saved_tabs(self) -> list[str]:
        try:
            data = json.loads(self.config.tabs_file.read_text(encoding="utf-8"))
            urls = data.get("urls") if isinstance(data, dict) else []
            return [str(u) for u in urls if isinstance(u, str) and u.startswith(("http://", "https://"))][:20]
        except (OSError, ValueError):
            return []

    def _on_context_close(self, *_: Any) -> None:
        if not self._shutting_down:
            logger.warning("browser_context_closed_unexpectedly", extra={"ai_browser_data": {"profile_dir": str(self.config.profile_dir)}})
        self._context = None

    async def ensure_started(self, *, restore_tabs: bool = True) -> dict[str, Any]:
        """Start (or reuse) the single persistent Google Chrome Stable browser instance."""
        async with self._lock:
            if self.is_running:
                self.sync_tabs()
                return {"ok": True, "reused": True, **self.health()}

            self.config.ensure_dirs()
            self._profile_lock.acquire()
            self._shutting_down = False
            try:
                from playwright.async_api import async_playwright

                if self._pw is None:
                    self._pw = await async_playwright().start()

                context = await self._pw.chromium.launch_persistent_context(
                    user_data_dir=str(self.config.profile_dir),
                    channel="chrome",
                    headless=False,
                    no_viewport=True,
                    accept_downloads=True,
                    downloads_path=str(self.config.download_dir),
                    args=["--no-first-run", "--no-default-browser-check"],
                )
                context.set_default_timeout(self.config.action_timeout_ms)
                context.set_default_navigation_timeout(self.config.nav_timeout_ms)
                context.on("close", self._on_context_close)
                context.on("page", lambda p: self._on_new_page(p))

                self._context = context
                if self._started_at is not None:
                    self._restart_count += 1
                self._started_at = time.monotonic()
                self._last_error = ""

                # Sync initial pages Chrome opened.
                for p in list(context.pages):
                    tab = self.tabs.register(p, owner_agent_id="shared")
                    self._attach_page_listeners(tab)

                # Restore saved tabs only if Chrome started with a single blank page.
                if restore_tabs:
                    saved = self._load_saved_tabs()
                    current_urls = [str(p.url or "") for p in context.pages if not p.is_closed()]
                    only_blank = len(current_urls) <= 1 and all(u in {"", "about:blank", "chrome://newtab/"} for u in current_urls)
                    if saved and only_blank:
                        first_page = context.pages[0] if context.pages else await context.new_page()
                        async def bring_back(pg: Any, url: str, into: ManagedTab) -> None:
                            try:
                                await pages.goto(pg, url, wait_until="commit", timeout=self.config.nav_timeout_ms)
                            except Exception as exc:  # noqa: BLE001
                                logger.warning("tab_restore_failed", extra={"ai_browser_data": {"url": url, "error": str(exc)[:200]}})
                            finally:
                                into.coming = ""

                        for idx, url in enumerate(saved):          # all at once and beside the work: one after the other they held up the first step
                            pg = first_page if idx == 0 else await context.new_page()
                            self._attach_page_listeners(tab := self.tabs.register(pg, owner_agent_id="shared"))
                            tab.coming = url
                            self._behind.add(back := asyncio.create_task(bring_back(pg, url, tab)))
                            back.add_done_callback(self._behind.discard)
                        self._save_tabs_snapshot()

                logger.info(
                    "browser_started",
                    extra={"ai_browser_data": {"channel": "chrome", "profile_dir": str(self.config.profile_dir), "tabs": len(self.tabs.list_tabs())}},
                )
                return {"ok": True, "reused": False, **self.health()}
            except Exception as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
                self._context = None
                self._profile_lock.release()
                logger.error("browser_start_failed", extra={"ai_browser_data": {"error": self._last_error}})
                raise

    def _on_new_page(self, page: Any) -> None:
        tab = self.tabs.register(page, owner_agent_id="shared")
        self._attach_page_listeners(tab)
        self._save_tabs_snapshot()

    def sync_tabs(self) -> None:
        if self._context is None:
            return
        try:
            self.tabs.sync_pages(list(self._context.pages))
            for t in list(self.tabs._tabs.values()):
                self._attach_page_listeners(t)
        except Exception:
            pass

    @property
    def context(self) -> Any:
        return self._context

    def save_tabs(self) -> None:
        self._save_tabs_snapshot()

    def acquire_job(self, job_id: str) -> dict[str, Any]:
        """Register an active job lease so Chrome stays open until every job finishes."""
        jid = str(job_id or "").strip()
        if jid:
            self._active_jobs.add(jid)
            logger.info("browser_job_acquired", extra={"ai_browser_data": {"job_id": jid, "active_jobs": len(self._active_jobs)}})
        return {"ok": True, "job_id": jid, "active_jobs_count": len(self._active_jobs), "active_jobs": sorted(self._active_jobs)}

    async def handover_to_user(
        self,
        reason: str,
        *,
        tab_id: str = "",
        waiting_agent_id: str = "",
        wait_for_takeover: bool = False,
        timeout_seconds: int = 600,
    ) -> dict[str, Any]:
        """Keep Chrome open and bring the tab to front so the user can handle login, signup, OTP, or CAPTCHA manually.

        When ``wait_for_takeover=True``, pauses until the user clicks "Done — Agent Take Over" in Chat or Observability,
        then restores tab ownership to ``waiting_agent_id`` and returns ``resumed=True`` with the live URL/title.
        """
        await self.ensure_started()
        self.sync_tabs()
        target_tab = self.tabs.get(tab_id) if tab_id else self.tabs.at_hand(waiting_agent_id)
        if target_tab is None:
            return {"ok": False, "error": "There is no such tab to hand over: open the page first, then hand it over."}
        url = ""
        tid = ""
        if target_tab is not None:
            tid = target_tab.tab_id
            target_tab.held_for = waiting_agent_id if wait_for_takeover else ""
            target_tab.owner_agent_id = "user"
            try:
                url = str(target_tab.page.url or "")
                await target_tab.page.bring_to_front()
            except Exception:
                pass
        ev = asyncio.Event() if wait_for_takeover else None
        if ev is not None:
            self._waiters.append(ev)
        self._user_hold = {
            "reason": str(reason or "Manual user input needed").strip()[:240],
            "tab_id": tid,
            "url": url,
            "waiting_agent_id": str(waiting_agent_id or ""),
            "mode": "wait" if wait_for_takeover else "keep_open",
            "since": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        logger.info("browser_handed_over_to_user", extra={"ai_browser_data": self._user_hold})
        if not wait_for_takeover or ev is None:
            return {"ok": True, "user_hold": dict(self._user_hold), "browser_kept_open": True}

        try:
            await asyncio.wait_for(ev.wait(), timeout=max(5, int(timeout_seconds or 600)))
        except asyncio.TimeoutError:
            self._waiters.remove(ev)
            return {
                "note": "The person is not done yet. The tab stays open for them; go on with something else, or hand it over again to wait on.",
                "ok": True,
                "resumed": False,
                "timed_out": True,
                "browser_kept_open": True,
                "user_hold": dict(self._user_hold) if self._user_hold else None,
            }
        # User clicked "Done — Agent Take Over": return live page info on the same logged-in tab.
        live_url, live_title = url, ""
        resumed_tab = self.tabs.get(tid) if tid else self.tabs.get("")
        if resumed_tab is not None:
            try:
                live_url = str(resumed_tab.page.url or url)
                live_title = await resumed_tab.page.title()
            except Exception:
                pass
        return {
            "ok": True,
            "resumed": True,
            "tab_id": tid,
            "url": live_url,
            "title": live_title,
            "user_hold": None,
            "browser_kept_open": self.is_running,
        }

    async def release_user_hold(self, *, close_when_idle: bool = True) -> dict[str, Any]:
        """Clear manual user hold (optionally waking a waiting agent without closing Chrome)."""
        prev = self._user_hold
        self._user_hold = None
        for tab in list(self.tabs._tabs.values()):
            if tab.owner_agent_id == "user":
                tab.owner_agent_id = (tab.held_for if not close_when_idle else "") or "shared"
                tab.held_for = ""
        ev, self._waiters = bool(self._waiters), self._wake()
        closed = False
        if close_when_idle and not self._active_jobs and self.is_running:
            await self.shutdown(save_tabs=False)
            closed = True
        logger.info(
            "browser_user_hold_released",
            extra={"ai_browser_data": {"had_hold": prev is not None, "browser_closed": closed, "resumed_agent": ev and not close_when_idle}},
        )
        return {
            "ok": True,
            "released": prev is not None,
            "resumed_agent": ev and not close_when_idle,
            "browser_closed": closed,
            "remaining_jobs": len(self._active_jobs),
        }

    def _wake(self) -> list[asyncio.Event]:
        for ev in self._waiters:
            ev.set()
        return []

    def clear_job_ledger(self, job_id: str) -> None:
        jid = str(job_id or "").strip()
        if jid:
            self._visited_by_job.pop(jid, None)

    def record_url(self, job_id: str, url: str, *, read: bool = False) -> dict[str, bool]:
        """Track task-scoped visited/read URLs and report whether this URL was already seen in this task."""
        jid = str(job_id or "").strip()
        norm = str(url or "").rstrip("/#")                 # what stands after # is a page of its own in many apps
        if not jid or not norm or norm.startswith("about:"):
            return {"already_visited": False, "already_read": False}
        bucket = self._visited_by_job.setdefault(jid, {"visited": set(), "read": set()})
        already_visited = norm in bucket["visited"]
        already_read = norm in bucket["read"]
        bucket["visited"].add(norm)
        if read:
            bucket["read"].add(norm)
        return {"already_visited": already_visited, "already_read": already_read}

    async def release_job(self, job_id: str, *, close_when_idle: bool = True) -> dict[str, Any]:
        """Release a job lease; close Chrome ONLY after every active job finishes AND no user hold is active."""
        jid = str(job_id or "").strip()
        if jid:
            self._active_jobs.discard(jid)
            self.clear_job_ledger(jid)
            # Clean up any tab explicitly owned by this lease ID (never touches 'user'-held tabs!).
            if self.is_running:
                for tab_meta in list(self.tabs.list_tabs()):
                    if tab_meta.get("owner_agent_id") == jid:
                        try:
                            tab = self.tabs.get(tab_meta["tab_id"])
                            if tab is not None:
                                if tab.question is not None:           # a page that still asks something does not close
                                    await tab.answer_to.dismiss()
                                    tab.question = None
                                await asyncio.wait_for(tab.page.close(), timeout=5)
                                self.tabs.remove(tab.tab_id)
                        except Exception:
                            pass
        remaining = len(self._active_jobs)
        # A page that was opened for the person stays: the end of some other job closed it under their hands before (2026-12-31).
        theirs = self.is_running and any(t["owner_agent_id"] == PERSON for t in self.tabs.list_tabs())
        if remaining > 0 or self._user_hold is not None or theirs:
            logger.info(
                "browser_job_released_kept_open",
                extra={"ai_browser_data": {"job_id": jid, "remaining_jobs": remaining, "user_hold": bool(self._user_hold)}},
            )
            return {
                "ok": True,
                "job_id": jid,
                "browser_closed": False,
                "remaining_jobs": remaining,
                "user_hold": dict(self._user_hold) if self._user_hold else None,
                "active_jobs": sorted(self._active_jobs),
            }
        closed = False
        if close_when_idle and self.is_running:
            await self.shutdown(save_tabs=False)
            closed = True
            logger.info("browser_auto_closed_after_last_job", extra={"ai_browser_data": {"job_id": jid}})
        return {
            "ok": True,
            "job_id": jid,
            "browser_closed": closed,
            "remaining_jobs": 0,
            "user_hold": None,
            "active_jobs": [],
        }

    def health(self) -> dict[str, Any]:
        running = self.is_running
        uptime = round(time.monotonic() - self._started_at, 1) if (running and self._started_at is not None) else 0.0
        return {
            "running": running,
            "channel": self.config.channel,
            "headless": self.config.headless,
            "profile_dir": str(self.config.profile_dir),
            "download_dir": str(self.config.download_dir),
            "tabs_count": len(self.tabs.list_tabs()) if running else 0,
            "active_tab_id": self.tabs.active_tab_id if running else "",
            "active_jobs_count": len(self._active_jobs),
            "active_jobs": sorted(self._active_jobs),
            "user_hold": dict(self._user_hold) if self._user_hold else None,
            "uptime_seconds": uptime,
            "restart_count": self._restart_count,
            "last_error": self._last_error,
            "pid": os.getpid(),
            "platform": sys.platform,
        }

    def monitor(self, *, recent_limit: int = 40) -> dict[str, Any]:
        """Full payload for the Observability Browser Monitoring panel."""
        return {
            "health": self.health(),
            "tabs": self.tabs.list_tabs() if self.is_running else [],
            "downloads": self.downloads.list_downloads(limit=20),
            "dialogs": list(self.recent_dialogs[-10:]),
            "execution": self.audit.summary(recent_limit=recent_limit),
        }

    async def restart(self) -> dict[str, Any]:
        """Safely restart Chrome while preserving the persistent profile and restoring saved tabs."""
        self._save_tabs_snapshot()
        await self.shutdown(save_tabs=False)
        return await self.ensure_started(restore_tabs=True)

    async def shutdown(self, *, save_tabs: bool = True) -> dict[str, Any]:
        """Gracefully shut down Chrome Stable (only called by Browser Manager, never per task)."""
        async with self._lock:
            self._shutting_down = True
            self._user_hold = None
            self._waiters = self._wake()
            if save_tabs and self.is_running:
                self._save_tabs_snapshot()
            ctx, self._context = self._context, None
            if ctx is not None:
                try:
                    await ctx.close()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("browser_close_warning", extra={"ai_browser_data": {"error": str(exc)[:200]}})
            pw, self._pw = self._pw, None
            if pw is not None:
                try:
                    await pw.stop()
                except Exception:
                    pass
            self._profile_lock.release()
            logger.info("browser_shutdown_complete", extra={"ai_browser_data": {"profile_dir": str(self.config.profile_dir)}})
            return {"ok": True, "running": False}


_GLOBAL_MANAGER: BrowserManager | None = None


def get_browser_manager() -> BrowserManager:
    global _GLOBAL_MANAGER
    if _GLOBAL_MANAGER is None:
        _GLOBAL_MANAGER = BrowserManager()
    return _GLOBAL_MANAGER
