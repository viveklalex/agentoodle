"""Reading a picture is an extra: a vision model that is down never fails the job, and its text really is returned."""
import pytest

from agentoodle.llm.ollama import OllamaClient, OllamaError


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(OllamaClient, "_vision_down_until", 0.0)
    c = OllamaClient()

    async def model():
        return "see:1b"

    monkeypatch.setattr(c, "vision_model", model)
    return c


@pytest.mark.asyncio
async def test_a_vision_model_that_is_down_is_skipped_and_rests(client, monkeypatch):
    tries = []

    async def down(**_):
        tries.append(1)
        raise OllamaError("HTTP 503")

    monkeypatch.setattr(client, "chat", down)
    assert await client.read_images(["QUJD"]) is None
    assert await client.read_images(["QUJD"]) is None and len(tries) == 1


@pytest.mark.asyncio
async def test_what_the_vision_model_reads_is_returned(client, monkeypatch):
    async def ok(**_):
        return {"role": "assistant", "content": "Example Domain"}      # the shape chat() really returns

    monkeypatch.setattr(client, "chat", ok)
    assert await client.read_images(["QUJD"]) == "[see:1b] Example Domain"
