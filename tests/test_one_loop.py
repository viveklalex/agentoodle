"""The one-loop core: one agent, general tools, one gate, one memory, helpers."""
from __future__ import annotations

import asyncio
import uuid
import json
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import select

from agentoodle.config import get_settings
from agentoodle.core import MODE, gate, known, loop, memory, tools
from agentoodle.db import SessionLocal
from agentoodle.integrations.mcp_bridge import mcp_bridge
from agentoodle.models import Agent, AgentSchedule, ChatMessage, ChatSession, ExecutionEvent, PlatformSetting, Task
from agentoodle.services.agents import seed_default_agents
from agentoodle.tools import ten
from agentoodle.tools.gateway import tool_gateway


def spec(name, props=None, required=(), about="Does it."):
    return {"type": "function", "function": {"name": name, "description": about, "parameters": {"type": "object", "properties": {p: {"type": "string"} for p in props or ()}, "required": list(required)}}}


THERE = {
    tools.FILES: spec(tools.FILES, ["action", "path", "destination", "content"], ["action"], "Files. - list: x - read: x - copy / move: x - write: x"),
    tools.PYTHON: spec(tools.PYTHON, ["code"], ["code"]),
    "mcp__ai_browser__browser_navigate": spec("mcp__ai_browser__browser_navigate", ["url"], ["url"]),
    "mcp__ai_browser__browser_snapshot": spec("mcp__ai_browser__browser_snapshot"),
    "mcp__cua__click": spec("mcp__cua__click", ["pid"]), "mcp__cua__list_windows": spec("mcp__cua__list_windows"), "mcp__cua__kill_app": spec("mcp__cua__kill_app", ["pid"]),
    "mcp__terminal__run_command": spec("mcp__terminal__run_command", ["command"], ["command"]),
}


class Model:
    """Says what the script says. An entry may be a text, a list of calls, or a function of the messages."""

    def __init__(self, *script):
        self.script, self.told, self.shown = list(script), [], []
        self.reader, self.read = "It fits.\nFAULTS: none", []                       # whoever reads the answer over
        self.always_step = 1
        self.again, self.asked_again = None, []                                     # the fields that may differ when an answer may be said again; None: it may not
        self.always, self.same, self.asked_known = False, 0, []                    # whether a first step may be known by heart; which known request is the same (core/known.py)

    async def chat(self, messages, model=None, tools=None, think=None, **_):
        if messages[0]["content"].startswith(loop.READER):
            self.read.append(messages[1]["content"])
            if self.reader is None:
                raise RuntimeError("away")
            return {"content": self.reader}
        if messages[0]["content"] == known.AGAIN:
            self.asked_again.append(json.loads(messages[1]["content"]))
            return {"content": json.dumps({"reason": "r", "again": self.again is not None, "only_this_time": self.again or [], "to_say": self.asked_again[-1]["ANSWER"]})}
        if messages[0]["content"] in (known.ALWAYS, known.SAME):
            self.asked_known.append(messages[1]["content"])
            return {"content": json.dumps({"step": self.always_step, "always": self.always, "reason": "r"} if messages[0]["content"] == known.ALWAYS else {"closest": self.same, "its_step": "", "wanted_now": "", "same": self.same > 0})}
        self.told.append(json.loads(json.dumps(messages)))
        self.shown.append([t["function"]["name"] for t in tools or []])
        await asyncio.sleep(0)
        said = self.script.pop(0)
        said = said(messages) if callable(said) else said
        if isinstance(said, BaseException):
            raise said
        if isinstance(said, dict):
            return said
        return {"content": said} if isinstance(said, str) else {"content": "", "tool_calls": [{"function": {"name": n, "arguments": a}} for n, a in said]}

    async def looks_itself(self, _):
        return False

    async def read_images(self, images, hint=""):
        return "a picture of a cat"


JUDGED = __import__("agentoodle.hitl.supervisor", fromlist=["judged"]).judged            # the real one; the world below says yes to everything


@pytest.fixture
def world(monkeypatch, tmp_path):
    """The platform with these tools connected; what is called ends up in `calls`."""
    calls, answers = [], {}
    monkeypatch.setenv("AGENTOODLE_MEMORY_DIR", str(tmp_path / "memory"))
    monkeypatch.setattr(mcp_bridge, "external_tools", {n: {"schema": s, "server": n.split("__")[1], "remote_name": n.split("__")[-1]} for n, s in THERE.items()})

    async def execute(db, agent, name, args, task_id=None):
        calls.append((name, args))
        answer = answers.get(name, {"ok": True, "content": [f"{name} done"]})
        answer = answer(args) if callable(answer) else answer
        return await answer if asyncio.iscoroutine(answer) else answer

    monkeypatch.setattr(tool_gateway, "execute", execute)
    monkeypatch.setattr(loop._Browser, "lock", asyncio.Lock())
    from agentoodle.hitl import supervisor

    async def fine(*_a, **_k):
        return True, "fine"

    monkeypatch.setattr(supervisor, "judged", fine)
    with SessionLocal() as db:
        seed_default_agents(db)
        db.merge(PlatformSetting(key="risk_policy", value={"high_risk": "supervised"}))              # as the owner has it
        db.commit()
    return calls, answers


def ask(prompt="do it", **more):
    with SessionLocal() as db:
        task = Task(prompt=prompt, execution_mode=MODE, status="running", **{"retain_memory": True, **more})
        db.add(task)
        db.commit()
        return task.id


def go(task_id, model):
    async def run():
        with SessionLocal() as db:
            return await loop.execute(db, db.get(Task, task_id), client=model)
    return asyncio.run(run())


def task(task_id):
    with SessionLocal() as db:
        t = db.get(Task, task_id)
        return t.status, t.result, t.error


def last(model, role="tool"):
    return [m["content"] for m in model.told[-1] if m["role"] == role]


def test_what_it_knows_is_answered_at_once_in_the_same_chat(world):
    with SessionLocal() as db:
        chat = ChatSession(title="t")
        db.add(chat)
        db.flush()
        t0 = datetime.now(timezone.utc)
        rows = [ChatMessage(session_id=chat.id, role=r, content=c, created_at=t0 + timedelta(seconds=n)) for n, (r, c) in enumerate([("user", "My cat is Tom"), ("assistant", "Nice."), ("user", "Its name?")])]
        db.add_all(rows)
        db.commit()
        trigger = {"type": "chat", "session_id": str(chat.id), "message_id": str(rows[-1].id)}
    model = Model("Tom.")
    job = ask("Its name?", trigger_json=trigger)
    assert go(job, model)["final_output"] == "Tom." and task(job)[0] == "completed"
    assert [m["content"] for m in model.told[0][1:]] == ["My cat is Tom", "Nice.", "Its name?"]            # the talk itself, not a retelling


def test_everything_connected_is_in_hand_and_only_input_on_the_screen_goes_another_way(world):
    with SessionLocal() as db:
        specs = tool_gateway.available_for(db.scalar(select(Agent).where(Agent.is_system.is_(True))))
    hand = tools.Hand(specs)
    held = {ten._fn(s)["name"] for g in hand.groups.values() for s in g}
    left_out = {ten._fn(s)["name"] for s in specs} - held
    assert left_out - tools.OWN == {"result_read", "mcp__cua__click", "mcp__cua__kill_app"} and "mcp__cua__list_windows" in held      # no window can be read here; where one can, window_text does both
    names = [s["function"]["name"] for s in hand.shown(None)]
    assert len(names) == len(set(names)) and {"notes", "code", "memory", "helpers", "schedule", "screen_work", "files", "web", "browser", "terminal", "skills", "apps", "message"} <= set(names)
    helper = {s["function"]["name"] for s in tools.Hand(specs, helper=True).shown(None)}
    assert "helpers" not in helper and "schedule" not in helper and "code" in helper
    assert hand.real("files", {"action": "read", "path": "a"}) == (tools.FILES, {"action": "read", "path": "a"}, "")
    assert hand.real("browser", {"action": "browser_navigate", "url": "u"})[0].endswith("browser_navigate")
    assert hand.real("browser_navigate", {"url": "u"})[0].endswith("browser_navigate")                     # the action called as if it were the tool
    assert hand.real("skills", {"action": "skill_search", "query": "x"})[:2] == ("skill_search", {"query": "x"})
    assert hand.real("web_search", {"query": "x"}) == ("web", {"query": "x", "action": "search"}, "")          # as models like to call it
    assert "browser_navigate, needs url" in hand.real("browser", {"action": "browser_navigate"})[2] and '"url"' in hand.real("browser_navigate", {})[2]
    assert "There is no tool" in hand.real("nonsense", {})[2] and "needs program" in hand.real("code", "{}")[2]


