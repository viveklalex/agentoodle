import json
import asyncio

from agentoodle.orchestration import desktop_lease as dl


def test_one_job_on_the_desktop_at_a_time(monkeypatch):
    monkeypatch.setenv("DESKTOP_LEASE_IDLE_SECONDS", "2")
    dl.release("a"), dl.release("b")

    async def run():
        assert await dl.acquire("a")
        assert await dl.acquire("a")                         # the holder keeps it
        assert not await dl.acquire("b", max_wait=0.5)       # another job waits, then gives up
        dl.release("a")
        assert await dl.acquire("b", max_wait=0.5)           # free again
        await asyncio.sleep(2.2)                              # an idle holder loses the desktop
        assert await dl.acquire("c", max_wait=0.5)
        dl.release("c")

    asyncio.run(run())
    assert dl.is_desktop("mcp__cua__click") and not dl.is_desktop("mcp__computer_files__files")


def test_critic_accepts_an_honest_report_of_an_owner_refusal():
    from agentoodle.orchestration import critic

    class Model:   # a strict model that marks the refused part not_done
        async def chat(self, messages, **k):
            if "said_done" in str(k.get("response_format")):
                return {"content": json.dumps({"said_done": [w for w in ("have created the file",) if w in messages[-1]["content"]]})}
            return {"content": json.dumps({"parts": [{"part": "create the file", "evidence": "refused", "status": "not_done"}],
                                           "verdict": "revise", "problems": ["file not created"], "fix": "try the terminal"})}

    used = [{"name": "workspace_write", "arguments": {"path": "C:/x.txt"},
             "result": {"ok": False, "blocked_by": "owner", "final": True, "error": "The owner did not permit this."}}]
    ok = asyncio.run(critic.review(Model(), "Create C:/x.txt", "I could not create the file: you declined the permission.", used))
    assert ok["verdict"] == "pass"
    lie = asyncio.run(critic.review(Model(), "Create C:/x.txt", "I have created the file C:/x.txt.", used))
    assert lie["verdict"] == "revise"
    assert "REFUSED BY THE OWNER" in critic.evidence(used)
