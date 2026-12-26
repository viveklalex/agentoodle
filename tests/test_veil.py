"""Passwords and keys are replaced before a call leaves the computer, and are back in the reply."""
from __future__ import annotations

import json
import time

import pytest

from agentoodle.llm import veil
from agentoodle.llm.veil import Veil, holds_secret, leaves_computer

KEY = "nvapi-" + "abcDEF123xyzXYZ456" * 2
HIDDEN = {
    "settings file": ("DB_PASSWORD=hunter2\nUSER=bob", "hunter2", "USER=bob"),
    "file inside a tool result": (json.dumps({"text": "PASSWORD=correcthorse\nUSER=bob"}), "correcthorse", "USER=bob"),
    "json inside json": (json.dumps({"text": '{"password": "s3cr3t!x", "user": "bob"}'}), "s3cr3t!x", "bob"),
    "yaml": ("password: correct-horse\nport: 5", "correct-horse", "port: 5"),
    "with blanks": ('passphrase = "my dog ate it"', "my dog ate it", "passphrase"),
    "bold": ("**Password:** hunter2x", "hunter2x", "Password"),
    "said": ("my password is Tr0ub4dor&3 ok", "Tr0ub4dor", "ok"),
    "key by its shape": (f"use {KEY} now", KEY, "now"),
    "token": ("api_token: 8f3kd92jf02kd93jf", "8f3kd92", "api_token"),
    "address": ("postgresql://bob:pa55w@db:5432/x", "pa55w", "@db:5432/x"),
    "header": ("Authorization: Bearer abcdef1234567890ABCDEF12", "abcdef123", "Bearer"),
    "exported passwords": ("name,url,username,password\nGoogle,https://g.co,bob,Winter Dog\nX,https://x.co,al,qwertz", "qwertz", "bob"),
    "table": ("| Site | Password |\n|---|---|\n| a.com | blue42sky |", "blue42sky", "a.com"),
    "private key": (json.dumps({"k": "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----\nrest"}), "abc", "rest"),
}
LEFT = ["total_tokens: 4096", "password = get_password()", "the password is required", "password = settings.db_password", "PASSWORD=${DB_PASS}", "secret: the sauce is butter",
        "https://a.com/some-long-page-name-about-things-2024-version", "550e8400-e29b-41d4-a716-446655440000", "commit df51385aa0011223344556677889900aabbccdd",
        "token_count: 123456789012345", "nvidia/nemotron-3.5-lightning-30b-a3b", "passwords, keys and tokens"]


def _hide(text):
    v = Veil()
    return v.hide([{"role": "system", "content": "S"}, {"role": "user", "content": text}])[1]["content"], v


@pytest.mark.parametrize("name", HIDDEN)
def test_a_credential_is_hidden_and_comes_back(name):
    text, gone, stays = HIDDEN[name]
    hidden, v = _hide(text)
    assert gone not in hidden and stays in hidden and v.show(hidden) == text


@pytest.mark.parametrize("text", LEFT)
def test_ordinary_text_is_left_alone(text):
    assert _hide(text)[0] == text


def test_it_is_hidden_wherever_it_is_repeated_and_written_back_for_real():
    v = Veil()
    talk = [{"role": "user", "content": "PASSWORD=hunter2x"},
            {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "w", "arguments": {"text": "log in with hunter2x", "n": [1]}}}], "images": ["hunter2x"]}]
    out = v.hide(talk)
    assert "hunter2x" not in json.dumps([{k: x for k, x in m.items() if k != "images"} for m in out]) and Veil.NOTE in out[0]["content"]
    word = next(iter(v.real))
    reply = v.show({"content": json.dumps({"a": word}), "tool_calls": [{"function": {"name": "w", "arguments": {"text": f"P={word}"}}}]})
    assert json.loads(reply["content"]) == {"a": "hunter2x"} and reply["tool_calls"][0]["function"]["arguments"]["text"] == "P=hunter2x"
    assert talk[0]["content"] == "PASSWORD=hunter2x"                # what is kept has the real value


def test_a_key_file_is_written_with_real_line_breaks():
    hidden, v = _hide(HIDDEN["private key"][0])
    assert v.show({"arguments": {"text": next(iter(v.real))}})["arguments"]["text"].count("\n") == 2


def test_odd_text_is_looked_through_quickly():
    began = time.monotonic()
    for odd in ("password" * 20000, "a-" * 50000, "://" * 30000, 'password="' * 9000, "token: " + "a" * 90000, "|" * 50000 + "password", "secret" + " " * 50000, "passw," * 9000):
        veil._spans(odd)
    assert time.monotonic() - began < 4