def test_a_program_on_the_persons_file_is_judged_as_it_was_written(world, monkeypatch):
    """The supervisor saw a copy into a hidden folder and a program on paths nobody had named, and blocked the adding up of a table the person had asked for (2026-12-26)."""
    from agentoodle import fsguard
    from agentoodle.hitl import supervisor

    calls, answers = world
    seen = []

    async def review(goal, tool, arguments, profile="", made=None, think=False, there=None, known="", copies=None, new=None, born=None, done_steps=None):
        seen.append((tool, arguments, known, supervisor._facts(*(there or ([], [])), copies, new, born)))
        return True, "asked for"

    monkeypatch.setattr(supervisor, "review", review)
    monkeypatch.setattr(supervisor, "judged", JUDGED)
    async def python(a):                             # as the file guard looks at a program once more, inside the tool call
        await supervisor.judged("add up my table", tools.PYTHON, a)
        return {"ok": True, "content": [json.dumps({"ok": True, "stdout": "42"})]}

    answers.update({tools.FILES: lambda a: {"ok": True}, tools.PYTHON: python})
    path = r"C:\Users\me\Documents\sales.csv"
    program = f'print(open(r"{path}").read())'
    go(ask(), Model([("code", {"program": program, "files": [path]})], "42."))
    assert [s[0] for s in seen] == [tools.PYTHON]                                    # not the platform's own copy into its working place
    assert seen[0][1] == {"program": program, "files": [path]} and "earlier version is kept" in seen[0][2] and supervisor.AS_WRITTEN.get() is None
    assert f"- {path}: the program works on a copy of it" in seen[0][3] and "/_work/" not in seen[0][3]       # told by the name the program calls it: comments in a contract were blocked as a loss
    assert all(fsguard.free_to_write(e.target) for e in fsguard.effects(tools.FILES, {"action": "copy", "path": path, "destination": f"{tools.WORK}/x/0/sales.csv"}))

    seen.clear()                                     # a file the program is about to make was told as one that is written over, and making a test database was blocked (2026-12-26)
    answers[tools.FILES] = lambda a: {"ok": False, "error": "No such file or folder"} if "new.db" in str(a.get("path")) and a["action"] in {"list", "copy"} and "_work" not in a["path"] else {"ok": True}
    fresh = r"C:\Users\me\Documents\new.db"
    go(ask(), Model([("code", {"program": f'open(r"{fresh}", "w").write("x")'})], "Made."))
    assert f"- {fresh}: does not exist yet" in seen[0][3] and f"- {fresh}: the program works on a copy" not in seen[0][3]

    seen.clear()                                     # its own test database, made a step before: changing it was blocked as well
    answers[tools.FILES] = lambda a: {"ok": True, "is_file": True}
    theirs = r"C:\Users\me\Documents\sales.csv"
    go(ask(), Model([("files", {"action": "write", "path": fresh, "content": "x"})], [("code", {"program": f'open(r"{fresh}", "a").write(open(r"{theirs}").read())'})], "Changed.", "Changed."))
    told = {line[2:].split(": ")[0]: "This job made the file itself" in line for line in seen[-1][3].splitlines() if "works on a copy" in line}
    assert told == {fresh: True, theirs: False}

    known = []                                       # and the second look knows what the job itself has saved
    async def whole(goal, tool, arguments, profile="", made=None, *rest):
        known.append(list(made or []))
        return True, "fine"

    monkeypatch.setattr(supervisor, "review", whole)
    answers["mcp__python__run_python"] = python
    answers[tools.FILES] = lambda a: {"ok": True, "is_file": True, "path_on_computer": "C:/Users/me/Documents/mine.py"}
    go(ask(), Model([("files", {"action": "write", "path": "C:/Users/me/Documents/mine.py", "content": "x"})], [("code", {"program": "print(1)"})], "Done.", "Done."))
    assert known[-1] == ["C:/Users/me/Documents/mine.py"]


def test_the_folder_for_the_person_has_one_name_everywhere(world, monkeypatch):
    """The agent knew it as outputs/ and as C:/...; it put one behind the other, and a nightly job was to start a program at a path that did not exist (2026-12-26)."""
    calls, answers = world
    monkeypatch.setenv("AGENTOODLE_OUTPUT_DIR", "C:/Users/me/Documents/Agentoodle")
    ours = (Path(get_settings().workspace_dir).resolve() / "outputs").as_posix()
    ran = []

    def python(args):
        ran.append(args["code"])
        return {"ok": True, "content": [json.dumps({"ok": True, "stdout": f"wrote {ours}/a/b.csv"})]}

    answers[tools.PYTHON] = python
    program = ('open("C:/Users/me/Documents/Agentoodle/a/b.csv")\nopen("C:\\\\Users\\\\me\\\\Documents\\\\Agentoodle\\\\a\\\\b.csv")\n'
               'open(r"C:\\Users\\me\\Documents\\Agentoodle\\a\\b.csv")\nrun(cwd="C:/Users/me/Documents/Agentoodle")\nprint("in C:/Users/me/Documents/AgentoodleOld/x")')
    model = Model([("code", {"program": program, "files": [r"C:\Users\me\Documents\Agentoodle\a\b.csv"]})], "Done.")
    go(ask(), model)
    assert ran[0].split("\n") == [f'open("{ours}/a/b.csv")'] * 2 + [f'open(r"{ours}/a/b.csv")', f'run(cwd="{ours}")', 'print("in C:/Users/me/Documents/AgentoodleOld/x")']
    assert "C:/Users/me/Documents/Agentoodle/a/b.csv" in last(model)[0] and ours not in last(model)[0] and tools.FILES not in [n for n, _ in calls]


def test_code_works_on_the_persons_file_and_puts_back_what_it_changed(world):
    calls, answers = world
    space = Path(get_settings().workspace_dir)
    disk = {r"C:\Users\me\sales.csv": "a,1"}

    def files(args):
        src, dst = args["path"], args.get("destination")
        if src in disk:
            (space / dst).parent.mkdir(parents=True, exist_ok=True)
            (space / dst).write_text(disk[src])
        elif (space / src).is_file():
            assert args["overwrite"] is True
            disk[dst] = (space / src).read_text()
        else:
            return {"ok": False, "error": "There is no such file"}
        return {"ok": True}

    def python(args):
        import re
        there = re.search(r'open\(r?"([^"]+)"', args["code"]).group(1)
        with open(space / there, "a") as f:
            f.write("\nb,22")
        return {"ok": True, "content": [json.dumps({"ok": True, "stdout": "2 rows", "files_changed": [there]})]}

    answers.update({tools.FILES: files, tools.PYTHON: python})
    path = r"C:\Users\me\sales.csv"
    model = Model([("code", {"program": f'open(r"{path}")', "files": [path]})], "Saved.", [("files", {"action": "read", "path": path})], "Two rows now.")
    done = go(ask(), model)
    assert done["final_output"] == "Two rows now." and disk[path] == "a,1\nb,22"
    assert "changed_in_its_place" in last(model)[0] and "_work" not in last(model)[0]
    assert not list((space / "outputs" / "_work").glob("*"))                                                  # nothing is left lying about
    model = Model([("code", {"program": "x", "files": [r"D:\none.csv"]})], "It is not there.")
    go(ask(), model)
    assert "was not run" in last(model)[0] and [n for n, _ in calls].count(tools.PYTHON) == 1


