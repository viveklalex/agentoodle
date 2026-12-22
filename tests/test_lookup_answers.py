"""Facts the model cannot know are read from the web, and an answer never cites a page nobody opened."""
import json

import pytest

from agentoodle.llm import decider
from agentoodle.web import service as web


def _setup(monkeypatch, needs_lookup, replies, results):
    replies = list(replies)
    seen = {"searches": [], "notes": []}

    class Fake:
        async def chat(self, messages, response_format=None, **_):
            if response_format is decider._CLAIM_SCHEMA:
                return {"content": json.dumps({"reply_says": "x", "kind": "text"})}
            if response_format is decider._PROOF_SCHEMA:
                seen["notes"].append(messages[0]["content"])
                answer = replies.pop(0)
                return {"content": json.dumps({"proof": ["Widget 7.1 was released"] if answer else [], "answer": answer})}
            if response_format:
                return {"content": json.dumps({"judgements": {"needs_lookup": needs_lookup}, "intent": "answer", "reason": "r",
                                               "confidence": 0.9, "lookup_query": "widget latest version"})}
            seen["notes"].append(messages[0]["content"])
            return {"content": replies.pop(0)}

    async def search(query, n=8, subject="", **_):
        seen["searches"].append(query)
        return {"ok": bool(results), "engine": "t", "results": results}

    async def fetch(url, max_chars=6000, **_):
        return {"ok": True, "url": url, "text": "Widget 7.1 was released in May."}

    monkeypatch.setattr(decider, "OllamaClient", Fake)
    monkeypatch.setattr(web, "web_search", search)
    monkeypatch.setattr(web, "web_fetch", fetch)
    return seen


PAGE = [{"title": "Widget", "url": "https://widget.test/news", "snippet": "s"}]


@pytest.mark.asyncio
async def test_a_changing_fact_is_answered_from_pages_read_now(monkeypatch):
    seen = _setup(monkeypatch, True, ["Widget 7.1 (https://widget.test/news)."], PAGE)
    d = await decider.decide_intent("which widget version is current?", [], "", {})
    assert d.intent == "answer" and "7.1" in d.reply and seen["searches"] == ["widget latest version"]
    assert "Widget 7.1 was released in May." in seen["notes"][0] and d.hints["lookup"]["pages"] == ["https://widget.test/news"]


@pytest.mark.asyncio
async def test_a_remembered_link_triggers_a_real_lookup_and_invented_links_are_removed(monkeypatch):
    seen = _setup(monkeypatch, False, ["See https://made.up/page", "See https://made.up/other", "Still https://made.up/other."], PAGE)
    d = await decider.decide_intent("what is a widget?", [], "", {})
    assert seen["searches"] and "made.up" not in d.reply and "link removed" in d.reply


@pytest.mark.asyncio
async def test_links_the_person_gave_are_fine_and_no_results_becomes_a_job(monkeypatch):
    seen = _setup(monkeypatch, False, ["Your link https://mine.test/a is a blog."], PAGE)
    assert (await decider.decide_intent("what is https://mine.test/a ?", [], "", {})).intent == "answer" and not seen["searches"]
    _setup(monkeypatch, True, [], [])
    assert (await decider.decide_intent("latest widget version?", [], "", {})).intent == "job"


@pytest.mark.asyncio
async def test_an_old_wrong_answer_in_memory_is_no_proof(monkeypatch):
    """Seen live: an invented version and link was remembered and came back as the source of the next answer."""
    old = "Widget 3 is the latest: https://made.up/page"
    seen = _setup(monkeypatch, False, ["Widget 3, see https://made.up/page", "Widget 7.1 (https://widget.test/news)."], PAGE)
    d = await decider.decide_intent("which widget?", [{"role": "assistant", "content": old}], "", {}, recall=old)
    assert seen["searches"] and "7.1" in d.reply and "made.up" not in d.reply


