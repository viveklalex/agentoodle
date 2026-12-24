"""The platform can look at its own record, and exploring does not starve behind the queue about files."""
from __future__ import annotations

from agentoodle.cognition import delegation, kernel
from agentoodle.cognition.models import Investigation
from agentoodle.db import SessionLocal
from agentoodle.jobs import self_improve, service
from agentoodle.models import AgentSchedule, ExecutionEvent, Task


def test_without_a_number_the_record_of_the_last_day_is_counted():
    with SessionLocal() as db:
        bad = Task(prompt="Write the report", status="failed", error="Stopped: the model kept replying without a usable answer")
        db.add_all([bad, Task(prompt="Read the file", status="completed", result={"final_output": "⚠ Not everything here is confirmed: ports"}),
                    Task(prompt="Say hello", status="completed", result={"final_output": "Hello"}), Task(prompt="Old", status="cancelled")])
        db.flush()
        db.add_all([ExecutionEvent(task_id=bad.id, event_type="tool.failed", message="m", level="warning", details={
            "tool": "web_search", "result_preview": '{"ok": false, "error": "No search engine returned results", "query": "x"}'}) for _ in range(3)])
        db.commit()
        got = service.job_status(db)
    assert got["jobs_by_status"] == {"failed": 1, "completed": 2, "cancelled": 1}
    assert [f["about"] for f in got["failed_jobs"]] == ["Write the report"] and "usable answer" in got["failed_jobs"][0]["why"]
    cause = got["causes_most_frequent_first"][0]
    assert (cause["cause"], cause["jobs"], cause["examples"]) == ("Stopped: the model kept replying without a usable answer", 1, [got["failed_jobs"][0]["job_id"]])
    assert [p["about"] for p in got["partly_done_jobs"]] == ["Read the file"]
    tool = got["tools_that_failed_most_affected_jobs_first"][0]
    assert (tool["tool"], tool["times"], tool["in_jobs"], tool["error"]) == ("web_search", 3, 1, "No search engine returned results") and not got["already_solved_nothing_to_do"]


def test_each_cause_is_counted_by_itself_and_what_stopped_stands_apart():
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        task = Task(prompt="p", status="completed", result={"final_output": "done"})
        db.add(task)
        db.flush()
        call = lambda tool, hours, shown="": db.add(ExecutionEvent(task_id=task.id, event_type="tool.failed" if shown else "tool.completed", message="m", level="info",  # noqa: E731
                                                                   created_at=now - timedelta(hours=hours), details={"tool": tool, "result_preview": shown}))
        for n in range(20):
            call("web_search", 12 + n / 10, '{"ok": false, "error": "No search engine returned results"}' if n % 2 else "")
            call("web_search", 5 + n / 10)
        call("web_search", 1, '{"ok": false, "blocked_by": "grant", "error": "Agent 2 holds no active grant"}')
        call("web_search", 1, '{"ok": false, "not_run": true, "error": "You have already asked web_search almost this 3 times"}')
        for window in (1250208, 790302):
            call("look", 2, '{"ok": false, "content": ["No window with window_id %d exists. Call x"], "images": []}' % window)
        db.commit()
        got = service.job_status(db)
    assert [(t["tool"], t["times"]) for t in got["tools_that_failed_most_affected_jobs_first"]] == [("look", 2)]            # two windows, one cause
    solved, = got["already_solved_nothing_to_do"]
    assert solved.startswith("web_search, No search engine returned results: 10 time(s)") and "none in the 21 calls since" in solved
    assert sorted(h.split("rule: ")[1][:12] for h in got["rules_that_worked_as_intended"]) == ["You have alr", "grant"]
    assert service._stopped(54, 100, 10) and not service._stopped(1, 100, 10) and not service._stopped(3, 3, 0)


def test_equal_causes_are_counted_together_whatever_the_agent_was_called():
    wrap = "Critical agent(s) did not succeed: {} (failed: {})"
    assert service._cause(wrap.format("root", "Not completed within 24 steps.")) == service._cause(wrap.format("cua", "Not completed within 24 steps.")) == "Not completed within 24 steps"
    assert service._cause(wrap.format("a", "Stopped: no progress (read_screen was repeated)")) == "Stopped: no progress"
    assert service._cause("Critical agent(s) did not succeed: x (blocked: the owner refused: Delete it)") == "the owner refused"
    assert service._cause("Worker lease expired; retry limit exhausted") == "Worker lease expired" and service._cause("")


