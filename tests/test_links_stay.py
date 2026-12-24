"""What can be clicked in a file that is read can be clicked in the file that is made from it; two documents for two purposes are not one text."""
import asyncio
import io
import json

import pytest

from agentoodle.files import pdf
from agentoodle.llm import judge
from agentoodle.orchestration import draft, handoff, proof
from agentoodle.tools.documents import with_links

pymupdf = pytest.importorskip("pymupdf")


def test_the_address_behind_a_word_comes_with_the_text():
    doc = pymupdf.open()
    page = doc.new_page()
    for y, words, uri in ((100, "example.org/ann", "https://example.org/ann"), (130, "(Proof)", "https://files.test/f?id=1"), (160, "ann@example.org", "mailto:ann@example.org")):
        page.insert_text((72, y), words)
        page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(70, y - 12, 72 + pymupdf.get_text_length(words), y + 3), "uri": uri})
    page.insert_text((72, 190), "Nothing here")
    text, pages = pdf.read(io.BytesIO(doc.tobytes()))
    assert pages == 1 and "https://example.org/ann" in text and "(Proof) <https://files.test/f?id=1>" in text
    assert text.count("ann@example.org") == 1 and "Nothing here" in text


def test_plain_addresses_become_links_and_names_do_not():
    out = with_links("github.example.org/ann | ann@example.org | (Proof) <https://f.test/1?x=2> and https://www.a.test/b. Node.js, CI/CD, 3.1.2, `a.bb.cc`, [z](https://q.test)")
    assert "[github.example.org/ann](https://github.example.org/ann)" in out and "[ann@example.org](mailto:ann@example.org)" in out
    assert "[(Proof)](https://f.test/1?x=2)" in out and "[a.test/b](https://www.a.test/b)." in out
    assert "Node.js, CI/CD, 3.1.2, `a.bb.cc`, [z](https://q.test)" in out and with_links(out) == out


def _which(monkeypatch, pick):
    async def which(question, kinds, texts, **k):
        return [pick(t) for t in texts]
    monkeypatch.setattr(judge, "which", which)
    monkeypatch.setattr(draft, "which", which)


def test_the_same_text_under_another_purpose_is_sent_back(monkeypatch):
    text = "\n".join(f"Line {i} about the experience of Ann with topic {i}" for i in range(30))
    saved = [{"name": "document_write", "arguments": {"title": "Ann - Firm A", "format": "pdf", "markdown": text}, "result": {"ok": True}}]
    _which(monkeypatch, lambda t: "meant_for" if "Firm B" in t.replace("_", " ") else "form")
    assert "word for word" in asyncio.run(draft.twin("Ann - Firm B.pdf", text, saved))[0]
    assert asyncio.run(draft.twin("Ann - Firm A backup.pdf", text, saved)) == []
    other = "\n".join(f"Line {i} for firm B with other words {i}" for i in range(12)) + text[600:]
    assert asyncio.run(draft.twin("Ann - Firm B.pdf", other, saved)) == []


