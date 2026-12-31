"""Multi-agent tab ownership registry and concurrency locks."""
from __future__ import annotations

import asyncio
import itertools
from dataclasses import dataclass, field
from typing import Any

from agentoodle.ai_browser.telemetry import TabTelemetry


# Whose tabs anybody may go on with: nobody's, and the pages opened for the person by open_app (a job was refused the page it had just opened itself, 2026-12-27).
PERSON = "open_app"
FREE = {"", "shared", PERSON}
EMPTY = {"", "about:blank", "chrome://newtab/", "chrome://new-tab-page/"}


class TabAccessDenied(PermissionError):
    """Raised when an agent attempts to mutate or close a tab owned by another agent."""


@dataclass
class ManagedTab:
    """One Playwright Page tracked with explicit ownership and serialization lock."""

    tab_id: str
    page: Any
    owner_agent_id: str = "shared"
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    telemetry: TabTelemetry = field(default_factory=TabTelemetry)
    listeners_attached: bool = False
    refs: int = 0                                          # the last handle given to an element in this tab; none is given twice
    downloads: list[dict[str, Any]] = field(default_factory=list)
    said: list[str] = field(default_factory=list)          # notices the page put up since the last step
    question: dict[str, Any] | None = None                 # a yes-or-no question of the page that waits
    answer_to: Any = None                                  # the dialog behind it
    waiting: asyncio.Task[Any] | None = None               # the step that made it ask, and stands still with it
    cdp: Any = None                                        # holds the size a page is shown in, when it is not that of its window
    filled: dict[str, Any] = field(default_factory=dict)   # what was filled in and not sent yet: the field, and what was put into it
    coming: str = ""                                       # the address that is being brought back into it after a start
    held_for: str = ""                                     # who had the tab before it was handed to the person

    def is_closed(self) -> bool:
        try:
            return bool(self.page.is_closed())
        except Exception:
            return True

    def is_empty(self) -> bool:
        """Nothing is on it, and nothing on its way: a tab of the person that was just being brought back looked empty, a job took it, and both pages failed (2026-12-31)."""
        return not self.coming and self.meta()["url"] in EMPTY

    def can_mutate(self, agent_id: str) -> bool:
        actor = (agent_id or "shared").strip()
        if self.owner_agent_id in FREE:
            return True
        return actor == self.owner_agent_id

    def meta(self, *, active_tab_id: str = "") -> dict[str, Any]:
        url = ""
        try:
            url = str(self.page.url or "")
        except Exception:
            pass
        return {
            "tab_id": self.tab_id,
            "url": url,
            "owner_agent_id": self.owner_agent_id,
            "active": self.tab_id == active_tab_id,
        }