def test_the_self_improvement_text_follows_the_platform_unless_the_owner_changed_it(monkeypatch):
    import hashlib

    monkeypatch.setenv("SELF_IMPROVE_JOB", "on")
    with SessionLocal() as db:
        job = service.define(db, name=self_improve.NAME, prompt="the text it came with", kind="schedule", cron="30 3 * * *", timezone_name="UTC")
        db.commit()
        self_improve.ensure(db)
        assert db.get(AgentSchedule, job.id).prompt == "the text it came with"        # unknown text: the owner's own
        monkeypatch.setattr(self_improve, "_EARLIER", {hashlib.sha256(b"the text it came with").hexdigest()[:16]})
        self_improve.ensure(db)
        assert db.get(AgentSchedule, job.id).prompt == self_improve.PROMPT


def _inv(specialty, status="waiting", **k):
    return Investigation(specialty=specialty, title=specialty, objective="o", responsibilities=[], capability="read", created_by="core", depth=1, status=status,
                         progress=[], scope={"priority": 3}, **k)


def test_exploring_starts_although_the_day_is_used_up_for_the_others(monkeypatch):
    sent = []
    monkeypatch.setattr(delegation, "_propose", lambda inv: sent.append(inv.specialty) or {"verdict": "APPROVAL"})
    monkeypatch.setenv("COGNITION_INVESTIGATIONS_PER_DAY", "2")
    with SessionLocal() as db:
        db.add_all([_inv("repository", "done", trigger_key=f"d{n}", proposal_id=f"p{n}") for n in range(2)])
        db.add_all([_inv("repository", trigger_key="w1"), _inv("explorer", trigger_key="w2")])
        db.commit()
        assert delegation.dispatch(db) == 1 and sent == ["explorer"]


def test_the_thinking_budget_follows_where_the_model_runs(monkeypatch):
    from agentoodle.llm import registry

    target = lambda provider, rpm: registry.Target(provider=provider, adapter="openai", base_url="http://x", model="m", rpm=rpm)  # noqa: E731
    monkeypatch.setattr(registry, "role_target", lambda role: target("llamacpp", 0))
    assert kernel.Kernel._share() == 6
    monkeypatch.setattr(registry, "role_target", lambda role: target("nvidia", 44))
    assert kernel.Kernel._share() == 44


def test_a_message_to_the_owner_needs_no_approval_but_cannot_flood_them():
    import asyncio

    from agentoodle.models import Agent
    from agentoodle.orchestration import tool_requests
    from agentoodle.tools import gateway

    with SessionLocal() as db:
        agent, task = Agent(name="Reporter", role="r", allowed_tools=[]), Task(prompt="p", status="running")
        db.add_all([agent, task])
        db.commit()
        got, granted = asyncio.run(tool_requests.handle(db, task, agent, {"tool": "notify", "reason": "one report"}, hitl_cfg=None, check_cancel=lambda: None, asked=[]))
        assert granted and got["granted"] and "notify" in agent.allowed_tools
        ids = {"_caller_task_id": str(task.id), "_caller_agent_id": str(agent.id)}
    sent = [asyncio.run(gateway.tool_gateway._notify({"message": f"m{n}", **ids})) for n in range(gateway.NOTIFY_PER_JOB + 2)]
    assert [s["ok"] for s in sent] == [True] * gateway.NOTIFY_PER_JOB + [False, False] and "final answer" in sent[-1]["error"]


def test_a_search_that_finds_nothing_is_asked_again_with_fewer_words(monkeypatch):
    import asyncio

    from agentoodle.web import service as web

    asked = []

    async def once(query, *a):
        asked.append(query)
        if len(query.split()) > 3:
            return {"ok": False, "query": query, "error": "No search engine returned results", "attempts": ["x"]}
        return {"ok": True, "query": query, "results": [{"title": "Docker basics", "url": "a", "rank": 1}, {"title": "Docker security CVE 2026 root", "url": "b", "rank": 2}]}

    monkeypatch.setattr(web, "_search_once", once)
    got = asyncio.run(web.web_search("What is the Docker security vulnerability CVE 2026 root access"))
    assert asked[1:] == ["Docker security vulnerability CVE", "Docker security vulnerability"]
    assert got["ok"] and got["results"][0]["url"] == "b" and got["results"][0]["rank"] == 1 and "broader search" in got["note"]
    assert web._broader("Docker") == [] and web._broader("pgvector index speed") == ["pgvector index"]


def test_the_same_long_result_under_another_address_is_noticed():
    from agentoodle.orchestration.engine import _same_result

    page = {"ok": True, "text": "release notes " * 200}
    before = [{"name": "web_fetch", "result": {**page, "url": "https://a.test/p#1"}}, {"name": "web_fetch", "result": {"ok": True, "text": "other " * 300}}]
    assert _same_result("web_fetch", {**page, "url": "https://a.test/p#2"}, before) == [1]
    assert _same_result("web_search", page, before) == [] and _same_result("notify", {"ok": True}, [{"name": "notify", "result": {"ok": True}}]) == []
    assert _same_result("mcp__cua__get_window_state", page, [{"name": "mcp__cua__get_window_state", "result": page}]) == []      # looked at again after an action


