from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.apps import meaning
from agentoodle.apps.generator import app_generator
from agentoodle.apps.storage import AppStorageError, StorageDecision, app_storage_manager, storage_planner
from agentoodle.apps.workspace import workspace_manager
from agentoodle.models import Agent, AppLineage, DataSource, GeneratedApp, Task
from agentoodle.services.audit import record_audit
from agentoodle.services.execution_events import add_execution_event


async def _title(prompt: str) -> str:
    """A name for a board that the generator left without one."""
    from agentoodle.llm.judge import ask

    said = await ask("Give the board that REQUEST asks for a name: 2 to 5 words, its subject, in the words of REQUEST, without the word board or dashboard.",
                     f"REQUEST: {prompt[:1500]}", {"type": "object", "required": ["name"], "properties": {"name": {"type": "string"}}}, max_tokens=60) or {}
    return " ".join(str(said.get("name") or "").split())[:80]


async def _existing_source(prompt: str, db: Session) -> DataSource | None:
    """Where the rows of the board are already: the platform's own activity, or a database or API the person connected. None: it needs a store
    of its own. Without this a board of "my agents' performance", or of a connected shop, got an invented, empty table."""
    import json

    from agentoodle.chatcaps.tables import PLATFORM, SQL_KINDS, outline
    from agentoodle.llm.ollama import OllamaClient

    own = [s for s in db.scalars(select(DataSource).where(DataSource.status == "active", DataSource.kind.in_([*SQL_KINDS, "rest"]))
                                         .order_by(DataSource.created_at).limit(40)) if not (s.config_json or {}).get("managed_app_data")]
    connected = {f"connected_{n}": s for n, s in enumerate(own, 1)}
    places = {"own_activity": f"what this app itself did: {', '.join(PLATFORM)}", "entered_from_now_on": "rows that do not exist yet: the person will type them in or agents will collect them "
              "(expenses, tasks, applications, leads, news, findings)", **{k: f"what the person connected, {outline(s)}" for k, s in connected.items()},
              "somewhere_else": "a file, a website or a database that is not listed here"}
    schema = {"type": "object", "additionalProperties": False, "required": ["one_row_is", "place"], "properties": {
        "one_row_is": {"type": "string"}, "place": {"type": "string", "enum": list(places)}}}
    system = ("A person wants a board in an app that runs AI agents and jobs. Where are the rows it shows? JSON\none_row_is: what one row stands for, max 6 words\nplace: exactly one of\n"
              + "\n".join(f"- {k}: {v}" for k, v in places.items())
              + ("\nA connected database only when the person names it, or when the board is about the very things it already holds; "
                 "keeping or tracking something new is entered_from_now_on." if own else ""))
    try:
        reply = await OllamaClient().chat([{"role": "system", "content": system}, {"role": "user", "content": prompt[:2000]}],
                                          temperature=0.0, response_format=schema, max_tokens=80)
        place = str(json.loads(reply.get("content") or "{}").get("place") or "")
    except Exception:  # noqa: BLE001 - unanswered: a table of its own, as before
        return None
    if place == "own_activity":
        return platform_source(db)
    return connected.get(place)


def platform_source(db: Session) -> DataSource:
    """The one data source that reads the platform's own activity, live and read-only."""
    from agentoodle.chatcaps.tables import platform_schema

    source = db.scalar(select(DataSource).where(DataSource.kind == "platform", DataSource.status == "active"))
    if source is None:
        source = DataSource(name="Agentoodle activity", kind="platform", config_json={"read_only": True})
        db.add(source)
    if source.schema_json != platform_schema():
        source.schema_json = platform_schema()
    db.flush()
    return source


