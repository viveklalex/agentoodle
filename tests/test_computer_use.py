import asyncio
import struct
import zlib

import pytest

from agentoodle.hitl.controller import is_high_risk
from agentoodle.mcp_servers.computer import bgra_to_rgb, downscale_rgb, encode_png, parse_combo


def test_png_is_valid_and_lossless():
    rgb = bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 10, 20, 30])  # 2x2
    png = encode_png(2, 2, rgb)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    width, height = struct.unpack(">II", png[16:24])
    assert (width, height) == (2, 2)
    idat_len = struct.unpack(">I", png[33:37])[0]
    raw = zlib.decompress(png[41:41 + idat_len])
    assert raw == b"\x00" + rgb[:6] + b"\x00" + rgb[6:]


def test_bgra_to_rgb_swaps_channels_and_drops_alpha():
    assert bgra_to_rgb(bytes([1, 2, 3, 255, 4, 5, 6, 255])) == bytes([3, 2, 1, 6, 5, 4])


def test_downscale_keeps_aspect_ratio():
    w, h, rgb = downscale_rgb(400, 200, bytes(400 * 200 * 3), 100)
    assert (w, h) == (100, 50) and len(rgb) == 100 * 50 * 3
    assert downscale_rgb(80, 40, b"x" * 80 * 40 * 3, 100)[:2] == (80, 40)


def test_key_combos():
    assert parse_combo("Ctrl+Shift+T") == ["ctrl", "shift", "t"]
    assert parse_combo("enter") == ["enter"]
    with pytest.raises(ValueError):
        parse_combo("ctrl+nosuchkey")


@pytest.mark.parametrize("tool, risky", [
    ("mcp__computer__screenshot", False), ("mcp__computer__list_windows", False), ("mcp__computer__wait", False),
    ("mcp__computer__click", True), ("mcp__computer__type_text", True), ("mcp__computer__press_keys", True),
    ("mcp__computer__open_app", True), ("int__telegram_001__send_file", True),
])
def test_computer_risk_levels(tool, risky):
    assert is_high_risk(tool) is risky


def test_builtin_servers_defaults():
    from agentoodle.integrations.mcp_bridge import MCPBridge, is_enabled

    bridge = MCPBridge()
    assert bridge.servers["terminal"]["args"][:2] == ["-m", "agentoodle.mcp_servers.terminal"]
    assert "terminal" in bridge.env_servers  # built in: not uninstallable from the UI
    assert "computer" not in bridge.servers  # the minimal fallback is opt-in (COMPUTER_USE=true)
    assert is_enabled("terminal", {}) and is_enabled("playwright", {})
    assert not is_enabled("cua", {})  # desktop automation starts switched off
    assert is_enabled("cua", {"cua": True}) and not is_enabled("terminal", {"terminal": False})


@pytest.mark.parametrize("tool, risky", [
    ("mcp__cua__get_desktop_state", False), ("mcp__cua__list_windows", False), ("mcp__cua__click", True),
    ("mcp__cua__type_text", True), ("mcp__cua__hotkey", True), ("mcp__cua__launch_app", True), ("mcp__cua__run_script", True),
    ("mcp__terminal__run_command", True), ("mcp__terminal__start_process", True), ("mcp__terminal__read_process_output", False),
    ("mcp__terminal__list_processes", False), ("mcp__cua__replay_trajectory", True), ("mcp__cua__start_recording", True),
    ("mcp__cua__get_screen_size", False), ("mcp__cua__get_accessibility_tree", False),
])
def test_cua_and_terminal_risk_levels(tool, risky):
    assert is_high_risk(tool) is risky


def test_telegram_send_file_stays_inside_workspace(tmp_path):
    from agentoodle.integrations.platform import service

    outside = tmp_path / "secret.txt"
    outside.write_text("x")
    result = asyncio.run(service.send_file(None, None, str(outside)))
    assert not result["ok"] and ("inside the Agentoodle workspace" in result["error"] or "outside the Agentoodle folder" in result["error"])
    result = asyncio.run(service.send_file(None, None, "../../etc/passwd"))
    assert not result["ok"]
