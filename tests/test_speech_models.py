"""The speech models: fetched whole or not at all, one of them chosen, and nothing deleted that is needed."""
import hashlib
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json

import pytest

from agentoodle.voice import host, store

DATA = {"model.bin": b"m" * 700_000, "config.json": b"{}", "README.md": b"read me", "evil.py": b"no"}


@pytest.fixture
def hub(tmp_path, monkeypatch):
    """A Hugging Face of our own."""
    state = {"data": dict(DATA), "slow": 0.0, "ranges": [], "extra": []}

    class Door(BaseHTTPRequestHandler):
        def log_message(self, *a): ...

        def do_GET(self):
            path, code = self.path.split("?")[0], 200
            if "/tree/" in path:
                out = json.dumps([{"type": "file", "path": p, "size": len(b), **({"lfs": {"oid": hashlib.sha256(DATA[p]).hexdigest()}} if p == "model.bin" else {})} for p, b in state["data"].items()] + state["extra"]).encode()
            elif path == "/api/models":
                out = json.dumps([{"id": "some/whisper-one", "sha": "abc", "tags": ["en", "hi", "license:mit"], "downloads": 5}]).encode()
            elif path.startswith("/api/models/"):
                out = json.dumps({"id": path[len("/api/models/"):], "sha": "abc", "tags": ["en", "license:mit"]}).encode()
            else:
                out = state["data"][path.split("/resolve/abc/")[1]]
                if r := self.headers.get("Range"):
                    state["ranges"].append(r)
                    out, code = out[int(r[6:-1]):], 206
            self.send_response(code)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            for i in range(0, len(out), 100_000):
                time.sleep(state["slow"])
                try:
                    self.wfile.write(out[i:i + 100_000])
                except OSError:
                    return
    server = ThreadingHTTPServer(("127.0.0.1", 0), Door)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(store, "HUB", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(store, "ROOM", 0)
    for m in (store, host):
        monkeypatch.setattr(m, "MODELS", tmp_path / "voice-models")
        monkeypatch.setattr(m, "DATA", tmp_path)
    monkeypatch.setattr(host, "NOTE", tmp_path / "voice.json")
    monkeypatch.setattr(host, "stop", lambda: True)
    store._doing.clear()
    for k in ("whisper-base.en",):
        (tmp_path / "voice-models" / k).mkdir(parents=True)
        (tmp_path / "voice-models" / k / "model.bin").write_bytes(b"b")
    yield state
    server.shutdown()


def _wait(key):
    for _ in range(200):
        if store._doing[key]["over"]:
            return store._doing[key]
        time.sleep(0.02)
    raise AssertionError("it never ended")


def _one(key):
    return next((m for m in store.every()["models"] if m["key"] == key), None)


def test_one_is_found_fetched_chosen_and_deleted(hub, tmp_path):
    key, folder = "some--whisper-one", tmp_path / "voice-models" / "some--whisper-one"
    found = store.run({"what": "find", "words": "hindi"})["found"][0]
    assert (found["repo"], found["license"], found["here"]) == ("some/whisper-one", "mit", False) and found["bytes"] == 700_009
    assert store.run({"what": "choose", "key": key})["ok"] is False
    assert store.run({"what": "fetch", "repo": "some/whisper-one"}) == {"ok": True, "key": key} and not _wait(key)["error"]
    assert sorted(p.name for p in folder.iterdir()) == ["README.md", "config.json", "model.bin", "source.json"]                 # what it does not need is not brought here
    assert _one(key)["here"] and not _one(key)["uses"] and _one("whisper-base.en")["uses"]
    assert store.run({"what": "choose", "key": key})["hears_with"] == key and store.chosen() == key
    assert "in use" in store.run({"what": "remove", "key": key})["error"] and "needed" in store.run({"what": "remove", "key": "whisper-base.en"})["error"]
    store.run({"what": "choose", "key": "whisper-base.en"})
    assert store.run({"what": "remove", "key": key})["ok"] and not folder.exists() and _one(key) is None


def test_what_arrives_broken_or_leads_out_of_the_folder_is_not_kept(hub, tmp_path):
    hub["data"]["model.bin"] = b"x" * 700_000
    store.run({"what": "fetch", "repo": "some/whisper-one"})
    assert "did not arrive" in _wait("some--whisper-one")["error"] and not (tmp_path / "voice-models" / "some--whisper-one").exists()
    hub["extra"].append({"type": "file", "path": "../../model.bin", "size": 1})
    assert "leads out" in str(pytest.raises(ValueError, store._files, "some/whisper-one", "abc", ["*model.bin"]).value)


def test_it_goes_on_where_it_broke_off_and_can_be_stopped(hub, tmp_path):
    part = tmp_path / "voice-models" / "some--whisper-one.part"
    part.mkdir()
    (part / "model.bin").write_bytes(DATA["model.bin"][:300_000])
    store.run({"what": "fetch", "repo": "some/whisper-one"})
    assert not _wait("some--whisper-one")["error"] and hub["ranges"] == ["bytes=300000-"]
    hub["slow"] = 0.1
    store.run({"what": "fetch", "repo": "other/whisper"})
    time.sleep(0.3)
    store.run({"what": "stop", "key": "other--whisper"})
    assert _wait("other--whisper")["error"] == "Stopped." and not (tmp_path / "voice-models" / "other--whisper.part").exists() and _one("other--whisper") is None