def test_what_was_found_and_not_mentioned_is_named(monkeypatch):
    rows = [{"url": f"https://j.test/{i}", "title": f"Position number {i}", "text": "x"} for i in range(5)]
    _which(monkeypatch, lambda t: "why_not" if "far" in t else "none" if "taken" in t else "does_not" if "number 4" in t else "belongs")

    class Client:
        rows, reason = True, ""

        async def chat(self, *a, **k):
            import json
            return {"content": json.dumps({"found_are": "jobs", "wanted": "jobs", "rows": self.rows, "speaks_of_them": self.reason})}
    c = Client()
    run = lambda answer: asyncio.run(proof.passed_over(c, None, "Collect the positions", answer, rows))  # noqa: E731
    assert len(run("Found: https://j.test/0 and https://j.test/1")) == 2
    assert run("\n".join(r["url"] for r in rows)) == []
    c.reason = "the others are too far away"
    assert run("Only https://j.test/0; the others are too far away.") == [] and len(run("Only https://j.test/0")) == 3        # words that stand nowhere are no reason
    # the same words said of two links that the answer names itself are no reason for the others
    judge_which = judge.which
    async def of_others(question, kinds, texts, **k):
        return ["others"] * len(texts) if "these" in kinds else await judge_which(question, kinds, texts, **k)
    monkeypatch.setattr(judge, "which", of_others)
    assert len(run("Only https://j.test/0; the others are too far away.")) == 3
    monkeypatch.setattr(judge, "which", judge_which)
    c.reason = "all that fit were taken in"
    assert len(run("Only https://j.test/0; all that fit were taken in.")) == 3
    calls = [{"name": "web_collect", "result": {"ok": True, "items": [{**r, "date": "2026-12-23T10:00", "facts": {"org": "Mill"}} for r in rows]}}]
    c.reason = ""
    whole = asyncio.run(proof.all_found(c, None, "Collect the positions", "Only https://j.test/0", calls))
    assert whole.startswith("Only") and "- Position number 2 | Mill | 2026-12-23 10:00 | https://j.test/2" in whole and "number 4" not in whole
    c.rows, c.reason = False, ""
    assert run("Five.") == [] and asyncio.run(proof.all_found(c, None, "How many?", "Five.", calls)) == "Five."


def test_entries_handed_on_as_text_are_found_again():
    rows = [{"url": f"https://j.test/{i}", "title": f'A "good" one {i}', "text": "words " * 50, "date": "2026-12-23"} for i in range(3)]
    got = handoff.laid_out("Some answer\n" + handoff.written(rows, 3000))
    assert [(g["url"], g["title"]) for g in got] == [(r["url"], r["title"]) for r in rows]


def test_a_link_that_a_step_left_out_goes_on_with_its_result_and_is_missed_in_the_document():
    read = {"name": "files", "arguments": {"path": "C:/a.pdf", "action": "read"},
            "result": {"ok": True, "content": ['{"text": "ANN\\nCertified Tester level two (Verify) <https://files.test/f?id=1>\\nTool Ball https://code.test/ball\\nplain line"}']}}
    step = {"output": "Ann is a Certified Tester level two and made the Tool Ball, see https://code.test/ball", "tools_used": [read]}
    kept = {"output": step["output"], "tools_used": [], **handoff.kept(step)}                  # as saved, or for one run per item
    for o in (step, kept):
        got = handoff.give({"reader": o}, None)["reader"]["output"]
        assert "Certified Tester level two (Verify) <https://files.test/f?id=1>" in got and got.count("code.test/ball") == 1
    lost = draft.lost_links("# Ann\n\nCertified Tester, level two (Verify)", {"reader": got})
    assert len(lost) == 1 and "https://files.test/f?id=1" in lost[0]
    assert draft.lost_links("Certified Tester, level two [Verify](https://files.test/f?id=1)", {"reader": got}) == []
    assert draft.lost_links("Only about something else", {"reader": got}) == []                # what is left out on purpose needs no link


def test_the_next_agent_works_from_the_file_itself_when_the_result_retells_it():
    text = "\n".join(f"Fact {n}: value{n} at place{n}" for n in range(30))
    step = {"output": "There are thirty facts.", "tools_used": [{"name": "files", "arguments": {"path": "a.txt"}, "result": {"ok": True, "content": [json.dumps({"text": text})]}}]}
    for o in (step, {"output": step["output"], "tools_used": [], **handoff.kept(step)}):
        assert text in handoff.give({"r": o}, None)["r"]["output"]
    assert handoff.give({"r": {**step, "output": text}}, None)["r"]["output"] == text                     # it is there already
    big = {**step, "tools_used": [{**step["tools_used"][0], "result": {"ok": True, "content": [text * 40]}}]}
    assert handoff.give({"r": big}, None)["r"]["output"] == step["output"]                                # too long to go along


