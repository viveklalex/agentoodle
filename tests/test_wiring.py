"""One run per item, the part of each agent, and documents to send."""
import asyncio
import json
from types import SimpleNamespace

import pytest



class Client:
    def __init__(self, content):
        self.content = content

    async def chat(self, *a, **k):
        if isinstance(self.content, Exception):
            raise self.content
        return {"content": json.dumps(self.content)}


@pytest.fixture
def saved(monkeypatch, tmp_path):
    from agentoodle.tools import documents
    from agentoodle.tools.gateway import tool_gateway

    monkeypatch.setattr(tool_gateway, "workspace", tmp_path)

    async def write(kind, text, target, max_pages=0):
        if "FAIL" in text:
            raise RuntimeError("no renderer")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(f"{kind}:{text}".encode())
        return {"pages": 2} if kind == "pdf" else {}

    monkeypatch.setattr(documents, "write", write)
    return SimpleNamespace(call=lambda **a: asyncio.run(tool_gateway._document_write(a)), folder=tmp_path)


def test_a_document_to_send_is_a_pdf(saved):
    out = saved.call(title="My letter", markdown="# Me\ntext", format="pdf", max_pages=1)
    assert out["ok"] and out["path"] == "outputs/My letter.pdf" and out["document"]["format"] == "pdf" and "Shorten" in out["note"]
    assert (saved.folder / "outputs/My letter.pdf").read_bytes().startswith(b"pdf:# Me")
    with pytest.raises(FileExistsError):
        saved.call(title="My letter", markdown="other", format="pdf")
    with pytest.raises(RuntimeError):
        saved.call(title="My letter", markdown="FAIL", format="pdf", overwrite=True)
    assert [f.name for f in (saved.folder / "outputs").iterdir()] == ["My letter.pdf"]         # the old one is still whole, no leftovers
    assert saved.call(title="Plan", markdown="x", path="outputs/plan.docx")["document"]["format"] == "docx"
    assert saved.call(title="Note", markdown="x")["path"] == "outputs/Note.md"
