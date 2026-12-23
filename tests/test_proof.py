"""A report is judged by what is found in it, never by the model's own verdict."""
from __future__ import annotations

import asyncio
import json

from agentoodle.orchestration import critic, patterns, proof

REPORT = "1) Services\napi, db\n\n2) Ports\napi listens on 9999"
REQUEST = "Read the compose file and tell me which services it starts, which ports are open and which volumes keep data"
EVIDENCE = [{"name": "files", "arguments": {}, "result": {"ok": True, "content": ["api ports 8001, volume pgdata"]}}]


class Reader:
    """Says "pass" to everything, like the real model, but finds and copies correctly."""

    def __init__(self, found, looked="nothing", answers="no", line=None, steps=(), closest="C1", leaves="find_out", which=()):
        self.steps, self.closest, self.leaves, self.which = list(steps), closest, leaves, list(which)
        self.found, self.looked, self.answers, self.line, self.calls = found, looked, answers, line or {"evidence": "", "verdict": "not_there"}, []

    async def chat(self, messages, response_format=None, **kw):
        props = response_format["properties"]
        self.calls.append(sorted(props))
        got = ({"parts": self.found} if "parts" in props and "verdict" not in props else
               {"pairs": [{"n": 1, "reply_is_about": "x", "answers": self.answers}]} if "pairs" in props else
               {"where": "nowhere", "tells": self.looked} if "tells" in props else
               {"about": "port", **self.line} if "about" in props else
               {"does": "x", "steps": self.which} if "steps" in props and "does" in props else
               {"steps": self.steps} if "steps" in props else
               {"would_need": "x", "closest": self.closest, "closest_does": "x"} if "closest" in props else
               {"does": "x", "leaves": self.leaves} if "leaves" in props else
               {"parts": [{"part": "all", "evidence": "", "status": "done"}], "verdict": "pass", "problems": [], "fix": ""})
        return {"content": json.dumps(got)}


def part(asked, place, tells="something"):
    return {"asked": asked, "place": place, "tells": tells}


SERVICES, PORTS = part("which services it starts", "1) Services"), part("which ports are open", "2) Ports")


def test_a_part_whose_place_is_not_in_the_report_is_left_out():
    reader = Reader([SERVICES, PORTS, part("which volumes keep data", "3) Volumes", "pgdata")])     # a heading nobody wrote
    assert asyncio.run(proof.left_out(reader, None, REQUEST, REPORT)) == ["which volumes keep data"]
    found_after_all = Reader([SERVICES, part("which ports are open", "Open ports")], looked="api listens on 9999", answers="yes")
    assert asyncio.run(proof.left_out(found_after_all, None, REQUEST, REPORT)) == []
    invented = Reader([part("redis_data and staticfiles", "nowhere", "nothing")])                    # nobody asked for that
    assert asyncio.run(proof.left_out(invented, None, REQUEST, REPORT)) == [] and len(invented.calls) == 1


def test_the_note_about_a_saved_file_does_not_hide_the_saving():
    save = {"step": "save the file", "wanted": "do_it", "kind": "change"}

    class Two(Reader):
        """Names the note first; asked again without it, the call that saved."""
        async def chat(self, messages, **kw):
            said, props = messages[-1]["content"], (kw.get("response_format") or {}).get("properties", {})
            if "closest" in props:
                return {"content": json.dumps({"would_need": "", "closest": props["closest"]["enum"][-1], "closest_does": ""})}
            if "leaves" in props:
                return {"content": json.dumps({"does": "", "leaves": "find_out" if "note" in said or "read" in said else self.kind})}
            return await super().chat(messages, **kw)

    def check(calls, kind="change"):
        reader = Two([], steps=[save])
        reader.kind = kind
        return asyncio.run(proof.not_carried_out(reader, None, GOAL, calls))

    assert check([call("read"), call("files"), call("note")]) == []
    assert check([call("read"), call("note")]) == ["save the file"]                              # a note alone saves nothing
    assert check([call("mail"), call("note")], kind="deliver") == ["save the file"]              # asked again, only the right kind counts