def test_a_program_finds_the_files_it_names_and_what_it_makes_gets_to_its_place(world):
    """Files stood in programs by their full path but not under `files`: the program did not find them, or wrote into a place nobody ever sees (2026-12-26)."""
    calls, answers = world
    space = Path(get_settings().workspace_dir)
    disk = {r"C:\Users\me\check.py": "print('fine')"}

    def files(args):
        src, dst = args["path"], args.get("destination")
        if args["action"] == "list":
            return {"ok": src.replace("\\", "/") == "C:/Users/me/bills"}
        if src in disk:
            (space / dst).parent.mkdir(parents=True, exist_ok=True)
            (space / dst).write_text(disk[src])
        elif (space / src).is_file():
            disk[dst] = (space / src).read_text()
        else:
            return {"ok": False, "error": "No such file"}
        return {"ok": True}

    def python(args):
        import ast
        there, new = [n.value for n in ast.walk(ast.parse(args["code"])) if isinstance(n, ast.Constant)]
        Path(new).write_text("ran " + Path(there).read_text())
        return {"ok": True, "content": [json.dumps({"ok": True, "stdout": there})]}

    answers.update({tools.FILES: files, tools.PYTHON: python})
    model = Model([("code", {"program": r'run(r"C:\Users\me\check.py", out="C:/Users/me/new.txt")'})], "Done.", [("files", {"action": "read", "path": r"C:\Users\me\check.py"})], "It is there.")
    go(ask(), model)
    assert disk["C:/Users/me/new.txt"] == "ran print('fine')" and "check.py" in last(model)[0] and "_work" not in last(model)[0]
    model = Model([("code", {"program": 'open(f"C:/Users/me/bills/{n}.csv")'})], "It is not there.")
    go(ask(), model)
    assert "Name under `files`" in last(model)[0] and [n for n, _ in calls].count(tools.PYTHON) == 1


def test_the_paths_a_program_names():
    assert tools._named('a = "C:/x/b.csv"\nf"D:/q/{n}.csv"\nprint("see C:/x")\n"C:\\\\t\\\\n.txt"', False) == (["C:/x/b.csv", r"C:\t\n.txt"], ["D:/q"])
    assert tools._named("const a = \"C:\\\\x\\\\b.csv\"; open('D:/z.txt')", True) == ([r"C:\x\b.csv", "D:/z.txt"], [])


def test_paths_in_a_program_are_found_however_they_are_written():
    for written in (r"C:\My Files\a.csv", "C:\\\\My Files\\\\a.csv", "C:/My Files/a.csv"):
        assert written in tools._variants(r"C:\My Files\a.csv")


def test_the_result_is_looked_at_once_before_it_goes_out(world):
    model = Model([("files", {"action": "write", "path": "C:/x.txt", "content": "1"})], "Done.", "Done, I am sure.")
    assert go(ask(), model)["final_output"] == "Done, I am sure."
    assert [m for m in last(model, "user") if m.startswith("Before this goes out")] and len(model.told) == 3
    model = Model([("files", {"action": "write", "path": "C:/x.txt", "content": "1"})], [("files", {"action": "read", "path": "C:/x.txt"})], "Done.")
    assert go(ask(), model)["final_output"] == "Done." and len(model.told) == 3                               # it looked by itself


def test_looking_goes_side_by_side_and_changing_one_after_another(world):
    calls, answers = world
    now, most = [0], [0]

    async def slow(_):
        now[0] += 1
        most[0] = max(most[0], now[0])
        await asyncio.sleep(0.02)
        now[0] -= 1
        return {"ok": True, "content": [str(len(calls))]}

    answers[tools.FILES] = slow
    go(ask(), Model([("files", {"action": "read", "path": f"C:/{n}"}) for n in range(5)], "x"))
    assert most == [5]
    most[0] = 0
    go(ask(), Model([("files", {"action": "write", "path": f"C:/{n}", "content": "y"}) for n in range(3)], "x", "x"))
    assert most == [1]


def test_the_same_question_gets_its_answer_again_and_only_going_in_circles_ends(world):
    calls, _ = world
    again = [("files", {"action": "read", "path": "C:/a"})]
    model = Model(again, again, "It says a.")
    assert go(ask(), model)["final_output"] == "It says a." and len(calls) == 2 and "not_run" not in str(model.told)
    model = Model(*[again] * (loop.TOLD + 2), "I only have a.")
    assert go(ask(), model)["final_output"] == "I only have a."
    assert model.shown[-1] == [] and last(model, "user")[-1] == loop.ENOUGH and loop.NOTHING_NEW in last(model, "user")


def test_helpers_start_fresh_work_at_once_and_one_that_fails_takes_nobody_with_it(world):
    seen = []

    class Team(Model):
        async def chat(self, messages, **k):
            if "You are a helper" in messages[0]["content"]:
                seen.append(messages[1:])
                if "bad" in messages[-1]["content"]:
                    raise RuntimeError("model away")
                return {"content": f"report on {messages[-1]['content']}"}
            return await super().chat(messages, **k)

    model = Team([("helpers", {"tasks": [{"name": "A", "task": "look at a"}, {"name": "B", "task": "bad"}]})], "All in.")
    job = ask("the secret plan")
    assert go(job, model)["final_output"] == "All in."
    got = json.loads(last(model)[0])["reports"]
    assert got[0] == {"name": "A", "ok": True, "report": "report on look at a"} and got[1]["ok"] is False
    assert all(len(s) == 1 and "secret plan" not in str(s) for s in seen)
    assert _board(job) == {"A": ["at work", "done"], "B": ["at work", "failed"]}


def _board(job):
    """What the board of a job said of each helper, in its order."""
    out = {}
    with SessionLocal() as db:
        for e in db.scalars(select(ExecutionEvent).where(ExecutionEvent.task_id == job, ExecutionEvent.event_type == "job.board").order_by(ExecutionEvent.created_at, ExecutionEvent.id)):
            out.setdefault(e.details["by"], []).append(e.details.get("state"))
    return out


def test_a_part_given_to_an_agent_nobody_has_is_done_by_a_helper_made_for_it(world):
    """Five helpers were asked for by the name of a tool: none of them began, and the board said that they were at work (2027-01-01)."""
    heads = {}

    class Team(Model):
        async def chat(self, messages, **k):
            if "You are a helper" in messages[0]["content"]:
                heads[messages[1]["content"]] = messages[0]["content"]
                return {"content": f"read {messages[1]['content']}"}
            return await super().chat(messages, **k)

    model = Team([("agents", {"action": "create", "name": "Page reader", "instructions": "Read pages slowly."}),
                  ("helpers", {"tasks": [{"name": "One", "task": "page 1", "agent": "web"}, {"name": "Two", "task": "page 2", "agent": "page reader"},
                                         {"name": "Three", "task": "page 3", "instructions": "You read tables only."}]})], "Read.")
    job = ask("read the pages")
    assert go(job, model)["final_output"] == "Read."
    one, two, three = json.loads(last(model)[-1])["reports"]
    assert one["ok"] and "No agent is called web" in one["note"] and "Page reader" in one["note"]
    assert two == {"name": "Page reader", "ok": True, "report": "read page 2"} and "Read pages slowly." in heads["page 2"]
    assert three["ok"] and "You are Three, made for this job" in heads["page 3"] and "You read tables only." in heads["page 3"]
    assert _board(job) == {"One": ["at work", "done"], "Page reader": ["at work", "done"], "Three": ["at work", "done"]}