def test_one_other_sentence_does_not_make_another_document(monkeypatch):
    text = "\n".join(f"Line {i} about the experience of Ann with topic {i}" for i in range(40))
    others = [{"name": "document_write", "arguments": {"title": "Ann - Firm A", "format": "pdf", "markdown": text}, "result": {"ok": True}}]
    _which(monkeypatch, lambda t: "meant_for")
    args = {"title": "Ann - Firm B", "format": "pdf", "markdown": text + "\nShe is keen on firm B."}
    assert asyncio.run(draft.twin("Ann - Firm B.pdf", args["markdown"], others)) and "nearly" in asyncio.run(draft.twin("Ann - Firm B.pdf", args["markdown"], others))[0]
    lines = text.splitlines()
    assert asyncio.run(draft.twin("Ann - Firm B.pdf", "\n".join(lines[22:] + lines[:22]), others)) == []            # another order is another document


def test_an_own_earlier_draft_is_not_another_ones_document(monkeypatch):
    text = "\n".join(f"Line {i} about the experience of Ann with topic {i}" for i in range(40))
    saved = [{"name": "workspace_write", "arguments": {"path": f"{n}.md", "content": text}, "result": {"ok": True}} for n in ("FirmB_Ann", "Firm_A_Ann", "FirmB_Ann_v2")]
    _which(monkeypatch, lambda t: "this_task" if "SAVED: FirmB" in t else "another")
    look = lambda have: asyncio.run(draft.twin("Ann - Firm B.pdf", text, have, part="Make a resume.\nYour item: Firm B"))  # noqa: E731
    assert look([saved[0], saved[2]]) == []                                                            # its own, from before the restart
    assert "Firm_A_Ann" in look(saved)[0]                                                              # another's is found, also when an own one was saved later


def test_with_one_reader_lost_links_are_still_put_back_and_nobody_is_asked(monkeypatch):
    async def never(*a, **k):
        raise AssertionError("no question to the model here")
    monkeypatch.setattr(draft, "which", never)
    lines = [f"Point {i}: the pump of house {i} was checked in spring and runs at the pressure that was agreed" for i in range(1, 9)]
    source = "\n".join([*lines, "Certificate of the pump test (Proof) <https://files.test/f?id=1>"])
    text = "\n\n".join([*lines, "Certificate of the pump test"])
    faults, still_open, call, mended = asyncio.run(draft.before_saving("document_write", {"title": "Pumps", "format": "pdf", "markdown": text}, {"reader": source}, [], part="a report", repair_only=True))
    assert faults == [] and still_open == "" and "https://files.test/f?id=1" in call["markdown"] and len(mended) == 1


def test_a_wide_table_stays_on_the_page_and_file_names_keep_their_underscores(tmp_path):
    from agentoodle.tools import documents
    pytest.importorskip("markdown")
    made: dict = {}
    exec(documents._PDF, made)  # noqa: S102 - the code that runs in the sandbox, run here
    save = lambda text: made["run"](documents.with_lines(documents.with_links(text)), str(out))  # noqa: E731
    place = "C:/Users/ann/Documents/Reports_and_more/Offer_for_-_Miller_and_Sons_-_Pumps_for_the_new_station_2026_final_version.pdf"
    row = f"| 1 | Pump station engineer | Miller Connectivity Partners | Bangalore, Karnataka | 23 Dec 2026 | https://pumps.example.org/{'x' * 60} | {place} |"
    text = "# Offers\n\n| # | Title | Firm | Place | Date | Link | File |\n|---|---|---|---|---|---|---|\n" + row
    out = tmp_path / "offers.pdf"
    save(text)
    page = pymupdf.open(out)[0]
    assert max(w[2] for w in page.get_text("words", flags=0)) < page.rect.width
    assert place in page.get_text(flags=0).replace("\n", "").replace(" ", "")
    out = tmp_path / "letter.pdf"
    save("# Letter\n\nShort _text_ only")
    page = pymupdf.open(out)[0]
    assert page.rect.width < page.rect.height and "Short text only" in page.get_text()