def test_a_wrong_name_in_the_saved_file_is_found_and_the_file_is_written_again(monkeypatch):
    class Model:
        async def chat(self, messages, **kw):
            return {"content": json.dumps({"parts": [], "verdict": "pass", "problems": [], "fix": ""})}

    async def nothing(*_a, **_k):
        return []

    for name in ("left_out", "not_carried_out", "contradicted"):
        monkeypatch.setattr(proof, name, nothing)
    write = lambda text, **r: {"name": "document_write", "arguments": {"title": "r", "markdown": text}, "result": {"ok": True, "path_on_computer": "C:/a/r.md", **r}}  # noqa: E731
    review = lambda calls, **k: asyncio.run(critic.review(Model(), "what is new?", "It is `string.templatelib`, saved in C:/a/r.md.", calls, **k))  # noqa: E731
    calls = [*PAGE, write("It is the `$strings` module.")]
    first = review(calls)
    assert first["verdict"] == "revise" and first["wrong_in"] == {"C:/a/r.md": 2} and "C:/a/r.md" in first["fix"] and "overwrite" in first["fix"]
    second = review(calls, again=True, owed=first["wrong_in"])                                    # only the answer was put right
    assert second["verdict"] == "revise" and "still has the text" in second["problems"][0] and "still has the text" in critic.unverified_note(second)
    assert review([*calls, write("It is `string.templatelib`.")], again=True, owed=first["wrong_in"])["verdict"] == "pass"
    no = write("It is `string.templatelib`.", ok=False, blocked_by="owner")
    refused = review([*calls, no], again=True, owed=first["wrong_in"])
    assert refused["verdict"] == "pass" and "C:/a/r.md" in critic.from_memory_note(refused)       # not asked again after a no
    assert review([*PAGE, write("It is `string.templatelib`.")])["wrong_in"] == {}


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


def test_the_whole_request_is_not_a_part_that_is_missing():
    request = "Read the release notes of version 17 and of version 18 and write a comparison with three changes each and the two addresses"
    assert asyncio.run(proof.left_out(Reader([part(request, "nowhere", "nothing")]), None, request, "a report")) == []
    assert asyncio.run(proof.left_out(Reader([part("the two addresses", "nowhere", "nothing")]), None, request, "a report")) == ["the two addresses"]
    assert asyncio.run(proof.left_out(Reader([part("Which ports are open", "nowhere", "nothing")]), None, "Which ports are open?", "a report"))      # a short one is one part


def test_a_value_counts_as_wrong_only_when_the_evidence_shows_another(monkeypatch):
    from agentoodle.llm import judge

    said = "api ports 8001"
    check = lambda line: asyncio.run(proof.contradicted(Reader([], line=line), None, REPORT, said))  # noqa: E731
    assert len(check({"evidence": "ports 8001", "verdict": "different"})) == 1
    assert check({"evidence": "ports 7000", "verdict": "different"}) == []                           # a quote that is not in the evidence
    assert check({"evidence": "api ports", "verdict": "different"}) == []                            # no other value shown
    assert check({"evidence": "ports 8001", "verdict": "worked_out"}) == []
    clash = {"evidence": "ports 8001", "verdict": "different"}
    assert asyncio.run(proof.contradicted(Reader([], line=clash), None, REPORT, said, also="handed over: 9999")) == []       # the value was handed to it

    async def two_things(question, kinds, texts, **k):
        return ["two_things"] * len(texts)
    monkeypatch.setattr(judge, "which", two_things)
    assert check(clash) == []                                                                       # another line of the same list


def test_the_critics_pass_is_believed_only_when_proved():
    bad = Reader([SERVICES, part("which volumes keep data", "nowhere", "nothing")], line={"evidence": "ports 8001", "verdict": "different"})
    verdict = asyncio.run(critic.review(bad, REQUEST, REPORT, EVIDENCE))
    assert verdict["verdict"] == "revise" and "volumes" in verdict["problems"][0] and "8001" in verdict["problems"][1] and "do not repeat actions" in verdict["fix"]
    assert asyncio.run(critic.review(Reader([SERVICES, PORTS]), REQUEST, REPORT, EVIDENCE))["verdict"] == "pass"


def test_a_reviewer_says_what_is_missing_instead_of_a_bare_no():
    node = {"task": REQUEST, "name": "Reader"}
    assert asyncio.run(patterns.judge(node, REPORT, {"until": ""}, Reader([SERVICES, PORTS]))) == (True, "")
    ok, why = asyncio.run(patterns.judge(node, REPORT, {"until": ""}, Reader([part("which volumes keep data", "nowhere", "nothing")])))
    assert not ok and why == "Missing: which volumes keep data"


def test_the_reviewer_sees_the_passage_an_answer_rests_on_however_much_was_read():
    parts = [{"name": "web_fetch", "arguments": {"start": n}, "result": {"ok": True, "text": f"Chapter {n}. " + "Notes about many other things.\n" * 200 +
              ("Add function uuidv7 to make sortable identifiers.\n" if n == 7 else "") + "More notes.\n" * 100}} for n in range(12)] * 2
    seen = critic.evidence(parts, about="The new function `uuidv7` makes sortable identifiers.")
    assert "Add function uuidv7 to make sortable identifiers." in seen and len(seen) < 10500
    assert "uuidv7" not in critic.evidence(parts)
    assert "PASSAGES" not in critic.evidence([{"name": "time_now", "arguments": {}, "result": {"ok": True, "now": "12"}}], about="It is 12.")


