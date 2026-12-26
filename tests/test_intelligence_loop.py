"""Plan → act → check → re-plan → learn: the general mechanisms (no per-request rules)."""
from types import SimpleNamespace

from agentoodle.overseer.learning import standing, task_succeeded


def test_procedures_are_promoted_and_retired_by_outcomes():
    p = SimpleNamespace(successes=3, failures=0, helped=1, hurt=0)
    assert standing(p) == "trusted"
    p.hurt = 3
    assert standing(p) == "retired"
    assert standing(SimpleNamespace(successes=1, failures=0, helped=0, hurt=0)) == "candidate"
    ok = SimpleNamespace(status="completed", result={"execution": {"outcome": "success"}, "outputs": [{"output": "x"}]})
    unconfirmed = SimpleNamespace(status="completed", result={"outputs": [{"output": "x", "unverified": ["part"]}]})
    assert task_succeeded(ok) and not task_succeeded(unconfirmed)
