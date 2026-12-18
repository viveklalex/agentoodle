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


def test_facts_only_when_asked():
    job = SimpleNamespace(trigger_json={})
    assert service.job_facts(_DB(), job) == ""