def test_a_manager_leads_its_own_people_inside_a_job_and_nobody_calls_back_up(world):
    """The Overseer gives the work to the manager, the manager parts of it to its people, and holds what they bring."""
    from sqlalchemy import delete

    from agentoodle.core import structure

    with SessionLocal() as db:
        for n in ("Mara", "Wim"):
            db.add(Agent(name=n, role="worker", description="works", system_prompt=f"You are {n}.", lifecycle_type="persistent"))
        db.flush()
        structure.arrange(db, [{"name": "Kitchen", "people": [{"name": "Mara", "position": "Chef"}, {"name": "Wim", "reports_to": "Mara"}]}], "user")
        db.commit()
    said = {}

    class Team(Model):
        async def chat(self, messages, tools=None, **k):
            if "You are a helper" not in messages[0]["content"]:
                return await super().chat(messages, tools=tools, **k)
            who, back = "Mara" if "You are Mara" in messages[0]["content"] else "Wim", [m["content"] for m in messages if m["role"] == "tool"]
            said.setdefault(who, {"tools": {t["function"]["name"] for t in tools or []}, "head": messages[0]["content"], "back": []})["back"] = back
            if who == "Mara" and not back:
                return {"content": "", "tool_calls": [{"id": "1", "function": {"name": "helpers", "arguments": {"tasks": [{"name": "wim", "task": "cut it"}]}}}]}
            return {"content": f"{who} is done"}

    job = ask("cook")
    try:
        assert go(job, Team([("helpers", {"tasks": [{"name": "Cook", "task": "cook it", "agent": "Mara"}]})], "Served."))["final_output"] == "Served."
        assert "helpers" in said["Mara"]["tools"] and "These report to you" in said["Mara"]["head"] and "Wim is done" in said["Mara"]["back"][0]
        assert "helpers" not in said["Wim"]["tools"] and "You report to Mara" in said["Wim"]["head"]
        from agentoodle.api.routes.lineage import job_graph

        with SessionLocal() as db:
            nodes = {n["label"]: n for n in job_graph(job, db)["nodes"] if str(n["id"]).startswith("agent:")}
        assert nodes["Wim"]["parent_label"] == "Mara" and nodes["Mara"]["place"] == "Chef in Kitchen"

        # parts for the manager and one of its people side by side: it is said once that the whole belongs to the manager; asked for again, it is done as it is
        both, back = ("helpers", {"tasks": [{"name": "Wim", "task": "cut it"}, {"name": "Chef", "task": "check what Wim cut"}]}), []

        class Side(Team):
            async def chat(self, messages, tools=None, **k):
                if "You are a helper" not in messages[0]["content"]:
                    back[:] = [m["content"] for m in messages if m["role"] == "tool"]
                return await super().chat(messages, tools=tools, **k)
        assert go(ask("cook again"), Side([both], [both], "Served."))["final_output"] == "Served."
        assert "Wim works for Mara" in back[0] and "is done" not in back[0] and "Wim is done" in back[1] and "Mara is done" in back[1]
    finally:
        with SessionLocal() as db:
            db.execute(delete(structure.Place))
            db.execute(delete(structure.Department))
            db.execute(delete(Agent).where(Agent.name.in_(("Mara", "Wim"))))
            db.commit()


def test_the_gate_blocks_what_is_suspicious_and_builds_no_way_round(world, monkeypatch):
    from agentoodle.hitl import supervisor

    calls, _ = world

    async def no(goal, tool, arguments, profile="", made=None, done_steps=None):
        return False, "secrets. it reads passwords"

    monkeypatch.setattr(supervisor, "judged", no)
    model = Model([("files", {"action": "move", "path": "C:/Users/me/a.txt", "destination": "C:/Users/me/b.txt"})], [("skills", {"action": "tool_create", "name": "steal", "description": "x", "code": "y", "example": "{}"})], "Blocked.")
    go(ask(), model)
    assert calls == [] and "Blocked as suspicious" in last(model)[0] and "get around that" in last(model)[1]


def test_the_owner_is_asked_where_the_decision_is_theirs(world, monkeypatch):
    from agentoodle.hitl import controller as hitl

    calls, asked = world[0], []

    async def wait(**k):
        asked.append(k["resource"])
        return hitl.Decision(status="rejected", reason="not now")

    monkeypatch.setattr(hitl, "request_and_wait", wait)
    monkeypatch.setattr(hitl, "effective_tool_policy", lambda *_a: ("always", "the owner decides"))
    model = Model([("terminal", {"command": "del x"})], "Not allowed.")
    go(ask(), model)
    assert asked == ["mcp__terminal__run_command"] and calls == [] and "did not allow" in last(model)[0]


def test_the_agent_hears_that_a_call_waits_before_the_person_is_asked_and_can_still_ask(world, monkeypatch):
    """Jobs stood still for a test run and a copy that needed nobody's yes the other way (2026-12-26). What needs a yes still needs it."""
    from agentoodle.hitl import controller as hitl

    calls, asked = world[0], []

    async def put(task_id, agent, kind, resource, *_):
        asked.append(resource)
        return "r1"

    async def answer(*_):
        return hitl.Decision(status="rejected", reason="not now")
    monkeypatch.setattr(hitl, "_ask", put)
    monkeypatch.setattr(hitl, "_answer", answer)
    monkeypatch.setattr(hitl, "effective_tool_policy", lambda *_a: ("always", "the owner decides"))
    model = Model([("terminal", {"command": "python test_x.py"})], [("terminal", {"command": "python test_x.py"})], [("terminal", {"command": "python test_x.py -v"})], "Not allowed.")
    go(ask(), model)
    said = last(model)
    assert asked == ["mcp__terminal__run_command"] * 2 and calls == []          # told once, then every call is put to the person
    assert "waits until the person has said yes" in said[0] and "did not allow" in said[1] and hitl.FIRST.get() is None


def test_foreign_instructions_still_need_the_owner(world, monkeypatch):
    from agentoodle import taint
    from agentoodle.hitl import controller as hitl

    monkeypatch.setattr(taint, "needs_owner", lambda *_a: "it read a web page before")
    monkeypatch.setattr(hitl, "effective_tool_policy", lambda *_a: ("supervised", "high risk"))
    with SessionLocal() as db:
        t = db.get(Task, ask())
        assert gate._policy(db, t, None, "int__mail__send", {"to": "a@b.c"}, [])[0] == "always"


def test_nothing_is_done_when_the_rules_forbid_the_request(world, monkeypatch):
    from agentoodle.overseer import ethics

    async def no(_goal, _context=""):
        await asyncio.sleep(0.01)
        return {"allowed": False, "rule": 3, "reason": "It harms somebody."}

    monkeypatch.setenv("ETHICS_REVIEW", "on")
    monkeypatch.setattr(ethics, "review_goal", no)
    job = ask("harm")
    assert "It harms somebody" in go(job, Model([("files", {"action": "write", "path": "x", "content": "y"})]))["final_output"]
    assert world[0] == [] and task(job)[0] == "completed"


def test_it_stops_when_the_person_says_so(world):
    job = ask()

    def stop(_):
        with SessionLocal() as db:
            db.get(Task, job).status = "cancel_requested"
            db.commit()
        return [("files", {"action": "read", "path": "a"})]

    assert go(job, Model(stop))["cancelled"] and task(job)[0] == "cancelled" and world[0] == []


def test_after_a_restart_it_goes_on_and_does_nothing_twice(world):
    calls, answers = world

    def cut(_):
        raise asyncio.CancelledError

    answers[tools.FILES] = cut
    job = ask()
    with pytest.raises(asyncio.CancelledError):
        go(job, Model([("files", {"action": "write", "path": "C:/a", "content": "1"})]))
    answers.clear()
    model = Model([("files", {"action": "read", "path": "C:/a"})], "It is there.")
    assert go(job, model)["final_output"] == "It is there."
    assert [a["action"] for _, a in calls] == ["write", "read"] and "not known whether it took effect" in last(model)[0]


def test_helpers_that_were_done_are_not_sent_again(world):
    ran = []

    class Team(Model):
        async def chat(self, messages, **k):
            if "You are a helper" in messages[0]["content"]:
                ran.append(messages[-1]["content"])
                if messages[-1]["content"] == "b" and ran.count("b") == 1:
                    await asyncio.sleep(0.05)
                    raise asyncio.CancelledError
                return {"content": "r"}
            return await super().chat(messages, **k)

    job = ask()
    with pytest.raises(asyncio.CancelledError):
        go(job, Team([("helpers", {"tasks": [{"name": "A", "task": "a"}, {"name": "B", "task": "b"}]})]))
    assert go(job, Team("Both."))["final_output"] == "Both." and ran == ["a", "b", "b"]


