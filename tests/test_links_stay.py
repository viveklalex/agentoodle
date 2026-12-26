"""What can be clicked in a file that is read can be clicked in the file that is made from it; two documents for two purposes are not one text."""
import io

import pytest

from agentoodle.files import pdf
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
    assert place("trips/plan.md", format="pdf") == "outputs/trips/plan.pdf" and place("") == "outputs/A plan.md"
    assert place("C:/Users/x/plan.pdf") == "C:/Users/x/plan.pdf" and place("../plan.pdf") == "../plan.pdf"
    assert what_is_written("workspace_write", {"path": "notes.md", "content": "x"})[0] == "notes.md"


def test_a_document_holds_what_the_agent_wrote_and_nothing_else():
    """A letter to a manager began with its own file name (2026-12-25)."""
    from agentoodle.tools.gateway import what_is_written

    place, text = what_is_written("document_write", {"title": "Leave_Application_5_January", "markdown": "25 December 2026\n\nDear Sir,", "format": "docx"})
    assert place == "outputs/Leave_Application_5_January.docx" and text.startswith("25 December 2026") and "Leave_Application" not in text


def test_a_document_keeps_the_name_it_was_given():
    """Letters outside English were dropped from the file name: the agent told the person of a file that was not there (2026-12-26)."""
    from agentoodle.tools.gateway import what_is_written

    name = lambda title: what_is_written("document_write", {"title": title, "markdown": "x"})[0]  # noqa: E731
    assert name("Build vs Buy — Ticketing") == "outputs/Build vs Buy — Ticketing.md" and name("यात्रा योजना") == "outputs/यात्रा योजना.md"
    assert name("Q1/Q2: what now?") == "outputs/Q1 Q2 what now.md" and name("???") == "outputs/document.md"
