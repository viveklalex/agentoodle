"""The model plans; the code says only whether the plan can be run, and gives it back with the reason when it cannot."""
import asyncio
import json

import pytest

from agentoodle.planning import prompt_planner as pp

CATALOG = [{"name": n, "description": d, "server": s} for n, d, s in (
    ("web", "search and read", "builtin"), ("document_write", "write a document", "builtin"), ("mcp__computer_files__files", "files", "computer_files"),
    ("mcp__cua__click", "click", "cua"), ("mcp__cua__launch_app", "open", "cua"), ("mcp__cua__get_desktop_state", "picture", "cua"),
    ("int__telegram_001__send_message", "send", "telegram_001"), ("int__telegram_001__list_chats", "chats", "telegram_001"),
    ("app_record_upsert", "records", "builtin"), ("custom__reverse_words", "Turns words round", "custom"), ("job_create", "helpers", "builtin"))]


def agent(key, tools=(), after=(), **more):
    return {"key": key, "name": key.title(), "role": "specialist", "description": "Do it", "system_prompt": "You do it very well.", "tools": list(tools), "depends_on": list(after), **more}


def job(*agents, **more):
    return {"summary": "s", "agents": list(agents), "schedule": None, "run_now": True, "final_output": "x", "unmet_requirements": [], **more}


@pytest.fixture
def plan(monkeypatch):
    async def none(*a, **k):
        return None

    def run(*answers, **k):
        said, asked = list(answers), []

        async def chat(messages, **kw):
            asked.append((messages, kw))
            return {"content": said.pop(0) if isinstance(said[0], str) else json.dumps(said.pop(0))}
        monkeypatch.setattr(pp.prompt_planner.ollama, "chat", chat)
        monkeypatch.setattr(pp.prompt_planner, "_choose_skills", none)
        monkeypatch.setattr(pp.tool_gateway, "catalog", lambda: CATALOG)
        return asyncio.run(pp.prompt_planner.plan("Tell my bot what is new", timezone_name="Asia/Kolkata", **k)), asked
    return run


def test_the_plan_is_run_as_the_model_made_it(plan):
    made, asked = plan(job(agent("finder", ["web"]), agent("looker", ["screen_look", "telegram_001"]), agent("teller", [], ["finder", "looker"], refine={"until": "all is told"})))
    by = {a["key"]: a for a in made["agents"]}
    assert by["finder"]["requested_tools"] == ["web"] and by["teller"]["requested_tools"] == [] and by["teller"]["refine"] == {"until": "all is told"}
    assert by["looker"]["requested_tools"] == ["mcp__cua__get_desktop_state", "int__telegram_001__send_message", "int__telegram_001__list_chats"]
    assert by["finder"]["depends_on"] == by["looker"]["depends_on"] == [] and made["job"]["leader_key"] == "teller" and by["finder"]["parent_key"] == "teller"
    assert len(asked) == 1 and made["run_now"] and made["schedule"] is None and by["finder"]["lifecycle_type"] == "task"


def test_the_model_reads_what_there_is_and_what_is_not(plan):
    _, asked = plan(job(agent("aa")), resource_context=[{"kind": "ai_board", "app_id": "b-1"}], brief="It is about work.")
    system, user = (m["content"] for m in asked[0][0])
    assert "- telegram_001: Connected: send_message, list_chats" in system and "- custom__reverse_words: Turns words round" in system and "- records:" in system
    assert "Switched off or not connected now:" in system and "browser" in system.split("Switched off")[1].split("\n")[0] and "job_create" not in system
    assert user.endswith("REQUEST:\nTell my bot what is new") and "b-1" in user and "It is about work." in user
    assert "max_tokens" not in asked[0][1]


def test_the_planner_knows_the_person(plan, monkeypatch):
    from agentoodle.agents import owner_model

    monkeypatch.setattr(owner_model, "owner_text", lambda db: "Their name is Asha.")
    _, asked = plan(job(agent("aa")))
    assert "Their name is Asha." in asked[0][0][1]["content"]