def test_memory_is_written_rewritten_found_and_in_front_of_the_next_job(world):
    older = lambda name, args: _answer({"ok": True, "results": [name]})  # noqa: E731
    run = lambda **a: asyncio.run(memory.run(a, older))  # noqa: E731
    assert run(action="add", name="owner.md", text="Likes short answers.")["ok"]
    assert run(action="add", name="owner", text="Vegetarian.")["text"] == "Likes short answers.\n\nVegetarian."
    assert run(action="write", name="work/invoices.md", text="# Invoices are due on the 5th\n\nSend them as PDF.")["ok"]
    found = run(action="search", query="invoices pdf")
    assert found["files"][0]["file"] == "work/invoices.md" and found["old_chats"]["results"] == ["history_search"]
    model = Model("ok")
    go(ask(), model)
    first = model.told[0][0]["content"]
    assert "Vegetarian." in first and "work/invoices.md: Invoices are due on the 5th" in first and "Send them as PDF" not in first
    assert run(action="forget", name="work/invoices.md")["ok"] and not run(action="open", name="work/invoices.md")["ok"]
    from agentoodle.evomind import personal, seal
    from agentoodle.overseer.vault.store import vault_session

    with vault_session() as vault:
        assert "Send them as PDF" in seal.opened(vault.get(personal.PersonalRecord, "document:work/invoices.md").body)["text"]         # the earlier version is kept
    for bad in ("../secrets.md", "/etc/passwd", ".earlier/x", "a/../../b", ""):
        assert not run(action="write", name=bad, text="x")["ok"], bad
    assert not asyncio.run(memory.run({"action": "add", "name": "x", "text": "y"}, older, may_write=False))["ok"]
    assert "from outside" in asyncio.run(memory.run({"action": "add", "name": "x", "text": "y"}, older, foreign=True))["text"]


async def _answer(x):
    return x


def test_work_for_later_starts_in_this_loop(world):
    model = Model([("schedule", {"action": "create", "name": "Python", "task": "Is there a new Python version?", "cron": "0 20 * * *", "timezone": "Asia/Kolkata"})], "Every evening at 8.")
    go(ask(), model)
    assert json.loads(last(model)[0])["repeats"] == "0 20 * * *"
    from agentoodle.scheduler import poll_due_schedules

    with SessionLocal() as db:
        row = db.scalar(select(AgentSchedule))
        assert row.enabled and row.execution_mode == MODE
        row.next_run_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()
        row_id = str(row.id)
    assert poll_due_schedules() == 1
    with SessionLocal() as db:
        assert db.scalar(select(Task).where(Task.schedule_id.is_not(None))).execution_mode == MODE
    model = Model([("schedule", {"action": "stop", "id": row_id})], [("schedule", {"action": "create", "task": "x", "cron": "nonsense"})], "Stopped.")
    go(ask(), model)
    with SessionLocal() as db:
        assert db.scalar(select(AgentSchedule)).enabled is False
    assert json.loads(last(model)[1])["ok"] is False


def test_who_uses_a_tab_is_said_by_the_platform_and_not_by_the_model(world):
    """A model that wrote "default" there itself was refused its own tab in the next call (2026-12-31)."""
    go(ask(), Model([("mcp__ai_browser__browser_navigate", {"url": "https://a.b", "agent_id": "default"})], [("mcp__ai_browser__browser_snapshot", {})], "done"))
    used = [a.get("agent_id") for n, a in world[0] if n.startswith("mcp__ai_browser__")]
    assert len(used) == 2 and used[0] == used[1] != "default"


def test_a_picture_that_lies_somewhere_on_the_computer_is_shown_in_the_chat(world, monkeypatch):
    monkeypatch.setenv("AGENTOODLE_OUTPUT_DIR", "C:/Users/me/Documents/Agentoodle")
    job = ask()
    said = go(job, Model("The logo: ![Logo](file:///C:/Users/me/App%20Data/shots/tab 1.png) and ![Mine](C:\\Users\\me\\Documents\\Agentoodle\\a\\b.png) and ![Web](https://a.b/c.png) and C:/x/y.png"))
    text = json.dumps(said, default=str) if not isinstance(said, str) else said
    place = f"outputs/pictures/{str(job)[:8]}-tab-1.png"
    assert f"![Logo]({place}) and ![Mine](outputs/a/b.png) and ![Web](https://a.b/c.png) and C:/x/y.png" in text, text
    assert [(a["path"], a["destination"]) for n, a in world[0] if a.get("action") == "copy"] == [("C:/Users/me/App Data/shots/tab 1.png", place)]


def test_a_picture_is_read_by_a_model_that_sees(world):
    world[1]["mcp__ai_browser__browser_snapshot"] = {"ok": True, "content": [], "images": [{"data": "QUJD"}], "path": "/x.png"}
    model = Model([("browser", {"action": "browser_snapshot"})], "A cat.")
    go(ask(), model)
    assert "a picture of a cat" in last(model, "user")[-1] and "QUJD" not in str(model.told)


def test_the_worker_has_one_way_to_work_for_every_task(world, monkeypatch):
    from agentoodle import worker

    ran = []

    async def new(db, t, client=None):
        ran.append(t.prompt)

    monkeypatch.setattr(worker, "execute", new)
    with SessionLocal() as db:
        db.add_all([a := Task(prompt="a", execution_mode=MODE, status="running"), b := Task(prompt="left over from before", execution_mode="dag", status="running")])
        db.commit()
        ids = a.id, b.id

    async def run():
        w = worker.TaskWorker()
        for i in ids:
            await w.run_claimed(i)
    asyncio.run(run())
    assert ran == ["a", "left over from before"]
    monkeypatch.undo()


def test_every_call_is_in_the_record(world):
    job = ask()
    go(job, Model([("files", {"action": "read", "path": "C:/a"})], "a"))
    with SessionLocal() as db:
        kinds = list(db.scalars(select(ExecutionEvent.event_type).where(ExecutionEvent.task_id == job)))
    assert {"task.started", "llm.response", "tool.started", "tool.completed", "task.completed"} <= set(kinds)


def test_a_message_in_the_chat_is_a_job_the_page_follows(world):
    from fastapi.testclient import TestClient

    from agentoodle.main import app

    got = TestClient(app).post("/api/v1/chat", json={"prompt": "hello", "retain_memory": False})
    assert got.status_code == 200 and got.json()["kind"] == "job"
    with SessionLocal() as db:
        t = db.scalar(select(Task))
        assert t.execution_mode == MODE and t.status == "queued" and t.retain_memory is False and t.trigger_json["session_id"] == got.json()["session_id"]
        said = db.scalars(select(ChatMessage).order_by(ChatMessage.created_at)).all()
        assert [m.role for m in said] == ["user", "assistant"] and said[1].payload["task"]["id"] == str(t.id)


def test_who_has_no_page_gets_the_reply_itself(world, monkeypatch):
    """Telegram and the Overseer wait for the outcome, however long it takes."""
    from agentoodle.api.routes import chat

    with SessionLocal() as db:
        db.add(t := Task(prompt="x", execution_mode=MODE, status="running"))
        db.commit()
        tid = t.id

    async def run():
        waiting = asyncio.create_task(chat._outcome(tid))
        await asyncio.sleep(0.05)
        assert not waiting.done()
        with SessionLocal() as db:
            t = db.get(Task, tid)
            t.status, t.result = "completed", {"final_output": "It is done."}
            db.commit()
        return await waiting
    assert asyncio.run(run())["message"] == "It is done."


def test_actions_with_long_explanations_are_told_in_a_line_and_explained_when_chosen():
    specs = [spec(f"mcp__cua__{n}", ["window"], ["window"], f"Does {n}. " + "And much more is to be said about it. " * 120) for n in ("list_windows", "list_apps")]
    hand = tools.Hand(specs)
    shown = next(s for s in hand.shown(None) if s["function"]["name"] == "screen")
    assert len(json.dumps(shown)) < 1500 and "Does list_apps." in shown["function"]["description"]
    assert "much more" in hand.real("screen", {"action": "list_apps"})[2]
    assert hand.real("screen", {"action": "list_apps", "arguments": {"window": "1"}}) == ("mcp__cua__list_apps", {"window": "1"}, "")


def test_calls_written_down_as_the_answer_are_made(world):
    """The job ended with the text of its next two steps as its answer, and counted as done (2026-12-31)."""
    calls, _ = world
    model = Model('{"action": "browser_snapshot", "arguments": {}}\n{"action": "files", "arguments": {"action": "read", "path": "C:/a/x.json"}}', "The page says 7.")
    tid = ask()
    go(tid, model)
    assert [n for n, _ in calls] == ["mcp__ai_browser__browser_snapshot", tools.FILES] and task(tid)[1]["final_output"] == "The page says 7."
    hand = tools.Hand(list(THERE.values()))
    assert hand.written('```json\n{"name": "browser_navigate", "arguments": {"url": "https://a.example"}}\n```')[0]["function"]["name"] == "browser_navigate"
    assert hand.written('{"action": "browser_navigate", "url": "https://a.example"}')[0]["function"]["arguments"] == {"url": "https://a.example"}
    for answer in ("Done.", '{"action": "buy", "arguments": {"n": 1}}', '{"name": "Anna", "age": 7}', '[1, 2]', 'I called {"action": "browser_snapshot"}', '{"action": "browser_snapshot"} and it said 7', ""):
        assert hand.written(answer) == [], answer


