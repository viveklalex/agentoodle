from agentoodle.config import get_settings
from agentoodle.llm import ollama_resolve as r


def _setup(monkeypatch, servers):
    s = get_settings()
    monkeypatch.setattr(s, "ollama_base_url", "http://ollama:11434")
    monkeypatch.setattr(s, "ollama_model", "qwen2.5:3b")
    monkeypatch.setattr(s, "decision_model", "")
    monkeypatch.setattr(s, "ollama_fallback_urls", "")
    monkeypatch.setattr(s, "ollama_auto_pull", True)          # off for every other test; here nothing is really pulled
    monkeypatch.setattr(r, "_models", lambda url: servers.get(url))
    pulls = []
    monkeypatch.setattr(r.threading, "Thread", lambda target, args, daemon: type("T", (), {"start": lambda self: pulls.append(args)})())
    return s, pulls


def test_reuses_an_ollama_that_already_has_the_model(monkeypatch):
    s, pulls = _setup(monkeypatch, {"http://ollama:11434": [], "http://host.docker.internal:11434": ["qwen2.5:3b"]})
    assert r.resolve_ollama() == "http://host.docker.internal:11434"
    assert s.ollama_base_url == "http://host.docker.internal:11434" and pulls == []


def test_pulls_the_model_when_no_ollama_has_it(monkeypatch):
    s, pulls = _setup(monkeypatch, {"http://ollama:11434": ["llama3:latest"]})
    assert r.resolve_ollama() == "http://ollama:11434"
    assert pulls == [("http://ollama:11434", "qwen2.5:3b")]


def test_no_ollama_reachable(monkeypatch):
    _setup(monkeypatch, {})
    assert r.resolve_ollama() is None