@pytest.mark.parametrize("bad, why", [
    (job(agent("aa", ["fax"])), "no tool fax"), (job(agent("aa"), agent("bb")), "several ends (aa, bb)"), (job(agent("aa", [], ["cc"])), "cc, which is no agent"),
    (job(agent("aa", [], ["bb"]), agent("bb", [], ["aa"])), "in a circle"), (job(agent("aa"), schedule={"kind": "work", "cron_expression": "at nine"}), "no time that can be read"),
    (job(agent("aa"), schedule={"kind": "reminder", "cron_expression": "0 9 * * *"}), "needs the message"), ("no json", "JSON object")])
def test_what_cannot_be_run_goes_back_with_the_reason(plan, bad, why):
    made, asked = plan(bad, job(agent("aa", ["web"])))
    assert why in asked[1][0][-1]["content"] and [a["key"] for a in made["agents"]] == ["aa"] and made["planner_telemetry"]["told_again"]


def test_a_model_that_cannot_plan_leaves_the_work_to_one_agent_with_everything(plan):
    made, _ = plan("?", "?")
    assert len(made["agents"]) == 1 and {"web", "document_write", "int__telegram_001__send_message"} <= set(made["agents"][0]["requested_tools"]) and "mcp__cua__click" not in made["agents"][0]["requested_tools"]


def test_times_are_the_models_and_the_callers(plan):
    nine = {"kind": "work", "cron_expression": "0 9 * * *", "description": "Daily at 9"}
    made, _ = plan(job(agent("aa"), schedule=nine, run_now=True))
    assert made["schedule"] == {**nine, "timezone": "Asia/Kolkata"} and made["run_now"] and made["agents"][0]["lifecycle_type"] == "scheduled"
    assert plan(job(agent("aa"), schedule=nine, run_now=True), run_now=False)[0]["run_now"] is False
    once, _ = plan(job(agent("aa"), schedule={"kind": "work", "run_at": "2030-01-01T09:00"}, run_now=False))
    assert once["schedule"]["cron_expression"] == pp.ONCE and once["run_now"] is False
    assert plan(job(agent("aa"), run_now=False))[0]["run_now"] is True                  # without a time it would never begin


def test_a_run_per_item_waits_for_its_list(plan):
    made, _ = plan(job(agent("finder", ["web"]), agent("writer", ["files"], [], map={"over": "a shop", "from": "finder"})))
    assert made["agents"][1]["depends_on"] == ["finder"] and made["agents"][1]["map"] == {"over": "a shop", "from": "finder"} and made["job"]["leader_key"] == "writer"


def test_one_thought_gives_the_plan_and_the_briefing_and_looks_up_what_it_must_know(plan, monkeypatch):
    """The request was thought through twice, once for a briefing and once for the plan: two minutes before the work began (2026-12-25)."""
    from agentoodle.planning import brief

    async def look(what):
        return {"ok": True, "results": [{"title": "Onam", "url": "https://x.example"}]}

    async def yes():
        return True

    async def no():
        return False
    monkeypatch.setattr(brief, "_look", look)
    first, then = job(agent("aa"), briefing="", look_up=["what is Onam"]), job(agent("aa"), briefing="A harvest festival (https://x.example).", look_up=["what is Onam"])
    made, asked = plan(first, then, may_look=yes)
    assert made["brief"] == {"text": "A harvest festival (https://x.example).", "looked_up": ["what is Onam"]} and "https://x.example" in asked[1][0][-1]["content"]
    for may in (no, None):                       # refused, or no web: planned with what it knows
        made, asked = plan(then, may_look=may)
        assert len(asked) == 1 and made["brief"]["looked_up"] == []
    assert "brief" not in plan(job(agent("aa"), briefing="", look_up=[]))[0]
