"""Observe -> Identify -> Execute -> Verify -> Classify -> Escalate helpers for AI Browser."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PageState:
    """Compact deterministic state fingerprint for before/after verification."""

    url: str
    title: str
    text_hash: str
    text_len: int
    active_tag: str
    active_val_hash: str
    takes_text: bool = False                               # the element with the focus is one to write into

    def changed_from(self, other: "PageState") -> dict[str, bool]:
        return {
            "url_changed": self.url != other.url,
            "title_changed": self.title != other.title,
            "dom_changed": self.text_hash != other.text_hash or abs(self.text_len - other.text_len) > 0,
            "focus_changed": self.active_tag != other.active_tag or self.active_val_hash != other.active_val_hash,
        }

    def any_change(self, other: "PageState") -> bool:
        return any(self.changed_from(other).values())


async def capture_page_state(page: Any) -> PageState | None:
    """How the page is now, as a short fingerprint: all its words, its frames' addresses, and what is ticked, chosen, opened or filled in. A change below the first 4,000 characters,
    a ticked box or an opened menu went by unseen before, and a click that had worked was told as one that had not (2026-12-31)."""
    js = """() => {
      const txt = document.body ? (document.body.innerText || '') : '';
      let act = document.activeElement;
      while (act && act.shadowRoot && act.shadowRoot.activeElement) act = act.shadowRoot.activeElement;
      let hash = 5381;
      const add = s => { for (let i = 0; i < s.length; i++) hash = (hash * 33 ^ s.charCodeAt(i)) | 0; };
      add(txt);
      for (const el of document.querySelectorAll('input,select,textarea,details,[aria-expanded],[aria-checked],[aria-selected],[aria-pressed],[role="dialog"],[role="menu"],[role="listbox"],dialog,iframe')) {
        const seen = el.offsetWidth > 0 || el.offsetHeight > 0;
        add([seen, el.type === 'password' ? (el.value || '').length : el.value, el.checked, el.open, el.getAttribute('aria-expanded'), el.getAttribute('aria-checked'), el.getAttribute('aria-selected'), el.getAttribute('aria-pressed'), el.tagName === 'IFRAME' ? el.src : ''].join('|'));
      }
      return {
        url: location.href || '',
        title: document.title || '',
        text_sample: String(hash),
        text_len: txt.length,
        active_tag: act ? act.tagName.toLowerCase() + '#' + (act.id || '') + (act.getAttribute('data-ab-ref') || '') : '',
        active_val: '',
        takes_text: !!act && (act.isContentEditable || /^(TEXTAREA|SELECT)$/.test(act.tagName) || act.tagName === 'INPUT' && !/^(button|submit|reset|checkbox|radio|file|image)$/.test(act.type)),
      };
    }"""
    try:
        data = await page.evaluate(js)
        if not isinstance(data, dict):
            return None
        return PageState(
            url=str(data.get("url") or ""),
            title=str(data.get("title") or ""),
            text_hash=hashlib.sha256(str(data.get("text_sample") or "").encode("utf-8", errors="ignore")).hexdigest()[:16],
            text_len=int(data.get("text_len") or 0),
            active_tag=str(data.get("active_tag") or ""),
            active_val_hash=hashlib.sha256(str(data.get("active_val") or "").encode("utf-8", errors="ignore")).hexdigest()[:12],
            takes_text=bool(data.get("takes_text")),
        )
    except Exception:
        return None


def classify_failure(error: Exception | str) -> dict[str, Any]:
    """Classify Playwright/DOM errors into actionable failure types and escalation level."""
    msg = str(error or "").lower()
    if "intercepts pointer events" in msg:
        return {
            "category": "intercepted_by_overlay",
            "retryable": False,
            "escalate_to": "accessibility_or_dismiss_modal",
            "hint": "A modal or overlay covers the target element. Dismiss the overlay first instead of retrying blindly.",
        }
    if "not visible" in msg or "hidden" in msg:
        return {
            "category": "hidden_element",
            "retryable": False,
            "escalate_to": "accessibility",
            "hint": "Matched element is hidden. Check accessibility tree or reveal collapsed search/menu control first.",
        }
    if "strict mode violation" in msg:
        return {
            "category": "ambiguous_locator",
            "retryable": False,
            "escalate_to": "accessibility",
            "hint": "Multiple elements matched the selector. Narrow using ARIA role/name or a more specific selector.",
        }
    if "detached from the dom" in msg or "execution context was destroyed" in msg:
        return {
            "category": "dom_detached",
            "retryable": True,
            "escalate_to": "dom",
            "hint": "Page re-rendered or navigated mid-action. Safe to re-observe DOM once.",
        }
    if "timeout" in msg and ("waiting for locator" in msg or "waiting for selector" in msg):
        return {
            "category": "element_not_found",
            "retryable": False,
            "escalate_to": "accessibility_then_vision",
            "hint": "Element was not found via DOM selector. Escalate to accessibility tree, or screenshot + vision if canvas/custom UI.",
        }
    if "timeout" in msg and any(w in msg for w in ("page.goto", "page.reload", "page.go_back", "page.go_forward")):
        return {
            "category": "page_slow_to_open",
            "retryable": True,
            "escalate_to": "dom",
            "hint": "The page did not open in time; that says nothing about the browser or the page itself. Open it once more: the second time it is mostly there at once.",
        }
    if "net::err_" in msg or "navigation" in msg:
        return {
            "category": "navigation_error",
            "retryable": True,
            "escalate_to": "dom",
            "hint": "Network or navigation error occurred.",
        }
    if "tabaccessdenied" in msg or "owned by agent" in msg:
        return {
            "category": "ownership_denied",
            "retryable": False,
            "escalate_to": "new_tab",
            "hint": "Another agent owns this tab. Open your own tab with browser_new_tab.",
        }
    return {
        "category": "unknown",
        "retryable": False,
        "escalate_to": "accessibility_then_vision",
        "hint": "Unexpected interaction failure; inspect accessibility tree or take a screenshot before retrying.",
    }
