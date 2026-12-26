from uuid import UUID

from sqlalchemy import select

from agentoodle.api.routes.apps import delete_app, stop_app
from agentoodle.api.routes.data_sources import delete_data_source, stop_data_source, resume_data_source
from agentoodle.apps.connectors import DataConnectorManager
from agentoodle.db import SessionLocal
from agentoodle.models import AppLineage, AppVersion, DataSource, GeneratedApp, WorkspaceDataset


def _create_board(db):
    source = DataConnectorManager().upload_file(
        db, name="Lifecycle source", filename="lifecycle.csv",
        content=b"item,status\nalpha,new\nbeta,done\n",
    )
    db.flush()
    app = GeneratedApp(
        name="Lifecycle board", description="A test board", prompt="Create a board",
        app_spec={"title": "Lifecycle board", "widgets": []},
        source_ids=[str(source.id)], refresh_seconds=15, status="active",
    )
    db.add(app)
    db.flush()
    db.add(AppLineage(app_id=app.id, source_id=source.id, relation_type="reads_from", details={}))
    db.add(AppVersion(app_id=app.id, version=1, prompt="Create a board", app_spec={"widgets": []}))
    db.flush()
    return source, app


def test_ai_board_stop_and_delete_remove_versions_and_lineage():
    with SessionLocal() as db:
        _source, app = _create_board(db)
        stopped = stop_app(app.id, db)
        assert stopped["status"] == "stopped"
        result = delete_app(app.id, db=db)
        assert result["status"] == "deleted"
        assert db.get(GeneratedApp, app.id) is None
        assert not list(db.scalars(select(AppLineage).where(AppLineage.app_id == app.id)))
        assert not list(db.scalars(select(AppVersion).where(AppVersion.app_id == app.id)))


def test_workspace_source_stop_resume_and_delete_clean_managed_dataset():
    with SessionLocal() as db:
        source, _app = _create_board(db)
        dataset_id = UUID(source.config_json["dataset_id"])
        stopped = stop_data_source(source.id, db)
        assert stopped["status"] == "stopped"
        resumed = resume_data_source(source.id, db)
        assert resumed["status"] == "active"
        result = delete_data_source(source.id, db)
        assert result["status"] == "deleted"
        assert db.get(DataSource, source.id).encrypted_connection is None
        assert db.get(WorkspaceDataset, dataset_id) is None


def test_boards_keep_their_place_when_their_data_is_read_again():
    from datetime import datetime, timedelta, timezone

    from agentoodle.api.routes.apps import list_apps
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        made = [_create_board(db)[1] for _ in range(3)]
        for age, app in enumerate(made):
            app.created_at = now - timedelta(minutes=age)
        db.flush()
        mine = [str(a.id) for a in made]
        assert [a["id"] for a in list_apps(db) if a["id"] in mine] == mine
        made[2].last_refreshed_at = made[2].updated_at = now + timedelta(minutes=1)      # what opening a board does
        db.flush()
        assert [a["id"] for a in list_apps(db) if a["id"] in mine] == mine
        db.rollback()
