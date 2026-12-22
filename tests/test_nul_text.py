"""A NUL character (binary file, tool output) never fails a save, and binary files are not read as text."""
from agentoodle.cognition import fsscan
from agentoodle.db import Base, SessionLocal, engine
from agentoodle.models import ChatMessage, ChatSession


def test_nul_characters_are_removed_before_saving():
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        s = ChatSession(title="a\x00b")
        db.add(s)
        db.flush()
        m = ChatMessage(session_id=s.id, role="user", content="x\x00y", payload={"k": ["p\x00q", 1]})
        db.add(m)
        db.commit()
        assert (s.title, m.content, m.payload) == ("ab", "xy", {"k": ["pq", 1]})


def test_binary_files_are_not_read_as_text(tmp_path):
    b, u = tmp_path / "part.parquet", tmp_path / "u.txt"
    b.write_bytes(b"PAR1\x15\x00\x15\xa0")
    u.write_bytes("héllo".encode("utf-16"))
    assert fsscan._read_text(str(b)) == "" and "héllo" in fsscan._read_text(str(u))
