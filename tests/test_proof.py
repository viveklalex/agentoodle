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


def test_the_whole_request_is_not_a_part_that_is_missing():
    request = "Read the release notes of version 17 and of version 18 and write a comparison with three changes each and the two addresses"
    assert asyncio.run(proof.left_out(Reader([part(request, "nowhere", "nothing")]), None, request, "a report")) == []
    assert asyncio.run(proof.left_out(Reader([part("the two addresses", "nowhere", "nothing")]), None, request, "a report")) == ["the two addresses"]
    assert asyncio.run(proof.left_out(Reader([part("Which ports are open", "nowhere", "nothing")]), None, "Which ports are open?", "a report"))      # a short one is one part


def test_a_value_counts_as_wrong_only_when_the_evidence_shows_another():
    said = "api ports 8001"
    check = lambda line: asyncio.run(proof.contradicted(Reader([], line=line), None, REPORT, said))  # noqa: E731
    assert len(check({"evidence": "ports 8001", "verdict": "different"})) == 1
    assert check({"evidence": "ports 7000", "verdict": "different"}) == []                           # a quote that is not in the evidence
    assert check({"evidence": "api ports", "verdict": "different"}) == []                            # no other value shown
    assert check({"evidence": "ports 8001", "verdict": "worked_out"}) == []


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