class AppCreationService:
    """Shared creation path for the UI/API and the agent Tool Gateway."""

    async def create(
        self,
        db: Session,
        *,
        prompt: str,
        source_ids: list[UUID] | None = None,
        created_by_agent_id: UUID | None = None,
        created_by_task_id: UUID | None = None,
    ) -> GeneratedApp:
        source_ids = source_ids or []
        if created_by_agent_id and not db.get(Agent, created_by_agent_id):
            raise ValueError("Creating agent not found.")
        if created_by_task_id and not db.get(Task, created_by_task_id):
            raise ValueError("Creating task not found.")

        sources: list[DataSource] = []
        if not source_ids and (there := await _existing_source(prompt, db)) is not None:
            source_ids = [there.id]
        decision = await storage_planner.decide(prompt, has_external_sources=bool(source_ids))
        if source_ids:
            sources = list(db.scalars(select(DataSource).where(
                DataSource.id.in_(source_ids), DataSource.status == "active"
            )))
            if len(sources) != len(set(source_ids)):
                raise ValueError("One or more selected data sources are missing or stopped.")

        app = GeneratedApp(
            name="New AI Application", description="Provisioning application workspace.", prompt=prompt,
            app_spec={}, source_ids=[], refresh_seconds=15, created_by_agent_id=created_by_agent_id,
            created_by_task_id=created_by_task_id, status="provisioning",
        )
        db.add(app)
        db.flush()
        provisioned_source: DataSource | None = None
        try:
            if not sources:
                blueprint: dict[str, Any] | None = None
                if decision.backend != "filesystem":
                    blueprint = await workspace_manager.blueprint_from_prompt(prompt)
                try:
                    provisioned_source = app_storage_manager.plan_and_create_source(db, app, blueprint or {}, decision)
                except AppStorageError as exc:
                    if decision.backend != "managed_mysql":
                        raise
                    # The MySQL data plane is optional. When it is not configured or not running,
                    # keep the app usable with isolated per-app JSON storage instead of failing.
                    decision = StorageDecision(
                        backend="local_json",
                        reason=f"Managed MySQL was unavailable ({str(exc)[:200]}); using per-app JSON storage instead.",
                        persistent=True, isolation="per_app_workspace_directory",
                    )
                    provisioned_source = app_storage_manager.plan_and_create_source(db, app, blueprint or {}, decision)
                sources = [provisioned_source]

            meant = await meaning.check(db, prompt, sources)      # asks the person where only they can say what a word means
            spec = await app_generator.generate(prompt + meaning.told(meant, prompt), sources, db=db)
            spec["storage"] = {
                **decision.as_dict(),
                "source_id": str(sources[0].id) if len(sources) == 1 else None,
                "source_names": [source.name for source in sources],
                "database": (sources[0].config_json or {}).get("database") if sources else None,
                "table": (sources[0].config_json or {}).get("table_name") if sources else None,
                "managed": bool((sources[0].config_json or {}).get("managed_app_data")) if sources else False,
            }
            if spec["title"] in {"Data overview", "AI Board", "Live API dashboard", "New AI Application"}:
                spec["title"] = await _title(prompt) or spec["title"]
                spec["description"] = prompt[:300]
            if provisioned_source is not None and provisioned_source.name.startswith("New AI Application"):
                provisioned_source.name = f"{spec['title']} data"[:120]
            app.name = spec["title"]
            app.description = spec["description"]
            app.app_spec = spec
            app.source_ids = [str(source.id) for source in sources]
            app.refresh_seconds = spec["refresh_seconds"]
            app.status = "active"
            db.flush()

            for source in sources:
                db.add(AppLineage(app_id=app.id, source_id=source.id, relation_type="reads_from",
                                  details={"source_name": source.name, "storage_backend": decision.backend}))
            if created_by_agent_id:
                db.add(AppLineage(app_id=app.id, agent_id=created_by_agent_id, relation_type="created_by", details={}))
            if created_by_task_id:
                db.add(AppLineage(app_id=app.id, task_id=created_by_task_id, relation_type="derived_from", details={}))
            record_audit(db, "app.generated", "generated_app", str(app.id),
                         {"storage_backend": decision.backend, "source_ids": app.source_ids, "widgets": len(spec["widgets"])})
            add_execution_event(db, "app.generated", f"AI application created: {app.name}",
                                task_id=created_by_task_id, agent_id=created_by_agent_id,
                                details={"app_id": str(app.id), "storage_backend": decision.backend})
            return app
        except Exception:
            if provisioned_source and (provisioned_source.config_json or {}).get("managed_app_data"):
                try:
                    if provisioned_source.kind == "mysql":
                        app_storage_manager.drop_source_database(provisioned_source)
                    elif provisioned_source.kind == "json_file":
                        app_storage_manager._json_file(provisioned_source).unlink(missing_ok=True)
                except Exception:
                    pass
            raise


app_creation_service = AppCreationService()


def repair_board_ids(db) -> int:
    """Boards from before every widget got an id of its own (generator.own_ids). Changes nothing on the others."""
    from sqlalchemy import select

    from agentoodle.apps.generator import own_ids
    from agentoodle.models import GeneratedApp

    done = 0
    for app in db.scalars(select(GeneratedApp)):
        old = [w for w in (app.app_spec or {}).get("widgets") or [] if isinstance(w, dict)]
        if (new := own_ids(old)) != old:
            app.app_spec, done = {**app.app_spec, "widgets": new}, done + 1
    db.commit()
    return done