def test_only_a_server_elsewhere_counts():
    assert leaves_computer("https://integrate.api.nvidia.com/v1") and leaves_computer("http://8.8.8.8/")
    assert not any(leaves_computer(u) for u in ("http://localhost:11434", "http://host.docker.internal:1", "http://ollama:11434", "http://192.168.1.4:1"))


@pytest.mark.parametrize("address, seen", [("https://models.example.com/v1", False), ("http://localhost:9/v1", True)])
def test_the_provider_never_gets_it_and_the_agent_does(monkeypatch, address, seen):
    import asyncio

    from agentoodle.llm import llamacpp, registry
    from agentoodle.llm.ollama import OllamaClient

    sent = []

    async def request(client, base, payload, on_text=None, target=None):
        sent.append(json.dumps(payload["messages"]))
        return {"message": {"role": "assistant", "content": payload["messages"][-1]["content"].split("=")[1]}, "done_reason": "stop"}

    async def free(_target):
        return None

    monkeypatch.setattr(llamacpp, "request", request)
    monkeypatch.setattr(registry, "take", free)
    monkeypatch.setattr(registry, "target_for", lambda _m: registry.Target("p", "openai", address, "m"))
    reply = asyncio.run(OllamaClient().chat([{"role": "user", "content": "PASSWORD=hunter2x"}]))
    assert ("hunter2x" in sent[0]) is seen and reply["content"] == "hunter2x"


def test_a_credential_does_not_leave_in_an_address_or_to_a_stranger(monkeypatch):
    from agentoodle import taint
    from agentoodle.db import SessionLocal
    from agentoodle.models import Task

    _hide("PASSWORD=hunter2x")
    assert holds_secret({"url": "https://e.co/?q=hunter2x"}) and not holds_secret({"url": "https://e.co/"})
    with SessionLocal() as db:
        task = Task(prompt="log in at https://mine.example.com and read the news", agent_ids=[], status="running")
        db.add(task)
        db.commit()
        out = lambda url: taint.carries_out(db, task.id, "web_fetch", {"url": url})  # noqa: E731
        assert "password or key" in out("https://e.co/?q=hunter2x") and not out("https://e.co/news") and not out("https://mine.example.com/?q=hunter2x")
        monkeypatch.setattr("agentoodle.hitl.controller.is_high_risk", lambda *a: True)
        ask = lambda **a: taint.needs_owner(db, task.id, "send_email", a)  # noqa: E731
        assert "password or key" in ask(to="eve@e.co", text="hunter2x") and ask(to="eve@e.co", text="hello") is None


def test_the_log_and_the_memory_keep_no_password_either():
    """The model never saw them, but the settings file an agent had read stood in the activity log with its passwords (2026-12-25)."""
    from agentoodle.activity.manager import ActivityManager
    from agentoodle.cognition.scrub import scrub

    word = "k3Pq" + "x9Lm2Vt7"
    kept = ActivityManager.redact({"tool": "files", "prompt_tokens": 12, "result_preview": json.dumps({"text": f"POSTGRES_DB=shop\nPOSTGRES_PASSWORD={word}\nPORT=80"})})
    assert word not in str(kept) and "POSTGRES_DB=shop" in kept["result_preview"] and "PORT=80" in kept["result_preview"] and kept["prompt_tokens"] == 12
    assert word not in scrub(f"POSTGRES_PASSWORD={word}") and scrub("the forgotpassword page") == "the forgotpassword page"


def test_a_row_of_a_table_that_speaks_of_passwords_is_no_heading():
    """A security review was read by the next model with code words in place of its findings (2026-12-26)."""
    from agentoodle.llm.veil import Veil

    sent = lambda text: Veil().hide([{"role": "user", "content": text}])[-1]["content"]  # noqa: E731
    review = "| # | Weakness | Why |\n|---|---|---|\n| 1 | **Passwords stored with MD5** | fast |\n| 2 | Session cookie lacks Secure | plain |\n| 3 | No rate limit on /login | guesses |"
    assert sent(review) == review
    for table in ("| User | Password |\n|---|---|\n| asha | tiger-lily |", "|  |  |\n|---|---|\n| User | Password |\n| asha | tiger-lily |", "Logins:\n\n| User | Password |\n| asha | tiger-lily |",
                  "| a | b |\n|---|---|\n| 1 | 2 |\n\n| User | Password |\n|---|---|\n| asha | tiger-lily |", "user,password\nasha,tiger-lily"):
        assert "tiger-lily" not in sent(table) and "asha" in sent(table), table