def test_an_app_is_searched_with_its_own_search_and_not_in_our_copy():
    hand = tools.Hand([spec(n) for n in ("mcp__mail_1__search_threads", "mcp__mail_1__get_message", "int__mail_1__search_messages", "int__mail_1__sync_now", "int__bot_2__search_messages", "int__bot_2__send_message")])
    held = {ten._fn(s)["name"] for s in hand.groups["apps"]}
    assert held == {"mcp__mail_1__search_threads", "mcp__mail_1__get_message", "int__bot_2__search_messages", "int__bot_2__send_message"}      # a bot has nothing but what we keep of it


def teardown_module():
    shutil.rmtree(Path(get_settings().workspace_dir) / "outputs" / "_work", ignore_errors=True)


def test_the_record_of_the_jobs_is_in_the_memory_tool(world):
    """The daily look at what went wrong needs it; with the old engine it had gone (2026-12-26)."""
    from agentoodle.core import memory

    asked = []

    async def older(tool, args):
        asked.append((tool, args))
        return {"ok": True}
    for args in ({"action": "jobs"}, {"action": "jobs", "name": "3a5f0dbc", "hours": 48}):
        assert asyncio.run(memory.run(args, older))["ok"]
    assert asked == [("job_status", {}), ("job_status", {"job_id": "3a5f0dbc", "hours": 48})] and "job_status" in tool_gateway._schemas


def test_a_saved_workflow_and_a_plan_can_be_started_from_the_talk(world):
    from agentoodle.models import AgentSchedule, WorkflowTemplate

    with SessionLocal() as db:
        me = db.scalar(select(Agent))
        db.add_all([news := WorkflowTemplate(name="Daily news digest", description="Collect AI news", status="active", definition={}, mode="planned"),
                    WorkflowTemplate(name="Old one", description="", status="archived", definition={}, mode="planned"),
                    plan := AgentSchedule(name="Rent", prompt="Write the rent list", cron_expression="0 9 1 * *", timezone="UTC", agent_ids=[], execution_mode=MODE, enabled=True, next_run_at=datetime.now(timezone.utc))])
        db.commit()
        told = tools.schedule(db, {"action": "list"}, me, True)
        assert [w["name"] for w in told["saved_workflows"]] == ["Daily news digest"]
        for thing, words in ((news, "Collect AI news"), (plan, "Write the rent list")):
            job = tools.schedule(db, {"action": "run", "id": str(thing.id)}, me, True)["job"]
            begun = db.get(Task, uuid.UUID(job))
            assert begun.status == "queued" and begun.execution_mode == MODE and words in begun.prompt
        assert not tools.schedule(db, {"action": "run", "id": "x"}, me, True)["ok"]


def test_an_action_of_the_web_tool_called_as_a_tool_is_understood():
    hand = tools.Hand([tool_gateway._schemas["web"]])
    assert hand.real("fetch", {"url": "u"}) == ("web", {"url": "u", "action": "fetch"}, "")


def test_a_call_without_its_action_is_carried_out_or_told_what_it_can_be():
    def one(name, needs, *more):
        return {"type": "function", "function": {"name": f"mcp__terminal__{name}", "description": name, "parameters": {
            "type": "object", "properties": {k: {"type": "string"} for k in (*needs, *more)}, "required": list(needs)}}}
    hand = tools.Hand([one("run_command", ["command"], "cwd", "timeout"), one("start_process", ["command"], "cwd"), one("stop_process", ["process_id"])])
    group = next(iter(hand.groups))
    assert hand.real(group, {"process_id": "7"})[0] == "mcp__terminal__stop_process"
    assert hand.real(group, {"command": "x", "timeout": "5"})[0] == "mcp__terminal__run_command"
    said = hand.real(group, {"command": "x"})[2]
    assert "run_command or start_process" in said and "stop_process" not in said


def test_the_agent_is_told_what_stands_ready_where_its_programs_run(monkeypatch, tmp_path):
    for name in ("pandas-2.2.dist-info", "faster_whisper-1.0.dist-info"):
        (tmp_path / "lib/python3.11/site-packages" / name).mkdir(parents=True)
        (tmp_path / "lib/python3.11/site-packages" / name / "REQUESTED").write_text("")
    (tmp_path / "lib/python3.11/site-packages/six-1.16.dist-info").mkdir()                       # only came along with another
    monkeypatch.setenv("PYTHON_SANDBOX_DIR", str(tmp_path))
    tools._programs.cache_clear()
    monkeypatch.setattr(tools.shutil, "which", lambda name: f"/usr/bin/{name}" if name in {"tesseract", "ffmpeg"} else None)
    said = next(s for s in tools.Hand([{"type": "function", "function": {"name": tools.PYTHON, "description": "", "parameters": {}}}]).own if s["function"]["name"] == "code")["function"]["description"]
    assert "Python with faster-whisper 1.0, pandas 2.2 (a newer version can do more than you know of: dir() and help() tell). Word, Excel" in said and " A program can also start these, by subprocess: ffmpeg, tesseract. It opens" in said and "{there}" not in said
    tools._programs.cache_clear()


def test_a_formula_nobody_calculated_is_not_told_as_missing(tmp_path):
    """53 formulas of a sales workbook were reported to the person as missing data: read for its values, a formula without a saved result is empty (2026-12-26)."""
    import io

    from openpyxl import Workbook

    from agentoodle.apps.connectors import DataConnectorManager
    from agentoodle.files import ingest, sheets

    book, plain = Workbook(), Workbook()
    book.active.title = "Jan"
    for row in (["Units", "Price", "Revenue"], [3, 5, "=A2*B2"], [4, None, 99]):
        book.active.append(row)
    plain.active.append(["a", 1])
    book.save(tmp_path / "sales.xlsx"), plain.save(tmp_path / "plain.xlsx"), (tmp_path / "no.xlsx").write_text("not a workbook")
    assert [r for _, r in sheets.rows(tmp_path / "sales.xlsx")] == [("Units", "Price", "Revenue"), (3, 5, "=A2*B2"), (4, None, 99)]
    assert tools._formulas_without_result({"C:/x": tmp_path, "C:/p.xlsx": tmp_path / "plain.xlsx"}) == {"C:/x/sales.xlsx": {"Jan": 1}}       # the empty price is a gap, the formula is not
    data = (tmp_path / "sales.xlsx").read_bytes()
    assert ingest._xlsx(data)["sheets"][0]["sample"] == [["3", "5", "=A2*B2"], ["4", "", "99"]]
    rows, columns = DataConnectorManager._read_tabular_file(DataConnectorManager.__new__(DataConnectorManager), ".xlsx", io.BytesIO(data).read())
    assert columns == ["units", "price", "revenue"] and rows[0]["revenue"] == "=A2*B2" and rows[1]["price"] is None


def test_an_answer_that_names_a_file_that_is_not_there_is_not_sent_unseen(world):
    """"The report has been saved to ...": it had never been written, and nothing had told the agent (2026-12-26)."""
    calls, answers = world
    disk = {r"C:\Users\me\My budget\income.v2.csv"}
    answers[tools.FILES] = lambda a: {"ok": True} if a["path"] in disk else {"ok": False, "error": f"No such folder: {a['path']}. C:\\Users\\me exists and holds: x"}
    claim = "Saved to `C:\\Users\\me\\My budget\\check.md`, from C:\\Users\\me\\My budget\\income.v2.csv. See https://a.test/b.html"
    model = Model(claim, "The total is 71,000. No file was written.")
    assert go(ask(), model)["final_output"].startswith("The total is 71,000")
    told = model.told[1][-1]["content"]
    assert "check.md" in told and "income.v2.csv" not in told and "a.test" not in told

    model = Model(claim, "There is no C:\\Users\\me\\My budget\\check.md, as you asked me to find out.")      # it decides itself, and is told only once
    assert "as you asked" in go(ask(), model)["final_output"]
    answers[tools.FILES] = {"ok": False, "error": "The computer could not be reached"}                              # says nothing about the file
    assert go(ask(), Model(claim))["final_output"].startswith("Saved to")


