from types import SimpleNamespace

from agentoodle.jobs import service


class _DB:
    def __init__(self, orch=None):
        self.orch = orch

    def scalar(self, _q):
        return self.orch


def test_prompt_only_job_runs_as_orchestrator():
    job = SimpleNamespace(agent_ids=[], execution_mode="dag", plan_json=None)
    ids, mode = service.runner_for(_DB(SimpleNamespace(id="o-1")), job)
    assert ids == ["o-1"] and mode == "sequential"


def test_job_with_agents_keeps_them():
    job = SimpleNamespace(agent_ids=["a"], execution_mode="dag", plan_json=None)
    assert service.runner_for(_DB(SimpleNamespace(id="o-1")), job) == (["a"], "dag")


def test_no_previous_run_no_context(monkeypatch):
    monkeypatch.setattr(service, "_latest", lambda db, jid: None)
    assert service.job_facts(_DB(), SimpleNamespace(id="j")) == ""


def test_previous_run_is_carried_forward(monkeypatch):
    last = SimpleNamespace(status="failed", error="timeout on step 2", result=None, finished_at="t", created_at="t")
    monkeypatch.setattr(service, "_latest", lambda db, jid: last)
    assert "timeout on step 2" in service.job_facts(_DB(), SimpleNamespace(id="j"))