def test_a_big_model_sees_whole_files_as_evidence(monkeypatch):
    from agentoodle.llm import context

    monkeypatch.setattr(context, "window", lambda model: (65536, True) if model == "big" else (8192, False))
    assert critic.room("small") == {} and critic.room("big")["per_call"] > 14_000


SEND = {"step": "Send the owner one short report", "wanted": "do_it", "kind": "deliver"}
GOAL = "Look at the record, tell me the causes. Send the owner one short report. Do not save the file."


def call(name, ok=True):
    return {"name": name, "arguments": {}, "result": {"ok": ok}}


def test_a_report_that_only_looks_like_the_one_to_send_was_not_sent():
    check = lambda calls, **k: asyncio.run(proof.not_carried_out(Reader([], steps=[SEND], **k), None, GOAL, calls))  # noqa: E731
    assert check([call("job_status")]) == [SEND["step"]]                                             # the closest call only looked something up
    assert check([call("job_status"), call("notify")], closest="C2", leaves="deliver") == []
    assert check([call("job_status"), call("notify", ok=False)], closest="C2", leaves="deliver") == [SEND["step"]]
    assert check([]) == [SEND["step"]]
    forbidden = {"step": "save the file", "wanted": "leave_it", "kind": "change"}
    assert asyncio.run(proof.not_carried_out(Reader([], steps=[forbidden, {**SEND, "kind": "tell"}]), None, GOAL, [])) == []


def test_what_another_agent_of_the_job_did_is_done():
    review = lambda **k: asyncio.run(critic.review(Reader([SERVICES, PORTS], steps=[SEND], leaves="deliver", closest="C1"), GOAL, REPORT, [{"name": "job_status", "result": {"ok": True}}], **k))  # noqa: E731
    assert not any("No tool call" in p for p in review(others=[{"name": "notify", "arguments": {"to": "owner"}, "result": {"ok": True}}])["problems"])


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


def test_one_call_named_for_two_steps_counts_for_the_one_it_did():
    save = {"step": "save the file", "wanted": "do_it", "kind": "change"}
    reader = Reader([], steps=[SEND, save], leaves="change", which=["S2"])
    assert asyncio.run(proof.not_carried_out(reader, None, GOAL, [call("files")])) == [SEND["step"]]


def test_the_critic_sends_back_what_no_call_did():
    verdict = asyncio.run(critic.review(Reader([SERVICES, PORTS], steps=[SEND]), GOAL, REPORT, EVIDENCE))
    assert verdict["verdict"] == "revise" and "No tool call did this: Send the owner" in verdict["problems"][0] and "not done" in verdict["fix"]


PAGE = [{"name": "web_fetch", "arguments": {"url": "https://docs.example/3.14.html"},
         "result": {"ok": True, "text": "Template strings use t\"...\" and\nlive in string.templatelib", "links": [{"url": "https://docs.example/pep-750/"}]}}]


def test_a_name_or_address_nothing_showed_is_found():
    from agentoodle.orchestration.proof import unseen

    good = "`string.templatelib` and `t\"...\"`, see https://docs.example/pep-750 and https://docs.example/3.14.html."
    assert unseen(good, "what is new?", PAGE) == []
    assert unseen("`$name` in `template`, see https://docs.example/made-up", "what is new?", PAGE) == ["https://docs.example/made-up", "`$name`"[1:-1]]
    assert unseen("A `t` prefix (`string.templatelib`) that returns a ``t``", "", PAGE) == []           # one letter does not shift the marks
    assert unseen("Use `pip` as you asked", "how does `pip` do it?", PAGE) == []
    assert unseen("```\npip install x\n```", "", PAGE) == []                                    # an example the answer gives, no finding
    assert unseen("`$name`", "", [{"name": "workspace_read", "arguments": {}, "result": {"ok": True}}]) == []    # nothing was looked up outside


