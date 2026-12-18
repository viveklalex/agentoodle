"""Placeholder ids (window_id=12345) are refused before the call; real ids from earlier results pass."""
from agentoodle.orchestration.grounding import error_text, ungrounded_ids


def test_placeholder_window_id_is_refused():
    seen = ['{"windows": [{"pid": 27608, "window_id": 4915768, "title": "Notepad"}]}', "Open Notepad"]
    assert ungrounded_ids({"pid": 27608, "window_id": 12345, "session": "browser_session_123"}, seen) == ["window_id=12345"]
    assert ungrounded_ids({"pid": 27608, "window_id": 4915768}, seen) == []
    assert ungrounded_ids({"pid": "27608", "text": "12345", "x": 400}, seen) == []   # only id-like keys are checked
    assert ungrounded_ids({"tab_id": 1, "screen_id": 0}, []) == []                   # trivial defaults allowed


def test_error_text_reads_content_when_error_missing():
    r = {"ok": False, "content": ["Page text extraction failed: ElementFromHandle failed"], "error": None}
    assert "ElementFromHandle" in error_text(r)
    assert error_text({"ok": False, "error": "boom"}) == "boom"


def test_text_ids_must_come_from_results():
    seen = ['{"target_id": "B7F2A9", "tabs": [{"tab_id": "t-41"}]}']
    assert ungrounded_ids({"target_id": "target_12345", "tab_id": "tab_12345"}, seen) == ["target_id=target_12345",
                                                                                          "tab_id=tab_12345"]
    assert ungrounded_ids({"target_id": "B7F2A9", "tab_id": "t-41", "session": "anything"}, seen) == []