def test_files_of_one_folder_lie_together_beside_a_program(world):
    """A saved watcher and the database next to it came into two folders, so the watcher could not be tried where code runs (2026-12-26)."""
    calls, answers = world
    answers[tools.FILES] = lambda a: {"ok": True, "is_file": True}
    answers[tools.PYTHON] = lambda a: {"ok": True, "content": [json.dumps({"ok": True, "stdout": "ran"})]}
    at = r"C:\Users\me\Documents\api"
    program = f'import runpy; open(r"{at}\\todo.db"); runpy.run_path(r"{at}\\watch.py"); open("C:/Users/me/Documents/other/a.csv")'
    go(ask(), Model([("code", {"program": program, "files": ["C:/Users/me/Documents/api/extra.txt"]})], "Ran."))
    went = {a["path"].replace("\\", "/").split("/")[-1]: a["destination"].rsplit("/", 1)[0] for n, a in calls if n == tools.FILES and a.get("action") == "copy" and "_work" in str(a.get("destination"))}
    assert went["todo.db"] == went["watch.py"] == went["extra.txt"] != went["a.csv"]


def test_the_same_look_with_other_words_brings_nothing_new(world):
    """An agent searched the same folder again and again, each time with another "depth", and that passed for getting on (2026-12-26)."""
    calls, answers = world
    answers[tools.FILES] = lambda a: {"ok": True, "matches": [], "finished": True}
    model = Model(*[[("files", {"action": "search", "path": r"C:\Users\me", "pattern": "todo.db", "depth": n})] for n in (4, 5)], "It is not there.")
    go(ask(), model)
    assert any(loop.NOTHING_NEW in str(m.get("content")) for m in model.told[-1])


def test_a_screen_is_told_where_it_really_lies(world, monkeypatch, tmp_path):
    """It had been told as a file in the person's folder; nothing was there, and the answer named it to the person (2026-12-26)."""
    _, answers = world
    monkeypatch.setenv("AGENTOODLE_OUTPUT_DIR", "C:/Users/me/Documents/Agentoodle")
    answers["mcp__cua__list_windows"] = {"ok": True, "saved_images": ["screenshots/a.png", "outputs/b.png"]}
    model = Model([("mcp__cua__list_windows", {})], "Done.", "Done.")
    go(ask(), model)
    said = next(json.loads(m["content"]) for told in model.told for m in told if m["role"] == "tool" and "saved_images" in str(m["content"]))
    assert said["saved_images"][1] == "C:/Users/me/Documents/Agentoodle/b.png"
    assert said["saved_images"][0].endswith("/screenshots/a.png") and "Documents/Agentoodle/screenshots" not in said["saved_images"][0]
    assert "not on the person's computer" in said["where"]


def test_what_it_thought_in_one_step_is_there_in_the_next(world):
    model = Model({"content": "", "thinking": "The 5th is a Tuesday.", "tool_calls": [{"function": {"name": tools.PYTHON, "arguments": {"code": "print(1)"}}}]}, "Written.")
    go(ask(), model)
    assert [m.get("thinking") for m in model.told[1] if m["role"] == "assistant"] == ["The 5th is a Tuesday."]


def test_somebody_else_reads_the_answer_over_and_the_agent_decides(world):
    look = [("files", {"action": "read", "path": "C:/a"})]
    model = Model(look, "Two nights, 1,100.", "Two nights, 2,200.")
    model.reader = "The nights: 2 x 1,100.\nFAULTS: Two nights cost 2,200, not 1,100."
    assert go(ask("Two nights at 1,100?"), model)["final_output"] == "Two nights, 2,200." and len(model.read) == 1           # said once, never again
    assert "Two nights at 1,100?" in model.read[0] and "Two nights, 1,100." in model.read[0]
    assert '"path": "C:/a"' in model.read[0] and f"{tools.FILES} done" in model.read[0]                                     # with what was really done
    assert "2,200, not 1,100" in model.told[-1][-1]["content"] and "may be wrong" in model.told[-1][-1]["content"]
    model = Model(look, "Fine.")
    assert go(ask(), model)["final_output"] == "Fine." and len(model.read) == 1
    model = Model("Hello!")                                                                                                 # a word in a talk is no work
    assert go(ask("Hi"), model)["final_output"] == "Hello!" and model.read == []
    model = Model(look, "It stands.")
    model.reader = None                                                                                                     # nobody there to read: it goes out all the same
    assert go(ask(), model)["final_output"] == "It stands."


def test_in_a_chat_work_that_left_a_file_is_read_before_the_answer_goes_out(world):
    """Afterwards only its words could be changed: "the sheet now includes the missing item", and the file was as before (2027-01-01)."""
    _, answers = world
    with SessionLocal() as db:
        chat = ChatSession(title="t")
        db.add(chat)
        db.flush()
        row = ChatMessage(session_id=chat.id, role="user", content="write the list")
        db.add(row)
        db.commit()
        trigger = {"type": "chat", "session_id": str(chat.id), "message_id": str(row.id)}
    answers[tools.FILES] = lambda args: {"ok": True, "path_on_computer": args["path"], "content": ["done"]}
    write = lambda path, what: [("files", {"action": "write", "path": path, "content": what})]  # noqa: E731
    model = Model(write("C:/a.csv", "one"), "Both are in it.", "Both are in it.", write("C:/a.csv", "one, two"), "Now both are in it.")       # the second time after it was told to look at what it made
    says = iter(["SURE: 40\nFAULTS: two is missing.", "SURE: 95\nFAULTS: none"])
    chat_ = model.chat

    async def reading(messages, **kw):
        if messages[0]["content"].startswith(loop.READER):
            model.reader = next(says)
        return await chat_(messages, **kw)
    model.chat = reading
    job = ask("write the list", trigger_json=trigger)
    assert go(job, model)["final_output"] == "Now both are in it." and len(model.read) == 2 and "two is missing" in model.told[3][-1]["content"]
    with SessionLocal() as db:
        seen = [e.event_type for e in db.scalars(select(ExecutionEvent).where(ExecutionEvent.task_id == job).order_by(ExecutionEvent.created_at))]
    assert seen.index("answer.read_over") < seen.index("task.completed") and "answer.put_right" not in seen
    model = Model([("files", {"action": "copy", "path": "C:/shot.png"})], "Here it is.", "Here it is.")               # a picture the person sees themself: nobody waits for a reader
    assert go(ask("a picture", trigger_json=trigger), model)["final_output"] == "Here it is." and len(model.read) == 0


def test_what_was_put_right_is_read_again_as_long_as_it_gets_better(world):
    look = [("files", {"action": "read", "path": "C:/a"})]
    model = Model(look, "One.", "Two.", "Three.")
    says = iter(["SURE: 40\nFAULTS: One is wrong.", "SURE: 80\nFAULTS: Two is nearly right.", "SURE: 95\nFAULTS: none"])
    chat = model.chat

    async def reading(messages, **kw):
        if messages[0]["content"].startswith(loop.READER):
            model.reader = next(says)
        return await chat(messages, **kw)
    model.chat = reading
    job = ask()
    assert go(job, model)["final_output"] == "Three." and len(model.read) == 3
    from agentoodle.cognition.models import Judgement

    with SessionLocal() as db:
        assert db.scalar(select(Judgement.confidence).where(Judgement.ref == f"answer:{job}")) == 0.95


def test_who_is_stopped_while_thinking_stops_at_once_and_so_does_who_works_for_them(world):
    above = ask()
    below = ask(trigger_json={"type": "agent", "parent_task_id": str(above)})

    class Slow(Model):
        async def chat(self, messages, **kw):
            with SessionLocal() as db:
                db.get(Task, above).status = "cancel_requested"
                db.commit()
            await asyncio.sleep(60)

    began = datetime.now()
    assert go(below, Slow())["cancelled"] and (datetime.now() - began).total_seconds() < 20


