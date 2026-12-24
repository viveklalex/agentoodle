"""A report is judged by what is found in it, never by the model's own verdict."""
from __future__ import annotations


from agentoodle.orchestration import proof, reviewer

REPORT = "1) Services\napi, db\n\n2) Ports\napi listens on 9999"
REQUEST = "Read the compose file and tell me which services it starts, which ports are open and which volumes keep data"


def test_the_web_tool_says_how_to_look_for_words_on_a_page():
    from agentoodle.tools.gateway import tool_gateway

    assert {"find", "start"} <= set(tool_gateway._schemas["web"]["function"]["parameters"]["properties"])


def test_an_answer_names_the_place_where_the_file_really_is():
    place = "C:/Users/a/Documents/Agentoodle/report.md"
    used = [{"name": "document_write", "arguments": {"title": "report"}, "result": {"ok": True, "path_on_computer": place}}]
    said = "Saved to: C:/Users/a/Documents/Agentoodle/outputs/report.md*\nAlso `C:\\Users\\a\\outputs\\report.md`, see C:/other/notes.md."
    assert proof.real_places(said, "write a report", used) == f"Saved to: {place}*\nAlso `{place}`, see C:/other/notes.md."
    assert proof.real_places(said, "compare it with C:/Users/a/Documents/Agentoodle/outputs/report.md", used).startswith("Saved to: C:/Users/a/Documents/Agentoodle/outputs/")
    two = [*used, {"name": "document_write", "arguments": {}, "result": {"ok": True, "path_on_computer": "C:/x/report.md"}}]
    assert proof.real_places(said, "", two) == said and proof.real_places(said, "", []) == said


def test_the_reviewer_sees_the_passage_an_answer_rests_on_however_much_was_read():
    parts = [{"name": "web_fetch", "arguments": {"start": n}, "result": {"ok": True, "text": f"Chapter {n}. " + "Notes about many other things.\n" * 200 +
              ("Add function uuidv7 to make sortable identifiers.\n" if n == 7 else "") + "More notes.\n" * 100}} for n in range(12)] * 2
    seen = reviewer.evidence(parts, about="The new function `uuidv7` makes sortable identifiers.")
    assert "Add function uuidv7 to make sortable identifiers." in seen and len(seen) < 10500
    assert "uuidv7" not in reviewer.evidence(parts)
    assert "PASSAGES" not in reviewer.evidence([{"name": "time_now", "arguments": {}, "result": {"ok": True, "now": "12"}}], about="It is 12.")


def test_a_big_model_sees_whole_files_as_evidence(monkeypatch):
    from agentoodle.llm import context

    monkeypatch.setattr(context, "window", lambda model: (65536, True) if model == "big" else (8192, False))
    assert reviewer.room("small") == {} and reviewer.room("big")["per_call"] > 14_000


SEND = {"step": "Send the owner one short report", "wanted": "do_it", "kind": "deliver"}
GOAL = "Look at the record, tell me the causes. Send the owner one short report. Do not save the file."


def call(name, ok=True):
    return {"name": name, "arguments": {}, "result": {"ok": ok}}


def test_who_answers_for_the_job_knows_what_the_others_did():
    from agentoodle.db import SessionLocal
    from agentoodle.models import Agent, ExecutionEvent, Task
    from agentoodle.orchestration.engine import _done_by_others

    with SessionLocal() as db:
        top, me, maker = Task(prompt="x", agent_ids=[], status="running"), Agent(name="Leader", role="r"), Agent(name="Maker", role="r")
        db.add_all([top, me, maker])
        db.flush()
        sub = Task(prompt="y", agent_ids=[], status="running", trigger_json={"parent_task_id": str(top.id)})
        db.add(sub)
        db.flush()
        for task, who, tool, kind in ((sub, maker, "document_write", "tool.completed"), (top, maker, "web_fetch", "tool.completed"), (top, maker, "notify", "tool.failed"), (top, me, "job_status", "tool.completed")):
            db.add(ExecutionEvent(task_id=task.id, agent_id=who.id, event_type=kind, message=tool, level="info", details={"tool": tool, "arguments": {"title": "a"}}))
        db.commit()
        assert [c["name"] for c in _done_by_others(db, top, me)] == ["document_write"]


PAGE = [{"name": "web_fetch", "arguments": {"url": "https://docs.example/3.14.html"},
         "result": {"ok": True, "text": "Template strings use t\"...\" and\nlive in string.templatelib", "links": [{"url": "https://docs.example/pep-750/"}]}}]


DOCS = ('<main><p>Now <em>gen</em>eric:</p><div class="highlight"><pre><span class="k">def</span> <span class="nf">max</span><span class="p">[</span>'
        '<span class="n">T</span><span class="p">](</span>args<span class="p">:</span> Iterable<span class="p">[</span>T<span class="p">])</span> -&gt; T:\n'
        '    <span class="o">...</span>\n</pre></div><p>See <code class="x"><span class="pre">typing.</span><span class="pre">override()</span></code>, <a>new</a><a>old</a></p></main>')


def test_the_output_folder_is_not_made_once_more_inside_itself(monkeypatch, tmp_path):
    from agentoodle.config import get_settings
    from agentoodle.tools import gateway

    monkeypatch.setenv("AGENTOODLE_OUTPUT_DIR", "C:/Users/a/Agentoodle")
    monkeypatch.setattr(get_settings(), "workspace_dir", str(tmp_path))
    said = "C:/Users/a/Agentoodle/outputs/r.md"
    assert gateway._map_computer_path(said) == gateway._map_computer_path("C:/Users/a/Agentoodle/r.md") == "outputs/r.md"
    (tmp_path / "outputs" / "outputs").mkdir(parents=True)
    assert gateway._map_computer_path(said) == "outputs/r.md"
    (tmp_path / "outputs" / "outputs" / "r.md").write_text("x")                  # a file that is really there is meant
    assert gateway._map_computer_path(said) == "outputs/outputs/r.md"


def test_a_file_saved_twice_with_one_text_keeps_its_place(monkeypatch, tmp_path):
    from agentoodle import fsguard

    monkeypatch.setenv("AGENTOODLE_OUTPUT_DIR", "C:/Users/a/Agentoodle")
    file = tmp_path / "r.md"
    file.write_text("hello", encoding="utf-8")
    monkeypatch.setattr(fsguard, "_workspace_target", lambda _raw: str(file))
    out = fsguard.nothing_to_ask("workspace_write", {"path": "outputs/r.md", "content": "hello"})
    assert out["unchanged"] and out["path_on_computer"] == "C:/Users/a/Agentoodle/r.md"


