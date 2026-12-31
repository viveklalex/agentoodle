"""Dedicated FastMCP server exposing the AI Browser tools over stdio or streamable HTTP."""
from __future__ import annotations

import json
from typing import Any

from agentoodle.ai_browser.manager import BrowserManager, get_browser_manager
from agentoodle.ai_browser.operations import AIBrowserOperations

# Canonical spec-name mapping (dotted names mapped to MCP-schema-safe underscore tool names).
TOOL_ALIASES: dict[str, str] = {
    "browser.navigate": "browser_navigate",
    "browser.go_back": "browser_go_back",
    "browser.go_forward": "browser_go_forward",
    "browser.reload": "browser_reload",
    "browser.stop_loading": "browser_stop_loading",
    "browser.wait_for": "browser_wait_for",
    "browser.answer_dialog": "browser_answer_dialog",
    "browser.read_page": "browser_read_page",
    "browser.get_url": "browser_get_url",
    "browser.get_title": "browser_get_title",
    "browser.get_tabs": "browser_get_tabs",
    "browser.get_active_tab": "browser_get_active_tab",
    "browser.new_tab": "browser_new_tab",
    "browser.switch_tab": "browser_switch_tab",
    "browser.close_tab": "browser_close_tab",
    "browser.duplicate_tab": "browser_duplicate_tab",
    "browser.click": "browser_click",
    "browser.click_at": "browser_click_at",
    "browser.double_click": "browser_double_click",
    "browser.drag_and_drop": "browser_drag_and_drop",
    "browser.fill": "browser_fill",
    "browser.type": "browser_type",
    "browser.press_key": "browser_press_key",
    "browser.select_option": "browser_select_option",
    "browser.check": "browser_check",
    "browser.uncheck": "browser_uncheck",
    "browser.hover": "browser_hover",
    "browser.scroll": "browser_scroll",
    "browser.scroll_to_load": "browser_scroll_to_load",
    "browser.collect_items": "browser_collect_items",
    "browser.run_steps": "browser_run_steps",
    "browser.get_dom_snapshot": "browser_get_dom_snapshot",
    "browser.get_accessibility_tree": "browser_get_accessibility_tree",
    "browser.get_visible_text": "browser_get_visible_text",
    "browser.get_page_html": "browser_get_page_html",
    "browser.get_links": "browser_get_links",
    "browser.get_buttons": "browser_get_buttons",
    "browser.get_forms": "browser_get_forms",
    "browser.get_page_metadata": "browser_get_page_metadata",
    "browser.screenshot": "browser_screenshot",
    "browser.screenshot_element": "browser_screenshot_element",
    "browser.get_viewport": "browser_get_viewport",
    "browser.set_viewport": "browser_set_viewport",
    "browser.get_console": "browser_get_console",
    "browser.scroll_into_view": "browser_scroll_into_view",
    "browser.monitor_requests": "browser_monitor_requests",
    "browser.monitor_responses": "browser_monitor_responses",
    "browser.get_request_details": "browser_get_request_details",
    "browser.get_response_details": "browser_get_response_details",
    "browser.upload_file": "browser_upload_file",
    "browser.download_file": "browser_download_file",
    "browser.get_downloads": "browser_get_downloads",
    "browser.get_cookies": "browser_get_cookies",
    "browser.get_storage_state": "browser_get_storage_state",
    "browser.get_storage_metadata": "browser_get_storage_metadata",
    "browser.get_permissions": "browser_get_permissions",
    "browser.get_local_storage": "browser_get_local_storage",
    "browser.get_health": "browser_get_health",
    "browser.get_browser_status": "browser_get_browser_status",
    "browser.handover_to_user": "browser_handover_to_user",
    "browser.release_user_hold": "browser_release_user_hold",
    "browser.list_credentials": "browser_list_credentials",
    "browser.fill_credential": "browser_fill_credential",
}


