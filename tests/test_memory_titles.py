"""What an agent is told about earlier work before it begins: that it is there, not what it says."""


def test_titles_say_that_something_is_there_and_not_what_it_says():
    from agentoodle.db import SessionLocal
    from agentoodle.memory.work_graph import titles
    from agentoodle.models import Task

    with SessionLocal() as db:
        for kind in ("chat", "chat", "overseer"):
            db.add(Task(prompt=f"Compare kettles ({kind})", status="completed", retain_memory=True, trigger_json={"type": kind}, result={"final_output": "The Kestrel for 1,299"}))
        db.commit()
        there = titles(db, "Asia/Kolkata")
    assert there.count("job: Compare kettles (chat)") == 1 and "(overseer)" not in there and "1,299" not in there and "20" in there


def test_what_was_really_done_stands_beside_what_was_written():
    """"Here is how to tidy the folder" was remembered as a folder that had been tidied (2026-12-25)."""
    from agentoodle.memory.work_graph import done

    assert "no tool was used" in done([])
    got = done([{"name": "mcp__computer_files__files", "arguments": {"action": "move", "path": "a.txt", "_caller": "x"}, "result": {"ok": True}},
                {"name": "document_write", "arguments": {"text": "x" * 900}, "result": {"ok": False, "error": "no"}}])
    assert got[0] == "files(action=move, path=a.txt)" and got[1].startswith("document_write(text=xxx") and got[1].endswith("…) FAILED") and len(got[1]) < 220


def test_a_chat_that_is_not_to_be_remembered_is_nowhere_in_the_memory():
    """A test question asked again was answered with the first answer, "I searched everything" included (2026-12-25)."""
    from agentoodle.core import begin
    from agentoodle.db import SessionLocal
    from agentoodle.memory.work_graph import titles

    with SessionLocal() as db:
        for words, kept in (("a quiet question about teapots", False), ("an open question about teapots", True)):
            job = begin.job(db, words, trigger={"type": "chat"}, remember=kept)
            job.status, job.result = "completed", {"final_output": "Said."}
        db.commit()
        there = titles(db)
    assert "an open question about teapots" in there and "a quiet question" not in there