def test_an_agent_that_circles_hears_its_task_again():
    from agentoodle.orchestration.engine import _circling

    used = [{"name": "web_search", "arguments": {"query": q}} for q in
            ("docker compose security risk", "docker-compose security risks exposed ports", "biggest docker compose security risk volumes")]
    again = _circling("web_search", {"query": "docker compose security risk services ports"}, used, "Review the last day and send one report")
    assert not again                                          # "services" is new
    again = _circling("web_search", {"query": "docker compose security risk exposed ports volumes"}, used, "Review the last day and send one report")
    assert "Review the last day" in again and "3 times" in again
    tools = [{"name": "web", "arguments": {"query": f"{t} static analysis Python technical debt"}} for t in ("Pylint", "Ruff", "Flake8")]
    assert not _circling("web", {"query": "CodeQL static analysis Python technical debt"}, tools, "g")
    assert not _circling("web_search", {"query": "docker compose security risk"}, used[:2], "g")
    assert not _circling("web_search", {"query": "worker lease expired retry"}, used, "g")
    assert not _circling("files", {"path": "a"}, used, "g")


def test_what_somebody_asks_for_is_no_fact_about_them():
    import asyncio
    import json

    from agentoodle.agents.fundamentals import extract_profile

    async def chat(messages, schema):
        if "asks" in schema["properties"]:
            say = lambda words, kind: {"words": words, "about": "the writer", "kind": kind, "value": words, "holds": "always"}  # noqa: E731
            return {"content": json.dumps({"asks": ["which ports are open", "answer me in bullet points always"], "said": [
                say("which ports are open", "fact"), say("I am vegetarian", "fact"), say("answer me in bullet points always", "preference")]})}
        return {"content": json.dumps({"who": "the writer", "says": "yes"})}

    got = asyncio.run(extract_profile("Tell me which ports are open. I am vegetarian. Answer me in bullet points always.", chat))
    assert got == {"facts": ["I am vegetarian", "Prefers answer me in bullet points always"]}


LAST = "Improve the platform.\n\nPREVIOUS RUN OF THIS JOB (completed, 2026-12-21):\n- **Completed**: 40 jobs\n- **Failed**: 15 jobs\nBuild on it."
REPORT = "Report on the last 24 hours, written for the owner of this platform, with all counts\n- Completed: 40 jobs\n- Failed: 15 jobs"


def used(name, result):
    return {"name": name, "arguments": {}, "result": result}


def test_numbers_of_the_last_run_do_not_go_out_as_todays():
    from agentoodle.orchestration import engine, proof

    failed = used("job_status", {"ok": False, "error": "There is no job with the number None"})
    remembered = used("work_memory_search", {"ok": True, "items": ["Completed: 40 jobs, Failed: 15 jobs"]})
    today, same = (used("job_status", {"ok": True, "jobs_by_status": x}) for x in ({"completed": 52, "failed": 9}, {"completed": 40, "failed": 15}))
    assert proof.outdated(REPORT, LAST, [failed, remembered]) == ["- Completed: 40 jobs", "- Failed: 15 jobs"]
    assert proof.outdated(REPORT, LAST, [same]) == [] and proof.outdated(REPORT.replace("40", "52").replace("15", "9"), LAST, [today]) == []
    assert proof.outdated("- Completed: 52 jobs (last time 40)", LAST, [today]) == [] and proof.outdated(REPORT, "Improve the platform.", [failed]) == []
    # the number stands by chance in a web page's time, and the record says something else: still old
    page = used("web_search", {"ok": True, "results": ["2026-12-16T19:40:00+00:00 OpenAI", "15 ideas"]})
    assert proof.outdated(REPORT, LAST, [page, used("job_status", {"ok": True, "jobs_by_status": {"completed": 41, "failed": 16}})]) == ["- Completed: 40 jobs", "- Failed: 15 jobs"]
    assert proof.outdated("web_search failed 52 times", LAST, [used("work_memory_search", {"ok": True, "items": ["web_search failed 52 times"]}), today]) == ["web_search failed 52 times"]
    assert proof.outdated("Earlier runs (2026-12-21) said so", LAST, [failed]) == []
    row, before = "| **web_search** | 52 | 18 |", used("work_memory_search", {"ok": True, "items": ["web_search 52 18"]})
    record = lambda n, jobs: used("job_status", {"ok": True, "tools": [{"tool": "web_search", "times": n, "in_jobs": jobs}]})  # noqa: E731
    assert proof.outdated(row, LAST, [before, record(59, 21), used("web", {"ok": True, "page": "52 ways to cook, open 18:00"})]) == [row]
    assert proof.outdated(row, LAST, [before, record(52, 18)]) == []
    held = engine._from_last_run({"title": "Report", "message": REPORT}, LAST, [failed])
    assert "Completed: 40" in held and "Look them up now" in held
    assert engine._from_last_run({"message": REPORT}, LAST, [failed, used("notify", {"ok": False, "error": held})]) == ""      # said once
    assert engine._from_last_run({"message": REPORT}, LAST, [same]) == ""