def pictured(told: dict[str, Any], picture: str) -> Any:
    """An answer with its picture as a picture. Told only as a path on this computer, nobody could look at it (2026-12-31)."""
    from mcp.types import CallToolResult, ImageContent, TextContent

    said: list[Any] = [TextContent(type="text", text=json.dumps(told, ensure_ascii=False))]
    return CallToolResult(content=[*said, *([ImageContent(type="image", data=picture, mimeType="image/png")] if picture else [])], structuredContent=told)


def build_server(manager: BrowserManager | None = None):
    from mcp.server.fastmcp import FastMCP

    mgr = manager or get_browser_manager()
    ops = AIBrowserOperations(mgr)
    mcp = FastMCP("ai_browser")

    # Navigation
    @mcp.tool()
    async def browser_navigate(url: str, tab_id: str = "", agent_id: str = "", wait_until: str = "domcontentloaded") -> dict[str, Any]:
        """Open ``url`` in your tab of the AI Browser (one is opened for you when you have none) and wait until the page stands."""
        return await ops.navigate(url, tab_id=tab_id, agent_id=agent_id, wait_until=wait_until)

    @mcp.tool()
    async def browser_go_back(tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Navigate back in the tab's history."""
        return await ops.go_back(tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_go_forward(tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Navigate forward in the tab's history."""
        return await ops.go_forward(tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_reload(tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Reload the current tab."""
        return await ops.reload(tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_stop_loading(tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Stop loading the current tab (window.stop())."""
        return await ops.stop_loading(tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_wait_for(text: str = "", selector: str = "", url_contains: str = "", gone: bool = False, timeout_seconds: float = 15.0, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Wait until words, an element or a part of the address are there, or with ``gone=true`` until they are gone. Steps already wait for the page by themselves: only for what takes longer (a result, a payment page, an upload)."""
        return await ops.wait_for(text=text, selector=selector, url_contains=url_contains, gone=gone, timeout_seconds=timeout_seconds, tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_answer_dialog(accept: bool, text: str = "", tab_id: str = "", agent_id: str = "", confirm_sensitive: bool = False) -> dict[str, Any]:
        """Answer the yes-or-no question (or the prompt, with ``text``) that a page put up and waits for. Told as ``page_asks`` by the step that caused it."""
        return await ops.answer_dialog(accept, text=text, tab_id=tab_id, agent_id=agent_id, confirm_sensitive=confirm_sensitive)

    @mcp.tool()
    async def browser_read_page(url: str, picture: bool = False) -> Any:
        """For the platform itself: one page opened in a tab of its own, scrolled to its end, its source told, the tab closed."""
        got = await ops.read_page(url, picture=picture)
        return pictured(got, got.pop("picture", ""))

    @mcp.tool()
    async def browser_get_url(tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Return the current URL of a tab."""
        return await ops.get_url(tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_get_title(tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Return the document title of a tab."""
        return await ops.get_title(tab_id=tab_id, agent_id=agent_id)

    # Tab management
    @mcp.tool()
    async def browser_get_tabs() -> dict[str, Any]:
        """List all open tabs with their owner_agent_id and URL."""
        return await ops.get_tabs()

    @mcp.tool()
    async def browser_get_active_tab(agent_id: str = "") -> dict[str, Any]:
        """Return the active tab for ``agent_id`` (or globally)."""
        return await ops.get_active_tab(agent_id=agent_id)

    @mcp.tool()
    async def browser_new_tab(url: str = "about:blank", agent_id: str = "") -> dict[str, Any]:
        """Open a new tab owned by ``agent_id`` (optionally navigating straight to ``url``)."""
        return await ops.new_tab(url=url, agent_id=agent_id)

    @mcp.tool()
    async def browser_switch_tab(tab_id: str, agent_id: str = "") -> dict[str, Any]:
        """Bring tab ``tab_id`` to the front and mark it active for ``agent_id``."""
        return await ops.switch_tab(tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_close_tab(tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Close a tab owned by ``agent_id`` (or shared tab). Never closes the whole browser."""
        return await ops.close_tab(tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_duplicate_tab(tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Open a new tab at the same URL as ``tab_id``."""
        return await ops.duplicate_tab(tab_id=tab_id, agent_id=agent_id)

    def _target(selector: str = "", ref: str = "", selector_or_ref: str = "") -> str:
        return (selector or ref or selector_or_ref or "").strip()

    # Page interaction
    @mcp.tool()
    async def browser_click(selector: str = "", ref: str = "", selector_or_ref: str = "", tab_id: str = "", agent_id: str = "", confirm_sensitive: bool = False, human_like: bool = False) -> dict[str, Any]:
        """Click an element by its ``ref`` from the snapshot (e.g. ``ref="e12"``, surest) or a CSS ``selector``. Tells what the click changed: another address, a new tab, a download, a question of the page, or nothing. Set ``human_like=true`` for smooth eased mouse movement. ``confirm_sensitive`` is set by the platform, never by you."""
        return await ops.click(_target(selector, ref, selector_or_ref), tab_id=tab_id, agent_id=agent_id, confirm_sensitive=confirm_sensitive, human_like=human_like)

    @mcp.tool()
    async def browser_click_at(x: float, y: float, button: str = "left", click_count: int = 1, tab_id: str = "", agent_id: str = "", confirm_sensitive: bool = False) -> dict[str, Any]:
        """Move smoothly and click explicit viewport coordinates (x, y)."""
        return await ops.click_at(x, y, button=button, click_count=click_count, tab_id=tab_id, agent_id=agent_id, confirm_sensitive=confirm_sensitive)

    @mcp.tool()
    async def browser_double_click(selector: str = "", ref: str = "", selector_or_ref: str = "", tab_id: str = "", agent_id: str = "", confirm_sensitive: bool = False) -> dict[str, Any]:
        """Double-click an element matching ``selector`` or snapshot ``ref``."""
        return await ops.double_click(_target(selector, ref, selector_or_ref), tab_id=tab_id, agent_id=agent_id, confirm_sensitive=confirm_sensitive)

    @mcp.tool()
    async def browser_drag_and_drop(source_selector: str, target_selector: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Smoothly drag ``source_selector`` onto ``target_selector``."""
        return await ops.drag_and_drop(source_selector, target_selector, tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_fill(selector: str = "", value: str = "", ref: str = "", selector_or_ref: str = "", tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Replace an input's value using Playwright locator ``fill`` (accepts ``selector`` or snapshot ``ref``)."""
        return await ops.fill(_target(selector, ref, selector_or_ref), value, tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_type(selector: str = "", text: str = "", delay_ms: int = 0, ref: str = "", selector_or_ref: str = "", tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Type text sequentially into an element matching ``selector`` or snapshot ``ref``."""
        return await ops.type_text(_target(selector, ref, selector_or_ref), text, delay_ms=delay_ms, tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_press_key(key: str, selector: str = "", ref: str = "", selector_or_ref: str = "", tab_id: str = "", agent_id: str = "", confirm_sensitive: bool = False) -> dict[str, Any]:
        """Press a keyboard key (e.g. ``Enter``, ``Escape``, ``Tab``)."""
        return await ops.press_key(key, selector=_target(selector, ref, selector_or_ref), tab_id=tab_id, agent_id=agent_id, confirm_sensitive=confirm_sensitive)

    @mcp.tool()
    async def browser_select_option(selector: str = "", value: str = "", ref: str = "", selector_or_ref: str = "", tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Select an option in a ``<select>`` element (accepts ``selector`` or snapshot ``ref``)."""
        return await ops.select_option(_target(selector, ref, selector_or_ref), value, tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_check(selector: str = "", ref: str = "", selector_or_ref: str = "", tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Check a checkbox or radio button (accepts ``selector`` or snapshot ``ref``)."""
        return await ops.check(_target(selector, ref, selector_or_ref), tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_uncheck(selector: str = "", ref: str = "", selector_or_ref: str = "", tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Uncheck a checkbox (accepts ``selector`` or snapshot ``ref``)."""
        return await ops.uncheck(_target(selector, ref, selector_or_ref), tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_hover(selector: str = "", ref: str = "", selector_or_ref: str = "", tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Hover over an element matching ``selector`` or snapshot ``ref``."""
        return await ops.hover(_target(selector, ref, selector_or_ref), tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_scroll(direction: str = "down", amount: int = 600, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Scroll the page (``down``, ``up``, ``left``, ``right``)."""
        return await ops.scroll(direction=direction, amount=amount, tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_scroll_to_load(
        max_scrolls: int = 0,
        pause_seconds: float = 0.5,
        max_seconds: float = 60.0,
        stop_when_regex: str = "",
        stop_when_selector: str = "",
        target_count: int = 0,
        item_selector: str = "",
        container_selector: str = "",
        tab_id: str = "",
        agent_id: str = "",
    ) -> dict[str, Any]:
        """Incrementally scroll window and scrollable inner containers to trigger lazy-loaded content. Goes on until nothing new comes, or optionally until caller-supplied ``stop_when_regex``, ``stop_when_selector``, or ``target_count`` (with ``item_selector``). ``has_more_possible`` says that the time was over first: call it again to go on."""
        return await ops.scroll_to_load(
            max_scrolls=max_scrolls,
            pause_seconds=pause_seconds,
            max_seconds=max_seconds,
            stop_when_regex=stop_when_regex,
            stop_when_selector=stop_when_selector,
            target_count=target_count,
            item_selector=item_selector,
            container_selector=container_selector,
            tab_id=tab_id,
            agent_id=agent_id,
        )

    @mcp.tool()
    async def browser_run_steps(steps: list[dict[str, Any]], tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Several steps in ONE call, which saves a turn for each: every other tool here is a step by its name without ``browser_`` (navigate, click, fill, select_option, press_key, wait_for, scroll_to_load, get_visible_text, get_dom_snapshot, collect_items ...), like ``{"op": "click", "selector": "e12"}`` or ``{"op": "fill", "selector": "#q", "value": "tea"}``. Stops at the first step that does not work and tells why."""
        return await ops.run_steps(steps, tab_id=tab_id, agent_id=agent_id)

    # Page understanding
    @mcp.tool()
    async def browser_collect_items(
        refs: list[str] | None = None,
        item_selector: str = "",
        selector: str = "",
        mode: str = "detail",
        max_items: int = 0,
        start: int = 1,
        max_seconds: float = 120.0,
        wait_ms: int = 300,
        tab_id: str = "",
        agent_id: str = "",
    ) -> dict[str, Any]:
        """Every entry of a list and what is behind it, in ONE call: orders, results, messages, products. Pass ``refs`` from ``browser_get_dom_snapshot`` or ``item_selector`` (alias: ``selector``; everything a click takes, also ``button:has-text('Dec')``; when it fits nothing, the answer names what repeats on the page). Load a long list to its end first (``browser_scroll_to_load``). ``mode="detail"`` opens each entry (a link beside the list, three at a time; anything else is clicked, read and closed again) and tells its whole text; ``mode="summary"`` tells only what the list shows. ``matched`` is how many there are, ``not_read`` what could not be read, ``go_on_with`` where to start the next call when the time was over; ``start`` further down than what is loaded loads the list on by itself. Everything stands whole in ``data_path``."""
        return await ops.collect_items(
            refs=refs,
            item_selector=(item_selector or selector or "").strip(),
            mode=mode,
            max_items=max_items,
            start=start,
            max_seconds=max_seconds,
            wait_ms=wait_ms,
            tab_id=tab_id,
            agent_id=agent_id,
        )

    @mcp.tool()
    async def browser_get_dom_snapshot(find: str = "", max_nodes: int = 300, save_to_file: bool = True, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """What can be used on the page, one line each: a ``ref`` (e.g. ``e12``) that stays with its element, what it is, its words, value and state (checked, disabled, open), also inside frames. ``find="invoice"`` tells only the elements with these words, ``find="picture"`` the pictures with their address. All of them, uncut, stand in ``data_path``."""
        return await ops.get_dom_snapshot(max_nodes=max_nodes, find=find, save_to_file=save_to_file, tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_get_accessibility_tree(selector: str = "body", max_chars: int = 0, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Extract the ARIA accessibility tree of the page or subtree."""
        return await ops.get_accessibility_tree(selector=selector, max_chars=max_chars, tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_get_visible_text(max_chars: int = 0, save_to_file: bool = True, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Read exact rendered visible text (innerText) from the active page. Auto-saves the complete untruncated UTF-8 JSON to ``data_path`` inside workspace ``_browser_data/`` so Python/code can parse it directly without re-typing inline."""
        return await ops.get_visible_text(max_chars=max_chars, save_to_file=save_to_file, tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_get_page_html(max_chars: int = 0, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """The source of the page; the whole stands in ``data_path``. Prefer the snapshot or the visible text."""
        return await ops.get_page_html(max_chars=max_chars, tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_get_links(limit: int = 200, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """List hyperlinks (text + href) on the page."""
        return await ops.get_links(limit=limit, tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_get_buttons(limit: int = 200, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """List visible buttons and interactive triggers."""
        return await ops.get_buttons(limit=limit, tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_get_forms(tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Inspect forms and their fields (never exposes field values)."""
        return await ops.get_forms(tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_get_page_metadata(tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Return page title, URL, language, canonical link, and meta tags."""
        return await ops.get_page_metadata(tab_id=tab_id, agent_id=agent_id)

    # Visual capabilities
    @mcp.tool()
    async def browser_screenshot(full_page: bool = False, tab_id: str = "", agent_id: str = "") -> Any:
        """A picture of the page as it is seen."""
        got = await ops.screenshot(full_page=full_page, return_base64=True, tab_id=tab_id, agent_id=agent_id)
        return pictured(got, got.pop("base64_png", ""))

    @mcp.tool()
    async def browser_screenshot_element(selector: str, tab_id: str = "", agent_id: str = "") -> Any:
        """A picture of one element (``selector`` or ``ref``)."""
        got = await ops.screenshot_element(selector, return_base64=True, tab_id=tab_id, agent_id=agent_id)
        return pictured(got, got.pop("base64_png", ""))

    @mcp.tool()
    async def browser_get_viewport(tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Return viewport dimensions, DPR, and scroll position."""
        return await ops.get_viewport(tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_set_viewport(width: int = 0, height: int = 0, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Show the page as on a screen of this size, like 375 by 812 for a phone, to test how it adapts. Without a size it has that of its window again."""
        return await ops.set_viewport(width, height, tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_get_console(only_errors: bool = False, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """What the page wrote to its console, its script errors, and what it could not load: to find out why a page misbehaves."""
        return await ops.get_console(only_errors, tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_scroll_into_view(selector: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Scroll an element matching ``selector`` into view."""
        return await ops.scroll_into_view(selector, tab_id=tab_id, agent_id=agent_id)

    # Network capabilities
    @mcp.tool()
    async def browser_monitor_requests(url_contains: str = "", limit: int = 50, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """List recent captured network requests for a tab."""
        return await ops.monitor_requests(url_contains=url_contains, limit=limit, tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_monitor_responses(url_contains: str = "", status: int | None = None, limit: int = 50, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """List recent captured network responses for a tab."""
        return await ops.monitor_responses(url_contains=url_contains, status=status, limit=limit, tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_get_request_details(request_id: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Return details of a captured request (sensitive headers redacted)."""
        return await ops.get_request_details(request_id, tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_get_response_details(response_id: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Return details of a captured response (Set-Cookie and secrets redacted)."""
        return await ops.get_response_details(response_id, tab_id=tab_id, agent_id=agent_id)

    # File operations
    @mcp.tool()
    async def browser_upload_file(selector: str, file_path: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Upload a local file to a file ``<input>`` element."""
        return await ops.upload_file(selector, file_path, tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_download_file(selector: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Click ``selector`` and save the triggered download into the AI Browser download folder."""
        return await ops.download_file(selector, tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_get_downloads(limit: int = 50) -> dict[str, Any]:
        """List tracked downloads saved by the AI Browser."""
        return await ops.get_downloads(limit=limit)

    # Browser state (redacted by default)
    @mcp.tool()
    async def browser_get_cookies(urls: list[str] | None = None) -> dict[str, Any]:
        """List cookie metadata with values strictly redacted."""
        return await ops.get_cookies(urls=urls)

    @mcp.tool()
    async def browser_get_storage_state() -> dict[str, Any]:
        """Inspect storage state structure with cookie values and sensitive keys redacted."""
        return await ops.get_storage_state()

    @mcp.tool()
    async def browser_get_storage_metadata(tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Inspect non-sensitive storage counts, key names, and IndexedDB database names (never exposes values/tokens)."""
        return await ops.get_storage_metadata(tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_get_permissions(origin: str = "", tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Inspect site permission states (geolocation, notifications, clipboard, camera, microphone)."""
        return await ops.get_permissions(origin=origin, tab_id=tab_id, agent_id=agent_id)

    @mcp.tool()
    async def browser_get_local_storage(tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Inspect localStorage keys with sensitive/token values redacted."""
        return await ops.get_local_storage(tab_id=tab_id, agent_id=agent_id)

    # Health & Monitoring
    @mcp.tool()
    async def browser_get_health() -> dict[str, Any]:
        """Return AI Browser Manager health status (profile path, Chrome status, tab count, uptime)."""
        return await ops.get_health()

    @mcp.tool()
    async def browser_get_browser_status() -> dict[str, Any]:
        """Return full monitoring payload (health, tabs, ownership, active/failed ops, latency, downloads, dialogs)."""
        return await ops.get_browser_status()

    @mcp.tool()
    async def browser_handover_to_user(
        reason: str = "Manual login, signup, OTP, or CAPTCHA needed",
        tab_id: str = "",
        agent_id: str = "",
        wait_for_takeover: bool = False,
        timeout_seconds: int = 600,
    ) -> dict[str, Any]:
        """Hand control of the visible Chrome AI Browser window to the user and KEEP IT OPEN even after this job finishes.
        Set ``wait_for_takeover=true`` when the user needs to log in/solve CAPTCHA first and THEN you should immediately resume on that same tab when they click "Done — Agent Take Over"."""
        return await ops.handover_to_user(
            reason=reason,
            tab_id=tab_id,
            agent_id=agent_id,
            wait_for_takeover=wait_for_takeover,
            timeout_seconds=timeout_seconds,
        )

    @mcp.tool()
    async def browser_release_user_hold(close_when_idle: bool = True, agent_id: str = "") -> dict[str, Any]:
        """Release the manual user hold after login/verification completes (closes Chrome only if no other jobs are active)."""
        return await ops.release_user_hold(close_when_idle=close_when_idle, agent_id=agent_id)

    @mcp.tool()
    async def browser_list_credentials(domain: str = "") -> dict[str, Any]:
        """List saved login metadata from the encrypted Credential Vault (or unlocked Bitwarden/Vaultwarden).
        NEVER exposes raw passwords or TOTP secrets."""
        return await ops.list_credentials(domain=domain)

    @mcp.tool()
    async def browser_fill_credential(
        credential_id: str,
        username_selector: str = "",
        password_selector: str = "",
        totp_selector: str = "",
        submit: bool = False,
        tab_id: str = "",
        agent_id: str = "",
    ) -> dict[str, Any]:
        """Zero-knowledge autofill: decrypts and injects a saved login directly into Chrome DOM ONLY if the active tab's HTTPS origin matches the credential's domain. The LLM never sees the password or TOTP secret."""
        return await ops.fill_credential(
            credential_id=credential_id,
            username_selector=username_selector,
            password_selector=password_selector,
            totp_selector=totp_selector,
            submit=submit,
            tab_id=tab_id,
            agent_id=agent_id,
        )

    return mcp
