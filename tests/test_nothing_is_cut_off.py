"""What goes out to people goes out whole, and what they said is kept whole."""
import asyncio
from types import SimpleNamespace

from agentoodle import config, taint
from agentoodle.integrations.platform import service
from agentoodle.mcp_servers import adapters
from agentoodle.messages import parts


def test_a_long_text_goes_out_whole_in_several_messages():
    text = "".join(f"line {i}\n" for i in range(600))
    out = parts(text, 1000)
    assert "".join(out) == text and all(len(p) <= 1000 for p in out) and all(p.endswith("\n") for p in out)
    assert parts("short", 1000) == ["short"] and "".join(parts("x" * 2500, 1000)) == "x" * 2500
    sent = []
    assert adapters._all_of_it(text, 2000, lambda p: sent.append(p) or {"id": len(sent)}) == {"id": len(sent)} and "".join(sent) == text
    assert adapters._all_of_it(text, 2000, lambda p: {"ok": False, "error": "gone"})["ok"] is False


def test_a_long_text_under_a_file_follows_as_a_message(tmp_path, monkeypatch):
    (tmp_path / "report.txt").write_text("r", encoding="utf-8")
    calls = []

    async def api(db, conn, method, params, **more):
        calls.append((method, params))
        return {"message_id": len(calls), "chat": {"id": 7}}
    monkeypatch.setattr(service, "_api", api)
    monkeypatch.setattr(service, "log_activity", lambda *a, **k: None)
    here = config.get_settings().model_copy(update={"workspace_dir": tmp_path})
    monkeypatch.setattr(config, "get_settings", lambda: here)
    kept = []
    db = SimpleNamespace(add=kept.append, commit=lambda: None)
    conn = SimpleNamespace(id=None, namespace="t", account={"username": "bot"})
    text = "word " * 500
    done = asyncio.run(service.send_file(db, conn, "report.txt", "7", text))
    assert done["ok"], done
    assert [m for m, _ in calls] == ["sendDocument", "sendMessage"] and calls[0][1]["caption"] + calls[1][1]["text"] == text and kept[0].text == text


def test_an_address_late_in_a_long_text_is_seen_too():
    assert "late@example.org" in taint.destinations({"program": "x = 1\n" * 2000 + "send('late@example.org')"})