def test_a_step_is_judged_by_its_own_part_and_the_last_one_by_the_whole_request():
    from types import SimpleNamespace

    from agentoodle.orchestration.engine import _hands_on, _own_part

    told = "Original user objective:\nCompare 17 and 18\n\n\nYour specific responsibility: Read the notes of 17\n\nmore"
    assert _own_part(told) == "Read the notes of 17" and _own_part("Compare") == ""
    job = SimpleNamespace(plan_json={"agents": [{"key": "a", "agent_id": "1", "depends_on": []}, {"key": "b", "agent_id": "2", "depends_on": ["a"]}]})
    assert _hands_on(job, SimpleNamespace(id="1")) and not _hands_on(job, SimpleNamespace(id="2"))
    asked = []

    class Model:
        async def chat(self, messages, **kw):
            asked.append(messages[-1]["content"])
            return {"content": json.dumps({"parts": [], "verdict": "pass", "problems": [], "fix": ""})}

    asyncio.run(critic.review(Model(), told, "`17` is read", PAGE, part=_own_part(told)))
    assert "own part" in asked[0] and asked[0].index("Read the notes of 17") < asked[0].index("Compare 17 and 18")
    assert any(a.startswith("REQUEST:\nRead the notes of 17\n") for a in asked[1:]) and not any("Compare 17" in a for a in asked[1:])


def test_a_finding_credited_to_the_other_page_is_noticed():
    from agentoodle.orchestration.proof import other_page

    read = [{"name": "web_fetch", "result": {"ok": True, "url": f"https://docs.example/{v}#x", "text": t}} for v, t in (("17", "adds allow_alter_system"), ("18", "adds"), ("18", "io_method and more"))]
    right = "## 17\n`allow_alter_system`\nSource: https://docs.example/17\n## 18\n`io_method`\nSource: https://docs.example/18."
    assert other_page(right, read) == [] and other_page(right, read[:1]) == []
    assert other_page(right.replace("`allow_alter_system`", "`io_method`"), read) == ["`io_method` stands on docs.example/18, and nowhere in what was read of docs.example/17"]
    # the addresses at the top only: the number in the heading says which page
    top = "# 17 vs 18\nhttps://docs.example/17 https://docs.example/18\n## Version 17\n### 1. Settings\n`allow_alter_system`\n## Version 18\n### 2. More\n`io_method`"
    assert other_page(top, read) == [] and other_page(top.replace("`io_method`", "`allow_alter_system`"), read) == [
        "`allow_alter_system` stands on docs.example/17, and nowhere in what was read of docs.example/18"]
    assert other_page("## Both, 17 and 18\n`io_method`\n## Summary\n`allow_alter_system`", read) == []
    assert other_page("`io_method`, see https://docs.example/17 and https://docs.example/18", read) == []          # both named: not said which


def test_what_only_the_agent_typed_itself_does_not_count_as_shown():
    from agentoodle.orchestration.proof import unseen

    asked = [*PAGE, {"name": "web_fetch", "arguments": {"find": "array_sort"}, "result": {"ok": True, "text": "", "note": "None of these words is on the page: array_sort"}},
             {"name": "document_write", "arguments": {}, "result": {"ok": False, "error": "This job is read-only: `report.md` not written"}}]
    assert unseen("`array_sort`", "", asked) == ["array_sort"]
    assert unseen("`document_write` could not write `report.md`", "", asked) == []                 # its own tools and what they answered


def test_a_name_from_memory_is_sent_back_once_and_then_marked(monkeypatch):
    import asyncio
    import json

    from agentoodle.orchestration import critic, proof

    class Model:
        async def chat(self, *_a, **_k):
            return {"content": json.dumps({"verdict": "pass", "problems": [], "fix": "", "parts": []})}

    async def nothing(*_a, **_k):
        return []

    for name in ("left_out", "not_carried_out", "contradicted"):
        monkeypatch.setattr(proof, name, nothing)
    first = asyncio.run(critic.review(Model(), "what is new?", "It uses `$name`.", PAGE))
    assert first["verdict"] == "revise" and "$name" in first["problems"][0]
    second = asyncio.run(critic.review(Model(), "what is new?", "It uses `$name`.", PAGE, again=True))
    assert second["verdict"] == "pass" and "`$name`" in critic.from_memory_note(second)
    assert critic.from_memory_note(asyncio.run(critic.review(Model(), "what is new?", "It uses `string.templatelib`.", PAGE))) == ""


DOCS = ('<main><p>Now <em>gen</em>eric:</p><div class="highlight"><pre><span class="k">def</span> <span class="nf">max</span><span class="p">[</span>'
        '<span class="n">T</span><span class="p">](</span>args<span class="p">:</span> Iterable<span class="p">[</span>T<span class="p">])</span> -&gt; T:\n'
        '    <span class="o">...</span>\n</pre></div><p>See <code class="x"><span class="pre">typing.</span><span class="pre">override()</span></code>, <a>new</a><a>old</a></p></main>')


