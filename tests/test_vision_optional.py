"""Reading a picture is an extra: a vision model that is down never fails the job, and its text really is returned."""
import pytest

from agentoodle.llm.ollama import OllamaClient, OllamaError


@pytest.fixture
def client(monkeypatch):
    c = OllamaClient()

    async def model():
        return "see:1b"

    monkeypatch.setattr(c, "vision_model", model)
    return c


@pytest.mark.asyncio
async def test_a_vision_model_that_is_down_never_fails_the_job_and_is_asked_again(client, monkeypatch):
    tries = []

    async def down(**_):
        tries.append(1)
        raise OllamaError("HTTP 503")

    monkeypatch.setattr(client, "chat", down)
    monkeypatch.setattr("agentoodle.llm.ocr.shutil.which", lambda name: None)
    assert await client.read_images(["QUJD"]) is None
    assert await client.read_images(["QUJD"]) is None and len(tries) == 2      # it used to rest for two minutes after one refusal (2026-12-25)


@pytest.mark.asyncio
async def test_what_the_vision_model_reads_is_returned(client, monkeypatch):
    async def ok(**_):
        return {"role": "assistant", "content": "Example Domain"}      # the shape chat() really returns

    monkeypatch.setattr(client, "chat", ok)
    assert await client.read_images(["QUJD"]) == "[see:1b] Example Domain"


@pytest.mark.asyncio
async def test_while_no_model_sees_the_words_of_the_picture_come_with_their_places(client, monkeypatch):
    from agentoodle.llm import ocr

    async def down(**_):
        raise OllamaError("HTTP 503")

    head = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
    tsv = "\n".join([head, "4\t1\t1\t1\t1\t0\t30\t90\t80\t12\t-1\t", "5\t1\t1\t1\t1\t1\t30\t90\t40\t12\t96\tNet", "5\t1\t1\t1\t1\t2\t75\t90\t35\t12\t95\tsales",
                      "5\t1\t2\t1\t1\t1\t30\t20\t60\t15\t91\tDashboard"])
    monkeypatch.setattr(client, "chat", down)
    monkeypatch.setattr(ocr.shutil, "which", lambda name: name)
    monkeypatch.setattr(ocr, "_words", lambda image: ocr._lines(tsv))
    said = await client.read_images(["QUJD"])
    assert said.index("(30,20)-(90,35): Dashboard") < said.index("(30,90)-(110,102): Net sales") and "without a model that sees" in said


@pytest.mark.asyncio
async def test_the_eyes_on_this_computer_are_woken_ahead_and_a_hosted_one_is_not_called_for_nothing(client, monkeypatch):
    from types import SimpleNamespace

    from agentoodle.llm import ollama

    asked, here = [], [True]

    async def once(messages, model, tools, temperature, form, max_tokens, *rest):
        asked.append((model, max_tokens))
        return {"content": ""}

    async def name():
        return "eyes"
    monkeypatch.setattr(client, "vision_model", name)
    monkeypatch.setattr(client, "_chat_once", once)
    monkeypatch.setattr(ollama.registry, "target_for", lambda m: SimpleNamespace(provider="p"))
    monkeypatch.setattr(ollama.registry, "provider", lambda pid, data=None: {"local": here[0]})
    await client.wake_eyes()
    assert asked == [("eyes", 1)]
    here[0] = False
    await client.wake_eyes()
    assert len(asked) == 1

    async def down(*a):
        raise RuntimeError("not running")
    here[0] = True
    monkeypatch.setattr(client, "_chat_once", down)
    await client.wake_eyes()                    # never costs the job anything


def test_a_window_comes_to_the_front_only_when_that_was_said_in_so_many_words():
    from agentoodle.orchestration import desktop_loop as dl

    assert "stays there" in dl.TIDY and "front_asked_with" in dl.TIDY and "it needs them now" not in dl.TIDY and "show" not in dl.TIDY_SCHEMA["properties"]["places"]["items"]["properties"]