@pytest.mark.asyncio
async def test_the_separate_check_sends_a_changing_fact_to_the_web(monkeypatch):
    seen = _setup(monkeypatch, False, ["Widget 7.1 (https://widget.test/news)."], PAGE)

    async def changing(prompt, history, model):
        return True, "one_fact", "widget newest", {}
    monkeypatch.setattr(decider, "_changes_over_time", changing)
    d = await decider.decide_intent("newest widget?", [], "", {})
    assert seen["searches"] == ["widget newest"] and "7.1" in d.reply


@pytest.mark.asyncio
async def test_the_official_page_answers_when_no_search_engine_does(monkeypatch):
    _setup(monkeypatch, False, ["Widget 7.1 (https://widget.test/official)."], [])

    async def changing(prompt, history, model):
        return True, "one_fact", "widget newest", {"pages": ["https://widget.test/official"]}
    monkeypatch.setattr(decider, "_changes_over_time", changing)
    d = await decider.decide_intent("newest widget?", [], "", {})
    assert d.intent == "answer" and "7.1" in d.reply and d.hints["lookup"]["pages"] == ["https://widget.test/official"]


@pytest.mark.asyncio
async def test_a_figure_no_page_holds_is_never_answered(monkeypatch):
    """Seen live: a version number was made up while real pages were in front of the model."""
    seen = _setup(monkeypatch, True, ["It is 9.4.", "Widget 7.1 is current."], PAGE)
    d = await decider.decide_intent("which widget version is current?", [], "", {})
    assert "7.1" in d.reply and "9.4" in seen["notes"][1]                     # refused once, told why, then right
    _setup(monkeypatch, True, ["It is 9.4.", "It is 9.5."], PAGE)
    d = await decider.decide_intent("which widget version is current?", [], "", {})
    assert d.intent == "job" and not d.reply
    _setup(monkeypatch, True, [""], PAGE)                                    # the pages do not say
    assert (await decider.decide_intent("which widget version is current?", [], "", {})).intent == "job"


@pytest.mark.asyncio
async def test_the_source_is_named_by_the_platform(monkeypatch):
    _setup(monkeypatch, True, ["Widget 7.1 is current."], PAGE)
    assert "(https://widget.test/news)" in (await decider.decide_intent("which widget version is current?", [], "", {})).reply


def test_a_fact_far_down_a_long_page_is_read():
    page = "\n".join(f"line {i} about gears and other machines of the old factory" for i in range(900))
    page = page.replace("line 700 about", "Stable release 7.1 for")
    text = web.relevant(page, "latest stable release of widget", 4000)
    assert "Stable release 7.1" in text and text.startswith("line 0") and len(text) <= 4000


def test_a_quote_may_differ_in_a_word_but_must_be_on_the_page():
    page = "Intro. " * 60 + "\n3.15\nbugfix\nDownload\n2026-10-09\nPEP 790\n" + "PEP 750: Template strings\nTemplate strings are a new mechanism for custom processing.\n" + "Outro. " * 60
    assert "3.15" in decider._quoted(page, ["Python 3.15 bugfix Download 2026-10-09 PEP 790"])[0]        # one word put before it
    assert "PEP 750" in decider._quoted(page, ["Template strings are a new mechanism"])[0]                 # the heading right above counts
    assert decider._quoted(page, ["Python 3.13 is the latest stable release of all", "strings", ""]) == []


@pytest.mark.asyncio
async def test_that_a_page_does_not_tell_it_is_no_answer(monkeypatch):
    class Model:
        async def chat(self, *_a, **_k):
            return {"content": json.dumps({"proof": ["Widget 7.1 was released"], "answer": "The page does not tell the price.", "answer_gives": "only_that_it_is_missing"})}

    monkeypatch.setattr(decider, "OllamaClient", Model)
    page = {**PAGE[0], "page": {"ok": True, "text": "Widget 7.1 was released in May."}}
    assert await decider._from_page("what does a widget cost?", [], page, "widget price", "m") == ""