def test_code_on_a_page_is_read_as_it_was_written():
    from agentoodle.web.service import _text

    text = _text(DOCS)
    assert "def max[T](args: Iterable[T]) -> T:\n    ..." in text and "typing.override()" in text and "new old" in text


def test_code_with_other_blanks_is_the_same_code():
    shown = proof.flat("def max [ T ]( args : Iterable [ T ]) -> T : \n ... \n type Point = tuple [ float , float ]. Use json. Loads of it")
    for name in ("def max[T](args: Iterable[T]) -> T: ...", "type Point = tuple[float, float]"):
        assert proof._stands(name, shown), name
    assert proof._stands("[T]", shown) and proof._stands("outputs/", "saved in outputs/report.md") and not proof._stands("arg", shown)
    assert not proof._stands("max[U](args", shown) and not proof._stands("json.loads", shown)


def test_the_rest_of_a_page_is_looked_up_before_an_agent_is_sent_back(monkeypatch):
    from agentoodle.web import service as web

    read = []

    async def whole(url):
        read.append(url)
        return "Beginning. Much further down: `far.away` is new."

    async def nothing(*_a, **_k):
        return []

    class Model:
        async def chat(self, *_a, **_k):
            return {"content": json.dumps({"verdict": "pass", "problems": [], "fix": "", "parts": []})}

    monkeypatch.setattr(web, "whole_page", whole)
    for name in ("left_out", "not_carried_out", "contradicted"):
        monkeypatch.setattr(proof, name, nothing)
    part = {"name": "web", "arguments": {"url": "https://a.org/new"}, "result": {"ok": True, "url": "https://a.org/new", "text": "Beginning.", "truncated": True}}
    review = lambda answer, *calls, **k: asyncio.run(critic.review(Model(), "what is new?", answer, [*calls], **k))  # noqa: E731
    assert review("`Beginning` it is.", part)["verdict"] == "pass" and read == []                    # nothing in doubt, nothing loaded
    assert review("New is `far.away`.", part)["verdict"] == "pass" and read == ["https://a.org/new"]
    assert "`made.up`" not in str(review("New is `far.away`.", part)) and review("New is `made.up`.", part)["verdict"] == "revise"
    read.clear()
    whole_read = {**part, "result": {**part["result"], "truncated": False}}
    assert review("New is `far.away`.", whole_read)["verdict"] == "revise" and read == []            # all of it was read: there is no rest


def test_a_saved_text_that_turns_out_right_is_not_asked_for_again(monkeypatch):
    async def nothing(*_a, **_k):
        return []

    class Model:
        async def chat(self, *_a, **_k):
            return {"content": json.dumps({"verdict": "pass", "problems": [], "fix": "", "parts": []})}

    for name in ("left_out", "not_carried_out", "contradicted"):
        monkeypatch.setattr(proof, name, nothing)
    saved = {"name": "document_write", "arguments": {"title": "r", "markdown": "It is `far.away`."}, "result": {"ok": True, "path_on_computer": "C:/a/r.md"}}
    first = asyncio.run(critic.review(Model(), "what is new?", "It is `far.away`, saved as `C:/a/outputs/r.md`.", [*PAGE, saved]))
    assert first["wrong_in"] and "outputs/r.md" not in str(first["problems"])                      # the folder is put right by code
    found = {"name": "web", "arguments": {"url": "https://b.org/x"}, "result": {"ok": True, "url": "https://b.org/x", "text": "far.away is new"}}
    again = asyncio.run(critic.review(Model(), "what is new?", "It is `far.away`.", [*PAGE, saved, found], again=True, owed=first["wrong_in"]))
    assert again["verdict"] == "pass"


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


def test_reading_a_file_is_done_by_reading_it_and_stands_in_no_answer():
    from agentoodle.llm import judge

    class Says:
        async def chat(self, messages, **k):
            return {"content": json.dumps({n: "when_read" if "Reads" in messages[-1]["content"] else "when_told" for n in k["response_format"]["properties"]})}
    judge._known.clear()
    call = [{"name": "files", "arguments": {"action": "read", "path": "C:\\\\x\\\\master_resume_v2.pdf"}, "result": {"ok": True}}]
    part = "Reads the user's master resume PDF"
    assert asyncio.run(proof.not_only_read(Says(), [part, "the two addresses"], call)) == ["the two addresses"]
    assert asyncio.run(proof.not_only_read(Says(), [part], [])) == [part]                                         # nobody opened it
    assert asyncio.run(proof.not_only_read(Says(), [part], [{**call[0], "result": {"ok": False}}])) == [part]
    assert asyncio.run(proof.not_only_read(Says(), ["Summary of the master resume"], call)) == ["Summary of the master resume"]
