"""What can be clicked in a file that is read can be clicked in the file that is made from it; two documents for two purposes are not one text."""
import asyncio
import io
import json

import pytest

from agentoodle.files import pdf
from agentoodle.llm import judge
from agentoodle.orchestration import draft, handoff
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
    assert list(draft._lost("# Ann\n\nCertified Tester, level two (Verify)", {"reader": got})) == ["https://files.test/f?id=1"]
    assert draft._lost("Certified Tester, level two [Verify](https://files.test/f?id=1)", {"reader": got}) == {}
    assert draft._lost("Only about something else", {"reader": got}) == {}                # what is left out on purpose needs no link


def test_an_address_typed_with_a_wrong_letter_becomes_the_real_one():
    real, page = "https://files.test/d/7AbC_42qWertz91uioP/view?u=1", "https://files.test/list/page/1"
    given = {"reader": f"Certified Tester (Verify) <{real}>\nThe list {page}"}
    text, put = draft.with_lost_links("- Certified Tester [(Verify)](https://files.test/d/7AbC_42qWerTz91uioP/view?u=1)", given)
    assert text == f"- Certified Tester [(Verify)]({real})" and put == [real]
    for other in ("https://files.test/list/page/2", "https://files.test/d/9QqQ_77zZzzzz00aaAA/view?u=1", real):
        assert draft._typed_right(f"See {other}", given) == (f"See {other}", [])


def test_the_next_agent_works_from_the_file_itself_when_the_result_retells_it():
    text = "\n".join(f"Fact {n}: value{n} at place{n}" for n in range(30))
    step = {"output": "There are thirty facts.", "tools_used": [{"name": "files", "arguments": {"path": "a.txt"}, "result": {"ok": True, "content": [json.dumps({"text": text})]}}]}
    for o in (step, {"output": step["output"], "tools_used": [], **handoff.kept(step)}):
        given = handoff.give({"r": o}, None)["r"]["output"]
        assert text in given and given.index("Fact 0") < given.index("There are thirty facts.")
    assert handoff.give({"r": {**step, "output": text}}, None)["r"]["output"] == text                     # it is there already
    big = {**step, "tools_used": [{**step["tools_used"][0], "result": {"ok": True, "content": [text * 40]}}]}
    assert handoff.give({"r": big}, None)["r"]["output"] == step["output"]                                # too long to go along


def test_with_one_reader_lost_links_are_still_put_back_and_nobody_is_asked():
    lines = [f"Point {i}: the pump of house {i} was checked in spring and runs at the pressure that was agreed" for i in range(1, 9)]
    source = "\n".join([*lines, "Certificate of the pump test (Proof) <https://files.test/f?id=1>"])
    text = "\n\n".join([*lines, "Certificate of the pump test"])
    call, mended = asyncio.run(draft.before_saving("document_write", {"title": "Pumps", "format": "pdf", "markdown": text}, {"reader": source}, []))
    assert "https://files.test/f?id=1" in call["markdown"] and len(mended) == 1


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


def test_a_document_with_a_bare_name_goes_to_the_persons_folder():
    from agentoodle.tools.gateway import what_is_written
    place = lambda p, **k: what_is_written("document_write", {"title": "A plan", "markdown": "# A plan\n\ntext", "path": p, **k})[0]  # noqa: E731
    assert place("plan.pdf") == place("./plan.pdf") == place("outputs/plan.pdf") == "outputs/plan.pdf"
    assert place("trips/plan.md", format="pdf") == "outputs/trips/plan.pdf" and place("") == "outputs/A_plan.md"
    assert place("C:/Users/x/plan.pdf") == "C:/Users/x/plan.pdf" and place("../plan.pdf") == "../plan.pdf"
    assert what_is_written("workspace_write", {"path": "notes.md", "content": "x"})[0] == "notes.md"


def test_a_document_holds_what_the_agent_wrote_and_nothing_else():
    """A letter to a manager began with its own file name (2026-12-25)."""
    from agentoodle.tools.gateway import what_is_written

    place, text = what_is_written("document_write", {"title": "Leave_Application_5_January", "markdown": "25 December 2026\n\nDear Sir,", "format": "docx"})
    assert place == "outputs/Leave_Application_5_January.docx" and text.startswith("25 December 2026") and "Leave_Application" not in text
