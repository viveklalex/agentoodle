"""A document is read before it is saved: only what its reader should see, only what the material says, nothing essential missing."""
import asyncio

from agentoodle.orchestration import draft

NOTES = """Anna Berg, gardener
Mail anna@berg.example, telephone 0471 5550
Planted 40 apple trees for the town of Kollam in 2024 and pruned them every winter since then
Looks after the roses, hedges and lawns of three hotels by the sea with two helpers
Knows soil tests, drip watering, grafting and compost
Built two greenhouses from old windows and heats them with compost through the cold months"""
OFFER = "The hotel Palm looks for somebody who knows bonsai and orchids, with a driving licence. Send papers to the hotel Palm by May. " * 3
BODY = "\n".join(f"- {x}" for x in NOTES.splitlines())
LONG = BODY + "\n" + BODY                       # long enough to be a document


def test_the_material_is_the_text_most_lines_come_from():
    name, other = draft.made_of(LONG + "\nLoves bonsai trees", {"reader": NOTES, "finder": OFFER})
    assert name == "reader" and other == {"Loves bonsai trees": ["Loves", "bonsai"]}
    assert draft.made_of("Something else altogether\nand another thing", {"reader": NOTES})[0] == ""


def _save(args, tool="document_write", given=None):
    return asyncio.run(draft.before_saving(tool, args, given or {"reader": NOTES}, []))


def test_a_draft_data_and_code_are_not_looked_at():
    source = {"reader": NOTES + "\nPhotos of the work <https://photos.example/anna>"}
    call = {"path": "a.md", "content": LONG + "\nPhotos of the work"}
    for path in ("a.py", "draft.md", "notes.txt", "data.csv"):
        assert _save({**call, "path": path}, "workspace_write", source) == ({**call, "path": path}, [])
    assert _save({**call, "path": "a.pdf"}, "workspace_write", source)[1] and _save({"title": "Note", "markdown": "Photos of the work"}, given=source)[1] == []


def test_a_lost_link_is_put_back_where_it_belongs():
    links = "\nCertified Tree Expert (Proof) <https://proof.example/a> Certified Soil Expert (Proof) <https://proof.example/b>\nPhotos of the work <https://photos.example/anna>\nKollam by the sea | 0471 5550 | https://anna.example/me | https://trees.example/anna"
    args = {"title": "Papers", "markdown": LONG + "\n- Certified Tree Expert (Proof)\n- **Certified Soil Expert** | [Proof](https://proof.example/c)\nSee the photos of the work\nKollam by the sea | 0471 5550"}
    call, done = _save(args, given={"reader": NOTES + links})
    got = call["markdown"]
    assert len(done) == 5
    assert "Kollam by the sea | 0471 5550 | https://anna.example/me | https://trees.example/anna" in got       # an address that stands by itself is not laid under a telephone number
    assert "- [Certified Tree Expert (Proof)](https://proof.example/a)" in got and "[Certified Soil Expert](https://proof.example/b)" in got
    assert "[photos of the work](https://photos.example/anna)" in got and got.count("](") == 4
    assert _save(call, given={"reader": NOTES + links})[1] == []                              # there is nothing more to put back


def test_text_never_goes_under_the_name_of_another_kind_of_file(tmp_path, monkeypatch):
    import asyncio

    from agentoodle.tools import gateway as gw

    for name in ("a.csv", "notes.md", "page.svg", "app.ts", "data.json", "x.sql", "list.m3u", "Makefile", "letter.rtf"):
        assert not gw._never_text(name), name
    made = {}

    async def real(self, path, text, kind, args):
        made[path] = kind
        return {"ok": True, "path": path}

    monkeypatch.setattr(type(gw.tool_gateway), "_document_file", real)
    assert asyncio.run(gw.tool_gateway._workspace_write({"path": "outputs/Resume.PDF", "content": "# Me"}))["ok"] and made == {"outputs/Resume.PDF": "pdf"}
    for name in ("table.xlsx", "photo.png", "all.zip", "talk.pptx"):
        got = asyncio.run(gw.tool_gateway._workspace_write({"path": name, "content": "text"}))
        assert got["ok"] is False and "not text" in got["error"]


def test_agent_and_checker_know_what_was_really_saved():
    from agentoodle.orchestration import proof

    used = [{"name": "document_write", "arguments": {"title": "Papers", "format": "pdf", "markdown": "The first text"}, "result": {"ok": True, "path_on_computer": "C:/x/Papers.pdf"}},
            {"name": "document_write", "arguments": {"title": "Papers", "format": "pdf", "markdown": "The second text"}, "result": {"ok": True, "path_on_computer": "C:/x/Papers.pdf"}},
            {"name": "workspace_write", "arguments": {"path": "draft.md", "content": "half"}, "result": {"ok": True}},
            {"name": "document_write", "arguments": {"title": "Lost", "format": "pdf", "markdown": "x"}, "result": {"ok": False}}]
    record = proof.record_of_files(used)
    assert "C:/x/Papers.pdf: 3 words" in record and "second" in record and "first" not in record and "Lost" not in record and "draft.md: 1 words" in record
    assert proof.with_files("I could not save it.", used).endswith("Also saved here:\n- C:/x/Papers.pdf")
    assert proof.with_files("It is in Papers.pdf", used) == "It is in Papers.pdf" and proof.with_files("", used) == ""
