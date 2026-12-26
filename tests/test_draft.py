"""A document is read before it is saved: only what its reader should see, only what the material says, nothing essential missing."""


NOTES = """Anna Berg, gardener
Mail anna@berg.example, telephone 0471 5550
Planted 40 apple trees for the town of Kollam in 2024 and pruned them every winter since then
Looks after the roses, hedges and lawns of three hotels by the sea with two helpers
Knows soil tests, drip watering, grafting and compost
Built two greenhouses from old windows and heats them with compost through the cold months"""
OFFER = "The hotel Palm looks for somebody who knows bonsai and orchids, with a driving licence. Send papers to the hotel Palm by May. " * 3
BODY = "\n".join(f"- {x}" for x in NOTES.splitlines())
LONG = BODY + "\n" + BODY                       # long enough to be a document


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
