from agentoodle.apps.storage import StoragePlanner


def test_job_tracker_uses_isolated_managed_mysql():
    decision = StoragePlanner()._deterministic(
        "Create a job application tracker that stores jobs and updates application status every day."
    )
    assert decision.backend == "managed_mysql"
    assert decision.isolation == "dedicated_database_and_user"
    assert decision.persistent is True


def test_local_file_monitor_uses_filesystem_not_database():
    decision = StoragePlanner()._deterministic(
        "Create a dashboard to track files in my local workspace folder."
    )
    assert decision.backend == "filesystem"
    assert decision.isolation == "workspace_allowlist"


def test_simple_list_uses_per_app_json_storage():
    decision = StoragePlanner()._deterministic(
        "Create a small personal reading list with book title and rating."
    )
    assert decision.backend == "local_json"
    assert decision.isolation == "per_app_workspace_directory"
