"""Model registry: any provider/model, roles switch where calls go, keys only by env name, shared rate budget."""
import pytest

from agentoodle.llm import llamacpp, registry


def _data():
    return {"providers": [{"id": "nvidia", "adapter": "openai", "base_url": "https://integrate.api.nvidia.com/v1",
                           "api_key_env": "NVIDIA_API_KEY", "requests_per_minute": 44}],
            "models": [{"provider": "nvidia", "name": "nvidia/nemotron-x", "kinds": ["chat", "reasoning", "tools"], "ctx": 0,
                        "extra": {"reasoning_budget": 1024}},
                       {"provider": "nvidia", "name": "nvidia/embed-x", "kinds": ["embedding"], "extra": {"input_type": "passage"}}],
            "roles": {"main": {"provider": "nvidia", "model": "nvidia/nemotron-x"}}}


@pytest.fixture
def reg(monkeypatch):
    data = _data()
    monkeypatch.setattr(registry, "_cache", (1e18, data))
    yield data
    registry._apply(registry.empty())


def test_registered_model_goes_to_its_provider_with_the_key_from_env(reg, monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", "k-test")
    t = registry.target_for("nvidia/nemotron-x")
    assert t.provider == "nvidia" and t.rpm == 44
    assert t.url("chat/completions") == "https://integrate.api.nvidia.com/v1/chat/completions"
    assert t.headers()["Authorization"] == "Bearer k-test"


def test_openai_body_has_model_images_and_extra_fields(reg):
    t = registry.target_for("nvidia/nemotron-x")
    body = llamacpp.to_openai({"model": t.model, "messages": [{"role": "user", "content": "look", "images": ["QUJD"]}],
                               "options": {"num_predict": 50}}, t)
    assert body["model"] == "nvidia/nemotron-x" and body["reasoning_budget"] == 1024
    parts = body["messages"][0]["content"]
    assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,QUJD")


def test_role_choice_moves_the_main_model_and_clearing_restores_env(reg):
    from agentoodle.config import get_settings
    s = get_settings()
    before = registry._env_defaults.get("ollama_model", s.ollama_model)
    registry._apply(reg)
    assert s.ollama_model == "nvidia/nemotron-x"
    registry._apply(registry.empty())
    assert s.ollama_model == before


def test_provider_cannot_send_platform_secrets():
    assert registry.env_name_ok("NVIDIA_API_KEY")
    assert not registry.env_name_ok("API_KEY") and not registry.env_name_ok("DATABASE_URL")
    assert registry.env_name_ok("nvidia_llm_key") and not registry.env_name_ok("api_key")
    assert not registry.env_name_ok("APP_MYSQL_ADMIN_PASSWORD") and not registry.env_name_ok("bad name")


def test_rate_budget_is_shared_and_background_calls_leave_room(monkeypatch):
    monkeypatch.setattr(registry, "_local", {})
    import agentoodle.db as dbmod
    monkeypatch.setattr(dbmod, "SessionLocal", None)          # no database: the in-process window is used
    took = [registry._try_take("p", 10, "low") for _ in range(8)]
    assert took[:6] == [0.0] * 6 and took[6] > 0               # low priority stops at 60 % of the budget
    assert registry._try_take("p", 10, "high") == 0.0          # a person waiting still gets through


def test_embedding_vectors_of_different_models_never_match():
    from agentoodle.llm.embeddings import cosine
    assert cosine([1.0, 0.0], [1.0, 0.0, 0.0]) == 0.0
    assert cosine([1.0, 0.0], [1.0, 0.0]) == 1.0


def test_one_choice_moves_every_call_and_never_goes_back_to_a_local_server(reg):
    assert registry.target_for("some-old-model:8b").model == "nvidia/nemotron-x"     # a name saved on an agent earlier
    for role in ("plan", "decision", "critic"):
        assert registry.role_target(role).model == "nvidia/nemotron-x"
    assert registry.role_target("embedding").model == "nvidia/embed-x"               # same provider, can embed
    assert registry.role_target("vision") is None and not registry.local_default_allowed()
    used = registry.usage(reg)
    assert used["llamacpp"] == [] and used["ollama"] == [] and "vision" not in used["nvidia"]


def test_a_model_the_provider_refuses_has_a_stand_in_and_is_asked_again(reg, monkeypatch):
    monkeypatch.setattr(registry, "_refused", {})
    chosen = registry.target_for("nvidia/nemotron-x")
    assert registry.refused(chosen) is False and registry.target_for("nvidia/nemotron-x").model == "nvidia/nemotron-x"      # nobody can stand in
    reg["models"] += [{"provider": "nvidia", "name": "nvidia/small", "kinds": ["chat"]}, {"provider": "nvidia", "name": "nvidia/good", "kinds": ["chat", "tools", "reasoning"]}]
    assert registry.refused(chosen) is True
    assert registry.target_for("nvidia/nemotron-x").model == registry.role_target("plan").model == registry.target_for("old:8b").model == "nvidia/good"
    assert registry.role_target("embedding").model == "nvidia/embed-x"
    monkeypatch.setattr(registry.time, "time", lambda now=registry.time.time(): now + registry.ASK_AGAIN + 5)
    assert registry.target_for("nvidia/nemotron-x").model == "nvidia/nemotron-x"
    assert registry.reader_for("nvidia/nemotron-x").model == "nvidia/good"          # asked again, but what is read is still measured for who reads it
    registry.answered(chosen)
    assert registry.reader_for("nvidia/nemotron-x").model == "nvidia/nemotron-x"


def test_a_role_keeps_its_own_choice(reg):
    reg["models"].append({"provider": "ollama", "name": "small:1b", "kinds": ["chat"]})
    reg["roles"]["decision"] = {"provider": "ollama", "model": "small:1b"}
    assert registry.role_target("decision").provider == "ollama"
    assert registry.usage(reg)["ollama"] == ["decision"]


def test_startup_does_not_pull_a_remote_model_into_ollama(reg, monkeypatch):
    from agentoodle.llm import ollama_resolve
    monkeypatch.setattr(registry, "load", lambda fresh=False: reg)
    monkeypatch.setattr(ollama_resolve, "_models", lambda url: pytest.fail("Ollama must not be asked"))
    assert ollama_resolve.resolve_ollama() is None


def test_llamacpp_only_fields_are_not_sent_to_other_providers(reg):
    t = registry.target_for("nvidia/nemotron-x")
    body = llamacpp.to_openai({"model": t.model, "messages": [], "think": True,
                               "options": {"num_predict": 100, "repeat_penalty": 1.2}}, t)
    assert "repeat_penalty" not in body and body["max_tokens"] > 100


@pytest.mark.asyncio
async def test_a_call_with_an_old_model_name_asks_the_chosen_provider_for_the_chosen_model(reg, monkeypatch):
    from agentoodle.llm.ollama import OllamaClient
    seen = {}

    async def fake(client, base_url, payload, on_text=None, target=None):
        seen.update(model=payload["model"], url=target.url("chat/completions"))
        return {"message": {"content": "ok"}, "model": payload["model"]}

    monkeypatch.setattr(llamacpp, "request", fake)
    monkeypatch.setattr(registry, "_try_take", lambda *a: 0.0)
    await OllamaClient().chat([{"role": "user", "content": "hi"}], model="qwen3:4b")
    assert seen == {"model": "nvidia/nemotron-x", "url": "https://integrate.api.nvidia.com/v1/chat/completions"}


def test_registry_api_registers_uses_and_never_returns_the_key(monkeypatch):
    from fastapi.testclient import TestClient
    from agentoodle.db import Base, engine
    from agentoodle.main import app
    from agentoodle.security import require_api_key
    Base.metadata.create_all(engine)
    monkeypatch.setenv("my_llm_key", "secret-value")
    app.dependency_overrides[require_api_key] = lambda: None
    c, base = TestClient(app), "/api/v1/settings/registry"
    try:
        assert c.put(f"{base}/providers", json={"id": "cloud", "base_url": "https://x.test/v1", "api_key_env": "api_key"}).status_code == 400
        assert c.put(f"{base}/providers", json={"id": "cloud", "base_url": "https://x.test/v1", "api_key_env": "my_llm_key", "requests_per_minute": 44}).status_code == 200
        assert c.post(f"{base}/use", json={"provider": "cloud", "model": "m"}).status_code == 400          # not registered yet
        assert c.put(f"{base}/models", json={"provider": "cloud", "name": "m"}).status_code == 200
        assert c.post(f"{base}/use", json={"provider": "cloud", "model": "m"}).json()["effective"]["plan"]["model"] == "m"
        registry._cache = (1e18, registry._cache[1])
        assert c.delete(f"{base}/providers/cloud").status_code == 400                                      # still in use
        assert "secret-value" not in c.get(base).text
    finally:
        app.dependency_overrides.pop(require_api_key, None)
        registry._cache = (0.0, registry.empty())
        registry._apply(registry.empty())


def test_while_a_service_refuses_one_tries_for_all_and_who_talks_goes_first(monkeypatch):
    """Thirteen background questions that each asked again every few seconds kept the service refusing, and the person waited (2027-01-02)."""
    from test_conversation import PlatformSession  # noqa: F401 - makes the tables

    import agentoodle.db as dbmod
    from agentoodle.models import PlatformSetting

    clock = [1000.0]
    monkeypatch.setattr(registry, "_own_session_ok", lambda: True)
    monkeypatch.setattr(dbmod, "SessionLocal", PlatformSession)
    monkeypatch.setattr(registry.time, "time", lambda: clock[0])
    dbmod.Base.metadata.create_all(PlatformSession.kw["bind"])
    with PlatformSession() as db:
        if row := db.get(PlatformSetting, "llm_rate:busy"):
            db.delete(row)
            db.commit()
    ask = lambda priority="low", talks=False: registry._try_take("busy", 40, priority, talks)  # noqa: E731
    assert ask() == ask() == 0.0
    registry.turned_away("busy")
    assert 2.9 < ask() <= 3.0 and ask("high", True) == 0.0                                     # who talks may always try
    clock[0] += 3.1
    assert ask() > 4                                                                            # and the others stand aside until it is answered
    clock[0] += 8
    assert ask() == 0.0 and ask() > 0                                                           # then one tries for all
    for _ in range(7):
        registry.turned_away("busy")
    clock[0] += 8.1
    assert ask() > 20 and ask("high") == 0.0                                                    # the pauses grow, but not for somebody who waits in the chat
    clock[0] += 31
    assert ask() == 0.0
    registry._taken_again("busy")
    assert ask() == ask() == 0.0
    clock[0] += 61
    for _ in range(100):                                                                        # refused because the model had no room: no call of ours was used
        assert ask("high", True) == 0.0
        registry.turned_away("busy", True)
