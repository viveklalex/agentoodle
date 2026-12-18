from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.apps.generator import app_generator
from agentoodle.apps.storage import AppStorageError, StorageDecision, app_storage_manager, storage_planner
from agentoodle.apps.workspace import workspace_manager
from agentoodle.models import Agent, AppLineage, DataSource, GeneratedApp, Task
from agentoodle.services.audit import record_audit
from agentoodle.services.execution_events import add_execution_event


def _title_from_prompt(prompt: str) -> str:
    """"Create a Data Engineer Jobs board that ..." -> "Data Engineer Jobs"."""
    import re

    match = re.search(r"(?:create|build|make|set up|generate)\s+(?:a|an|the|me a)?\s*(.{3,60}?)\s+(?:board|dashboard|tracker|app)\b",
                      prompt, flags=re.I)
    title = (match.group(1) if match else "").strip(" .,'\"")
    return " ".join(w if w.isupper() else w[:1].upper() + w[1:] for w in title.split())[:80]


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

            spec = await app_generator.generate(prompt, sources)
            spec["storage"] = {
                **decision.as_dict(),
                "source_id": str(sources[0].id) if len(sources) == 1 else None,
                "source_names": [source.name for source in sources],
                "database": (sources[0].config_json or {}).get("database") if sources else None,
                "table": (sources[0].config_json or {}).get("table_name") if sources else None,
                "managed": bool((sources[0].config_json or {}).get("managed_app_data")) if sources else False,
            }
            if spec["title"] in {"Data overview", "AI Board", "Live API dashboard", "New AI Application"}:
                spec["title"] = _title_from_prompt(prompt) or spec["title"]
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
