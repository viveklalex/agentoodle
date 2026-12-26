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