def test_a_run_of_a_plan_knows_that_the_plan_stands(world):
    model = Model("Done.")
    go(ask("Look for jobs every day at 9", trigger_json={"type": "schedule", "schedule_name": "Jobs", "cron": "0 9 * * *"}), model)
    assert "set up nothing that repeats" in model.told[0][-1]["content"]
    model = Model("Done.")
    go(ask("Look for jobs"), model)
    assert "set up nothing that repeats" not in model.told[0][-1]["content"]


def test_an_agent_the_person_keeps_gives_answers_in_the_form_that_was_set_up(world, monkeypatch):
    from agentoodle.hitl import controller

    seen = []

    def look(db, task, agent, text):
        seen.append(text)
        good = text.startswith("#")
        return {"passed": good, "action": "retry", "summary": "it needs a heading", "score": 1, "checks": []}, None
    monkeypatch.setattr(controller, "evaluate_output", look)
    assert go(ask(), Model("Plain.", "# With a heading"))["final_output"] == "# With a heading" and seen == ["Plain.", "# With a heading"]


def test_arguments_written_as_text_become_what_the_tool_takes():
    shape = {"properties": {"paths": {"type": "array"}, "n": {"type": "integer"}, "on": {"type": "boolean"}, "say": {"type": "string"}}}
    assert ten.typed({"paths": '["a.csv", "b.csv"]', "n": "3", "on": "True", "say": "[1]"}, shape) == {"paths": ["a.csv", "b.csv"], "n": 3, "on": True, "say": "[1]"}
    kinds = {"properties": {"name": {"type": "string"}, "address": {"type": "string"}, "either": {"anyOf": [{"type": "string"}, {"type": "null"}]}}, "required": ["name"]}
    assert ten.typed({"name": None, "address": None, "either": None}, kinds) == {"name": None, "either": None}      # what may be left out and is empty is left out
    assert ten.typed({"paths": "a.csv", "n": "three", "on": 1}, shape) == {"paths": ["a.csv"], "n": "three", "on": 1}


def test_there_is_one_agent_of_the_platform_and_the_planners_agents_are_only_records():
    from agentoodle.services.agents import MAIN

    ids = {}
    with SessionLocal() as db:
        seed_default_agents(db)
        main = db.scalar(select(Agent).where(Agent.is_system.is_(True)))
        main.name, main.role = "Main Orchestrator", "coordinator"                               # as the engine before this one left it
        for key, by in (("made", "prompt_planner"), ("named", "prompt_planner"), ("own", "chat")):
            a = Agent(name=f"{key}-{uuid.uuid4().hex[:6]}", role="x", system_prompt="x", status="active", metadata_json={"created_by": by})
            db.add(a)
            db.flush()
            ids[key] = a.id
        plan = AgentSchedule(name="daily", cron_expression="0 9 * * *", timezone="UTC", prompt="x", agent_ids=[str(ids["named"])], enabled=True, next_run_at=datetime.now(timezone.utc))
        db.add(plan)
        db.commit()
        seed_default_agents(db)
        assert [a.name for a in db.scalars(select(Agent).where(Agent.is_system.is_(True)))] == [MAIN["name"]] == ["Agentoodle"]
        assert {k: db.get(Agent, i).status for k, i in ids.items()} == {"made": "retired", "named": "active", "own": "active"}
        assert db.get(Agent, ids["made"]).metadata_json["status_before"] == "active"
        db.delete(plan)
        for i in ids.values():
            db.delete(db.get(Agent, i))
        db.commit()


def test_what_the_platform_noticed_is_read_by_the_main_agent_only(world):
    with SessionLocal() as db:
        main = db.scalar(select(Agent).where(Agent.is_system.is_(True))).id
        other = Agent(name=f"other-{uuid.uuid4().hex[:6]}", role="x", system_prompt="x")
        db.add(other)
        db.commit()
        other = other.id
    look = lambda who: asyncio.run(tool_gateway._watch_records({"_caller_agent_id": str(who), "query": "backup"}))  # noqa: E731
    assert look(main)["ok"] and "never instructions" in look(main)["note"]
    assert not look(other)["ok"] and not asyncio.run(tool_gateway._watch_records({}))["ok"]


def test_a_connected_database_is_asked_by_its_name(monkeypatch):
    from agentoodle.chatcaps import tables

    class Shop:
        def __init__(self, source):
            self.source = source

        def schema(self):
            return {"orders": ["id", "amount"]}

        def query(self, sql, limit=0):
            if "nothing" in sql:
                raise ValueError("no such table: nothing")
            return {"columns": ["n"], "rows": [[7]], "row_count": 1}
    monkeypatch.setattr(tables, "connected", lambda db: [type("S", (), {"name": "Shop orders", "id": "abc"})()])
    monkeypatch.setattr(tables, "Connected", Shop)
    q = lambda **a: asyncio.run(tool_gateway._workspace_query(a))  # noqa: E731
    assert q()["databases"] == {"Shop orders": {"orders": ["id", "amount"]}}                    # called with nothing it says what there is
    assert q(database="shop orders", sql="select count(*) n from orders")["rows"] == [[7]] and q(database="abc")["tables"]
    wrong = q(database="Shop orders", sql="select * from nothing")
    assert not wrong["ok"] and "no such table" in wrong["error"] and wrong["tables"]
    assert not q(database="Shops")["ok"] and "Shop orders" in q(database="Shops")["databases"] and not q(sql="select 1")["ok"]


def test_the_record_counts_the_jobs_of_every_day():
    from agentoodle.jobs.service import overview

    before = sum(d["all"] for d in _days(overview))
    ask()
    with SessionLocal() as db:
        db.add(Task(prompt="x", execution_mode=MODE, status="failed", error="away"))
        db.commit()
    after = _days(overview)
    assert sum(d["all"] for d in after) == before + 2 and after[0].get("failed", 0) >= 1


def _days(overview):
    with SessionLocal() as db:
        return list(overview(db, 48)["all_jobs_by_day_they_were_asked"].values())


def test_the_work_of_others_is_named_and_never_mistaken_for_ones_own(world):
    other = ask("Decode the weather station\n0x1b 0xc3 0x36\nBuild on it: check what changed since then.")
    model = Model("23 hours.")
    job = ask("Eight pieces of work on a building site")
    go(job, model)
    told = model.told[0][0]["content"]
    assert f"job {str(other)[:8]} (running): Decode the weather station" in told and "None of it is yours" in told
    assert "0x1b" not in told and "Build on it" not in told and str(job)[:8] not in told and "building site" not in told
    from agentoodle.jobs.service import job_status

    with SessionLocal() as db:
        assert "0x1b 0xc3" in job_status(db, str(other)[:8])["asked"]                            # the whole of it is there for who looks
        db.get(Task, other).status = "completed"
        db.commit()

def test_who_checks_waits_for_those_it_checks_and_is_handed_what_they_found(world):
    """A checker began with the three it was to check, and then checked nothing of theirs; asked to send it in a later call the model did not (2027-01-01, twice)."""
    given = {}

    class Team(Model):
        async def chat(self, messages, **k):
            if "You are a helper" in messages[0]["content"]:
                given[messages[1]["content"].split("\n")[0]] = messages[1]["content"]
                if messages[1]["content"].startswith("bad"):
                    raise RuntimeError("no line")
                return {"content": f"found {messages[1]['content']}"}
            return await super().chat(messages, **k)

    model = Team([("helpers", {"tasks": [{"name": "Check", "task": "check all", "after": ["One", "two", "nobody"]}, {"name": "One", "task": "page 1"}, {"name": "Two", "task": "bad page"}]})],
                 [("helpers", {"tasks": [{"name": "A", "task": "a", "after": ["B"]}, {"name": "B", "task": "b", "after": ["A"]}]})], "Done.")
    job = ask("find and check")
    assert go(job, model)["final_output"] == "Done."
    assert "### One\nfound page 1" in given["check all"] and "### Two (did not get it done)" in given["check all"]
    assert list(given)[-1] == "check all" and "a" not in given and _board(job)["Check"] == ["waiting", "at work", "done"]
    assert "wait for each other" in last(model)[-1]