class TabRegistry:
    """Tracks tabs across multiple agents sharing one persistent Chrome Stable instance."""

    def __init__(self, *, network_buffer_size: int = 300) -> None:
        self._network_buffer_size = network_buffer_size
        self._tabs: dict[str, ManagedTab] = {}
        self._by_page_id: dict[int, str] = {}
        self._active_tab_id: str = ""
        self._agent_active_tab: dict[str, str] = {}
        self._seq = itertools.count(1)

    @property
    def active_tab_id(self) -> str:
        return self._active_tab_id

    def register(self, page: Any, *, owner_agent_id: str = "shared", make_active: bool = False) -> ManagedTab:
        pid = id(page)
        existing_id = self._by_page_id.get(pid)
        if existing_id and existing_id in self._tabs:
            tab = self._tabs[existing_id]
            actor = (owner_agent_id or "shared").strip() or "shared"
            if actor != "shared" and tab.owner_agent_id in FREE:
                tab.owner_agent_id = actor
            if make_active:
                self._set_active(tab.tab_id, actor)
            return tab
        tab_id = f"tab_{next(self._seq)}"
        owner = (owner_agent_id or "shared").strip() or "shared"
        tab = ManagedTab(
            tab_id=tab_id,
            page=page,
            owner_agent_id=owner,
            telemetry=TabTelemetry(max_entries=self._network_buffer_size),
        )
        self._tabs[tab_id] = tab
        self._by_page_id[pid] = tab_id
        if make_active or not self._active_tab_id:
            self._set_active(tab_id, owner)
        return tab

    def _set_active(self, tab_id: str, agent_id: str = "") -> None:
        self._active_tab_id = tab_id
        actor = (agent_id or "shared").strip()
        if actor and actor != "shared":
            self._agent_active_tab[actor] = tab_id

    def prune_closed(self) -> None:
        dead = [tid for tid, t in self._tabs.items() if t.is_closed()]
        for tid in dead:
            tab = self._tabs.pop(tid)
            self._by_page_id.pop(id(tab.page), None)
            if self._active_tab_id == tid:
                self._active_tab_id = next(iter(self._tabs), "")
            for agent, atid in list(self._agent_active_tab.items()):
                if atid == tid:
                    self._agent_active_tab.pop(agent, None)

    def sync_pages(self, pages: list[Any]) -> None:
        """Keep registry synced with manual tabs opened or closed by the user."""
        self.prune_closed()
        for p in pages:
            try:
                if not p.is_closed() and id(p) not in self._by_page_id:
                    self.register(p, owner_agent_id="shared")
            except Exception:
                continue

    def get(self, tab_id: str = "", *, agent_id: str = "") -> ManagedTab | None:
        self.prune_closed()
        if tab_id:
            return self._tabs.get(str(tab_id).strip())
        actor = (agent_id or "").strip()
        if actor and actor in self._agent_active_tab:
            owned = self._tabs.get(self._agent_active_tab[actor])
            if owned is not None:
                return owned
        if self._active_tab_id and self._active_tab_id in self._tabs:
            return self._tabs[self._active_tab_id]
        return next(iter(self._tabs.values()), None)

    def at_hand(self, agent_id: str = "", *, empty: bool = False) -> ManagedTab | None:
        """The tab an agent means without naming one: its own; else the one in front that belongs to nobody, or with `empty` only one with nothing on it.
        Never a tab another agent works in: its page was read and clicked by mistake before (2026-12-31)."""
        actor = (agent_id or "").strip()
        if actor in FREE - {PERSON}:
            return self.get("") if not empty else next((t for t in self._tabs.values() if t.owner_agent_id in FREE and t.is_empty()), None)
        self.prune_closed()
        mine = [t for t in self._tabs.values() if t.owner_agent_id == actor]
        if mine:
            return next((t for t in mine if t.tab_id == self._agent_active_tab.get(actor)), mine[-1])
        free = [t for t in self._tabs.values() if t.owner_agent_id in FREE]
        if empty:
            return next((t for t in free if t.is_empty()), None)
        return next((t for t in free if t.tab_id == self._active_tab_id), free[-1] if len(free) == 1 else None)

    def require_tab(self, tab_id: str = "", *, agent_id: str = "", mutate: bool = False) -> ManagedTab:
        tab = self.get(tab_id, agent_id=agent_id)
        if tab is None:
            raise LookupError("No active tab is open in AI Browser.")
        if mutate and not tab.can_mutate(agent_id):
            raise TabAccessDenied(
                f"Tab {tab.tab_id!r} is owned by agent {tab.owner_agent_id!r}; "
                f"agent {agent_id or 'shared'!r} cannot navigate, modify, or close it. Open a new tab with browser_new_tab."
            )
        return tab

    def claim_if_shared(self, tab: ManagedTab, agent_id: str) -> None:
        actor = (agent_id or "shared").strip()
        if actor and actor != "shared" and tab.owner_agent_id in FREE:
            tab.owner_agent_id = actor
            self._agent_active_tab[actor] = tab.tab_id

    def switch(self, tab_id: str, *, agent_id: str = "") -> ManagedTab:
        tab = self.require_tab(tab_id, agent_id=agent_id, mutate=False)
        self._set_active(tab.tab_id, agent_id)
        return tab

    def remove(self, tab_id: str) -> None:
        tab = self._tabs.pop(tab_id, None)
        if tab is not None:
            self._by_page_id.pop(id(tab.page), None)
        if self._active_tab_id == tab_id:
            self._active_tab_id = next(iter(self._tabs), "")
        for agent, atid in list(self._agent_active_tab.items()):
            if atid == tab_id:
                self._agent_active_tab.pop(agent, None)

    def all(self) -> list[ManagedTab]:
        self.prune_closed()
        return list(self._tabs.values())

    def list_tabs(self) -> list[dict[str, Any]]:
        self.prune_closed()
        return [t.meta(active_tab_id=self._active_tab_id) for t in self._tabs.values()]
