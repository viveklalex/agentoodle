from asyncio import run
from uuid import UUID
from sqlalchemy import select

from agentoodle.apps.connectors import DataConnectorManager, DataSourceError
from agentoodle.apps.generator import AppGenerator
from agentoodle.apps.renderer import AppRenderer
from agentoodle.apps.workspace import workspace_manager
from agentoodle.db import SessionLocal
from agentoodle.models import GeneratedApp, WorkspaceRecord


def _sales_source(db):
    return DataConnectorManager().upload_file(
        db, name="Sales upload", filename="sales.csv",
        content=b"country,revenue,month\nIndia,100,Jan\nUS,250,Jan\nIndia,150,Feb\n",
    )


def test_upload_csv_stores_records_in_postgresql_workspace_tables():
    with SessionLocal() as db:
        source = _sales_source(db)
        db.flush()
        assert source.kind == "workspace"
        assert source.config_json["source_type"] == "file_upload"
        assert source.config_json["row_count"] == 3
        dataset_id = source.config_json["dataset_id"]
        records = list(db.scalars(select(WorkspaceRecord).where(WorkspaceRecord.dataset_id == UUID(dataset_id))))
        assert len(records) == 3
        assert records[0].data_json["country"] in {"India", "US"}


def test_workspace_schema_rejects_unknown_fields_and_queries_aggregates():
    with SessionLocal() as db:
        source = _sales_source(db); db.flush()
        rows = workspace_manager.query(db, source, {"operation": "group_by", "group_by": "country", "aggregate": "sum", "field": "revenue"})
        assert {row["country"]: row["value"] for row in rows} == {"India": 250.0, "US": 250.0}
        dataset = workspace_manager.get_dataset_for_source(db, source)
        try:
            workspace_manager.validate_record(dataset, {"secret_sql": "drop table"})
        except Exception:
            pass
        else:
            raise AssertionError("Unknown fields must be rejected")


def test_app_spec_validation_and_live_renderer():
    with SessionLocal() as db:
        source = _sales_source(db); db.flush()
        generator = AppGenerator()
        spec = generator.validate_spec({
            "title": "Sales Board", "description": "Sales by geography", "refresh_seconds": 15,
            "widgets": [
                {"id": "revenue", "type": "metric", "title": "Rows", "source_id": str(source.id),
                 "query": {"operation": "count"}, "value_field": "value"},
                {"id": "countries", "type": "bar", "title": "Revenue by country", "source_id": str(source.id),
                 "query": {"operation": "group_by", "group_by": "country", "aggregate": "sum", "field": "revenue"},
                 "category_field": "country", "value_field": "value"},
            ],
        }, [source])
        app = GeneratedApp(name=spec["title"], description=spec["description"], prompt="Make a sales board",
                           app_spec=spec, source_ids=[str(source.id)], refresh_seconds=spec["refresh_seconds"])
        db.add(app); db.flush()
        result = run(AppRenderer().render(app, {str(source.id): source}, db))
        assert result["status"] == "active"
        assert result["widgets"][0]["value"] == 3
        assert result["widgets"][1]["rows"][0]["value"] == 250.0


def test_csv_duplicate_or_colliding_headers_keep_both_values():
    with SessionLocal() as db:
        source = DataConnectorManager().upload_file(
            db, name="Duplicate headers", filename="duplicate.csv",
            content=b"Country,country,Revenue,revenue\nIndia,IN,100,200\n",
        )
        db.flush()
        dataset = workspace_manager.get_dataset_for_source(db, source)
        assert [item["name"] for item in dataset.schema_json["columns"]] == [
            "country", "country_2", "revenue", "revenue_2"
        ]
        row = workspace_manager.list_records(db, dataset, 1)[0].data_json
        assert row == {"country": "India", "country_2": "IN", "revenue": "100", "revenue_2": "200"}


def test_workspace_aggregate_streams_more_than_five_thousand_rows():
    with SessionLocal() as db:
        source = _sales_source(db); db.flush()
        dataset = workspace_manager.get_dataset_for_source(db, source)
        for index in range(5005):
            workspace_manager.add_record(db, dataset, {"country": "India", "revenue": 1, "month": "Mar"})
        db.flush()
        count = workspace_manager.query(db, source, {"operation": "count"})
        grouped = workspace_manager.query(db, source, {
            "operation": "group_by", "group_by": "country", "aggregate": "sum", "field": "revenue"
        })
        assert count == [{"value": 5008}]
        assert {item["country"]: item["value"] for item in grouped} == {"India": 5255.0, "US": 250.0}
