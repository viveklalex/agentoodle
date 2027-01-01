"""Expose Agentoodle itself as an MCP server (optional dependency)."""
from __future__ import annotations

from uuid import UUID


def build_server(tables: bool = True):
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:
        raise RuntimeError("Install the optional MCP extra: pip install -e '.[mcp]'") from exc

    from sqlalchemy import select

    from agentoodle.core import MODE
    from agentoodle.db import SessionLocal, init_db
    from agentoodle.door import asking, platform
    from agentoodle.models import Agent, Task

    mcp = FastMCP("Agentoodle")

    @mcp.tool()
    def list_agents() -> list[dict]:
        """List registered Agentoodle agents and their lifecycle types."""
        with SessionLocal() as db:
            agents = db.scalars(select(Agent).order_by(Agent.name.asc()))
            return [
                {"id": str(a.id), "name": a.name, "role": a.role, "lifecycle_type": a.lifecycle_type, "status": a.status}
                for a in agents
            ]

    @mcp.tool()
    def create_task(prompt: str, agent_ids: list[str] | None = None) -> dict:
        """Queue an Agentoodle task for registered agents."""
        with SessionLocal.begin() as db:
            ids = agent_ids or []
            for value in ids:
                if not db.get(Agent, UUID(value)):
                    raise ValueError(f"Unknown agent id: {value}")
            task = Task(prompt=prompt, agent_ids=ids, execution_mode=MODE, status="queued", trigger_json={"type": "mcp", "by": "mcp_client"})
            db.add(task)
            db.flush()
            return {"task_id": str(task.id), "status": task.status, "agent_ids": ids}

    @mcp.tool()
    def get_task(task_id: str) -> dict:
        """Get the status and final result of an Agentoodle task."""
        with SessionLocal() as db:
            task = db.get(Task, UUID(task_id))
            if not task:
                raise ValueError("Task not found")
            return {
                "task_id": str(task.id), "status": task.status, "result": task.result,
                "error": task.error, "attempts": task.attempts,
            }

    # ---- shared memory for every coding agent (Claude Code, Cursor, Gemini CLI, Codex…): read, plus attributed notes
    @mcp.tool()
    def memory_recall(query: str, limit: int = 10) -> str:
        """What Agentoodle remembers about a topic, project, file or person (facts with their sources)."""
        from agentoodle.cognition import memory

        with SessionLocal() as db, asking(db, None):              # an agent from outside reads what is common, nothing private
            return memory.recall_text(db, query, limit=max(1, min(limit, 30)))

    @mcp.tool()
    def history_search(query: str, limit: int = 10, agent: str | None = None, days: int | None = None) -> dict:
        """Search past coding-agent conversations (all agents, via CASS plus Agentoodle's own memory)."""
        from agentoodle.cognition import cass

        with SessionLocal() as db, asking(db, None):
            out = cass.history_search(db, query, limit=max(1, min(limit, 50)), agent=agent, days=days)
            db.commit()
            return out

    @mcp.tool()
    def project_summary(path: str) -> dict:
        """Agentoodle's L0/L1/L2 understanding of a project folder, directory or file."""
        from agentoodle.cognition import repo

        with SessionLocal() as db, asking(db, None):
            return repo.summary(db, path)

    @mcp.tool()
    def context_for(task: str) -> str:
        """The context Agentoodle would give an agent for this task: project, decisions, past fixes, findings."""
        from agentoodle.evomind import package

        with SessionLocal() as db, asking(db, None):
            found = package.gather(db, task, history=True)
            db.commit()
            return package.as_text(found)

    @mcp.tool()
    def graph_neighbours(kind: str, key: str, hops: int = 2) -> dict:
        """Multi-hop graph around an entity (kind: project, file, directory, function, class, error, decision…)."""
        from agentoodle.cognition import memory
        from agentoodle.cognition.models import Entity

        with SessionLocal() as db, asking(db, None):
            ent = db.scalar(select(Entity).where(Entity.kind == kind, Entity.key == memory.norm_key(kind, key)))
            if ent is None:
                return {"nodes": [], "edges": [], "error": "unknown entity"}
            return memory.traverse(db, ent, hops=max(1, min(hops, 3)), limit=400)

    @mcp.tool()
    def record_decision(decision: str, project_path: str | None = None, client: str = "mcp") -> dict:
        """Record an implementation decision in Agentoodle's memory, attributed to the calling client. Writes only to
        Agentoodle's own memory, never to files."""
        from agentoodle.cognition import memory

        with SessionLocal() as db, platform(db):
            _open(db, client)
            text = memory.scrub(decision)
            ents = [memory.entity(db, "project", project_path)] if project_path else []
            src = f"mcp:{client[:40]}"
            ep = memory.record(db, src, "decision.recorded", text[:300], {"text": text}, entities=ents,
                               chash=memory.content_hash(src, text))
            d = memory.entity(db, "decision", memory.content_hash(text)[:16], name=text[:120])
            for p in ents:
                memory.assert_fact(db, d, "RELATED_TO", p, source=src, episode=ep, functional=False)
            db.commit()
            return {"ok": True, "episode": str(ep.id)}

    @mcp.tool()
    def tell(text: str, client: str, project_path: str | None = None) -> dict:
        """Tell Agentoodle what you found out, finished or left open, so that the person and their other agents need not find it again. Say it completely: what, where, and how you know.
        client: your name (Claude Code, Codex, Cursor…). It is kept as your word, and weighed against what is known."""
        from agentoodle.cognition import memory

        with SessionLocal() as db, platform(db):
            _open(db, client)
            said, src = memory.scrub(text), f"mcp:{client[:36]}"
            ep = memory.record(db, src, "agent.told", said, {"by": client[:120]}, entities=[memory.entity(db, "project", project_path)] if project_path else [], chash=memory.content_hash(src, said))
            db.commit()
            return {"ok": True, "episode": str(ep.id)}

    # ---- the whole platform (itself.py): what its pages show and change, and the page in front of the person
    @mcp.tool()
    async def platform_open(page: str = "", job: str = "") -> dict:
        """Show the person a page of Agentoodle on their screen (home, agents, jobs, schedules, memory, profile, overseer, …), or with `job` what a job does or brought."""
        from agentoodle import itself

        return await itself.show(page, job)

    @mcp.tool()
    async def platform_find(what: str) -> list[dict]:
        """What can be looked up or changed in Agentoodle, in your own words. Each operation with what it needs; platform_do carries it out."""
        from agentoodle import itself

        return await itself.find(what)

    @mcp.tool()
    async def platform_do(operation: str, arguments: dict | None = None) -> dict:
        """Carry out an operation platform_find named. What deletes is for the person alone; approvals, access and keys are not reachable."""
        from agentoodle import itself

        if itself.deletes(operation):
            return {"ok": False, "error": "From outside nothing is deleted. Open the page for the person with platform_open; they do it there, or ask Agentoodle for it in its chat."}
        return await itself.do(operation, arguments)

    def _open(db, client: str) -> None:
        """Whether agents from outside may tell something, and that one did."""
        from agentoodle.perception import register

        if not register.is_on(db, "agents"):
            raise ValueError("The person has switched off what other agents tell Agentoodle (Memory, Context).")
        register.alive(db, "agents", True, f"{client[:80]} said something")

    if tables:
        init_db()
    return mcp


class Served:
    """The same server at http://localhost:8001/mcp, for every program on this computer that speaks MCP. It stands behind the platform's own door (security.py) and asks for its key when there is one."""

    def __init__(self) -> None:
        self.manager = None

    def made(self):
        """A new one for each start: it can be run once."""
        from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

        self.manager = StreamableHTTPSessionManager(app=build_server(tables=False)._mcp_server, stateless=True, json_response=True)
        return self.manager.run()

    async def __call__(self, scope, receive, send) -> None:
        from fastapi.responses import JSONResponse

        from agentoodle.security import require_api_key

        try:
            require_api_key(next((v.decode("latin-1") for k, v in scope.get("headers") or [] if k == b"x-api-key"), None))
        except Exception:  # noqa: BLE001
            return await JSONResponse({"error": "invalid or missing API key"}, status_code=401)(scope, receive, send)
        if self.manager is None:
            return await JSONResponse({"error": "the MCP server is not there"}, status_code=503)(scope, receive, send)
        await self.manager.handle_request(scope, receive, send)


def run() -> None:
    server = build_server()
    server.run()  # stdio is the default transport for FastMCP


if __name__ == "__main__":
    run()