def test_none_as_a_word_is_no_value():
    from agentoodle.tools.gateway import _without_blanks, tool_gateway

    p = tool_gateway._parameters("job_status")
    assert "job_id" in p["properties"] and _without_blanks({"job_id": "None", "hours": 24}, p) == {"hours": 24}
    q = {"properties": {"query": {}, "level": {"enum": ["none", "high"]}}, "required": ["query"]}
    assert _without_blanks({"query": "None", "level": "none", "extra": "null"}, q) == {"query": "None", "level": "none", "extra": "null"}


def test_the_reviewer_sees_the_last_call_of_a_long_job():
    from agentoodle.orchestration import critic

    calls = [used("web_search", {"ok": True, "results": ["x" * 3000]}) for _ in range(38)] + [used("notify", {"ok": True, "delivered": "bell"})]
    seen = critic.evidence(calls)
    assert len(seen) < 9200 and "39. notify" in seen and "1. web_search" in seen
    assert "results" in critic.evidence(calls[:2]) and len(critic.evidence(calls[:2])) > 1700      # a short job keeps its full view


def test_the_same_message_goes_out_once_and_a_corrected_one_again():
    import asyncio
    import uuid

    from agentoodle.db import SessionLocal
    from agentoodle.models import Task
    from agentoodle.tools.gateway import tool_gateway

    with SessionLocal() as db:
        task = Task(prompt="tell me")
        db.add(task)
        db.commit()
        tid = str(task.id)
    send = lambda text: asyncio.run(tool_gateway._notify({"title": "Report", "message": text, "_caller_task_id": tid}))  # noqa: E731
    text = "Forty jobs were done today and 15 of them failed because the desktop agent ran into its limit of steps"
    assert send(text)["delivered"].startswith("desktop") and "note" in send(text) and "note" not in send(text.replace("15", "9"))
    assert uuid.UUID(tid)


def test_the_self_improvement_job_never_waits_for_a_permission():
    from sqlalchemy import delete, select

    from agentoodle.db import SessionLocal
    from agentoodle.models import AgentSchedule
    from agentoodle.tools.gateway import refused_as_read_only

    with SessionLocal() as db:
        db.execute(delete(AgentSchedule).where(AgentSchedule.name == self_improve.NAME))
        service.define(db, name=self_improve.NAME, prompt=self_improve.PROMPT, kind="schedule", cron="30 3 * * *", timezone_name="UTC")
        db.commit()
        self_improve.ensure(db)
        job = db.scalar(select(AgentSchedule).where(AgentSchedule.name == self_improve.NAME))
        task = service.enqueue(db, job, reason="test")
        db.commit()
        assert refused_as_read_only(db, task.id, "document_write", {"path": "outputs/report.md", "content": "x"})
        assert not refused_as_read_only(db, task.id, "job_status", {}) and not refused_as_read_only(db, task.id, "web_search", {"query": "x"})
        db.delete(task)
        db.delete(job)
        db.commit()


def test_what_a_colleague_just_handed_on_is_not_from_the_last_run():
    from agentoodle.orchestration import engine, proof

    last = "Make a resume.\n\nPREVIOUS RUN OF THIS JOB (completed, 2026-12-23):\nName | Kerala, India | 9100000001 | me\n4 years of experience, Oct 2023 - Present\nBuild on it."
    line, remembered = "- Name | Kerala, India | 9100000001 | me", used("work_memory_search", {"ok": True, "items": ["India 9100000001 me"]})
    found = used("web", {"ok": True, "text": "12 jobs in India"})
    assert proof.outdated(line, last, [remembered, found]) == [line]                                                  # known from then only: still held back
    given = {"resume_reader": "Name | Kerala, India | 9100000001 | me"}
    assert proof.outdated(line, last, [*proof.handed_on(given), remembered, found]) == []
    assert engine._from_last_run({"markdown": line + " " + "x" * 80}, last, [remembered, found], given) == ""
    assert proof.outdated("- Link: https://jobs.example/data-engineer-4505984876", last + " engineer 4505984876", [found]) == []
