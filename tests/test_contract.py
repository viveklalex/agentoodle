"""Deterministic Outcome Contracts v1 (core/contract.py)."""
from agentoodle.core import contract
from agentoodle.db import SessionLocal
from agentoodle.models import ApprovalRequest, Task


def _make_task(db, prompt: str, answer: str, status: str = "completed") -> Task:
    t = Task(prompt=prompt, agent_ids=[], status=status, result={"final_output": answer})
    db.add(t)
    db.commit()
    return t


def test_all_objective_claims_proved():
    with SessionLocal() as db:
        t = _make_task(
            db,
            "Get sales summary",
            "Total revenue was $4,350 (12.5% growth). Source: https://example.com/report. Saved to C:/outputs/sales.xlsx.",
        )
        steps = [
            {
                "tool": "web",
                "what": "Read report",
                "ok": True,
                "with": {"url": "https://example.com/report"},
                "came_back": "Revenue: $4,350, growth 12.5%",
            },
            {
                "tool": "files",
                "what": "Write Excel",
                "ok": True,
                "with": {"path": "C:/outputs/sales.xlsx"},
                "came_back": "wrote sales.xlsx",
            },
        ]
        changes = [{"path": "C:/outputs/sales.xlsx", "did": "made", "can_undo": True}]
        out = contract.verify_task(db, t, steps, changes, [])
        assert out["verdict"] == "proved"
        assert out["gaps"] == 0
        assert out["proved"] == out["total"]


def test_hallucinated_number_link_and_missing_file_flagged_as_gaps():
    with SessionLocal() as db:
        t = _make_task(
            db,
            "Check prices",
            "Price is ₹9,999. See https://fake.example/item. Saved to C:/outputs/missing.xlsx.",
        )
        steps = [
            {"tool": "web", "what": "Fetch page", "ok": True, "with": {"url": "https://real.example/item"}, "came_back": "Price is ₹499"},
            {"tool": "browser", "what": "Open tab", "ok": False, "with": {}, "came_back": "timeout"},
        ]
        out = contract.verify_task(db, t, steps, [], [])
        assert out["verdict"] == "gap"
        by_id = {c["id"]: c for c in out["clauses"]}
        assert by_id["tool_reliability"]["status"] == "gap"
        assert by_id["links_grounded"]["status"] == "gap"
        assert "https://fake.example/item" in by_id["links_grounded"]["items"]
        assert by_id["numbers_grounded"]["status"] == "needs_eyes"
        assert "₹9,999" in by_id["numbers_grounded"]["items"]
        assert by_id["files_verified"]["status"] == "gap"
        assert "C:/outputs/missing.xlsx" in by_id["files_verified"]["items"]


def test_no_lookup_answer_is_honestly_needs_eyes_never_proved():
    with SessionLocal() as db:
        t = _make_task(db, "Tell me a fact", "The market is around $500 billion.")
        out = contract.verify_task(db, t, [], [], [])
        assert out["verdict"] == "needs_eyes"
        assert out["proved"] == 0 and out["needs_eyes"] == 1


def test_a_figure_far_down_in_what_came_back_is_found():
    with SessionLocal() as db:
        t = _make_task(db, "Find the price", "It costs ₹9,999.")
        steps = [{"n": 1, "tool": "web", "ok": True, "with": {}, "came_back": "the beginning only"}]
        assert contract.verify_task(db, t, steps, [], [])["verdict"] == "needs_eyes"
        out = contract.verify_task(db, t, steps, [], [], whole=lambda s: "the beginning only … price ₹9,999" if s["n"] == 1 else "")
        assert {c["id"]: c for c in out["clauses"]}["numbers_grounded"]["status"] == "proved"


def test_a_failure_after_a_success_is_not_called_put_right_and_presses_need_eyes():
    with SessionLocal() as db:
        t = _make_task(db, "Do it", "Done.")
        ok, bad = {"tool": "web", "ok": True, "with": {}, "came_back": ""}, {"tool": "web", "ok": False, "with": {}, "came_back": "timeout"}
        status = lambda steps, cid: {c["id"]: c for c in contract.verify_task(db, t, steps, [], [])["clauses"]}[cid]["status"]
        assert status([ok, bad], "tool_reliability") == "gap" and status([bad, ok], "tool_reliability") == "proved"
        assert status([ok], "no_silent_side_effects") == "proved"
        assert status([ok, {"tool": "mcp__ai_browser__browser_click", "ok": True, "with": {}, "came_back": ""}], "no_silent_side_effects") == "needs_eyes"


def test_unapproved_external_action_flagged_vs_approved_proved():
    from agentoodle.models import Agent

    with SessionLocal() as db:
        ag = Agent(name="TestSender", role="worker")
        db.add(ag)
        db.commit()
        t = _make_task(db, "Send update", "Sent email.")
        lasting = [{"n": 1, "tool": "int__gmail_send", "what": "Send email"}]
        bad = contract.verify_task(db, t, [{"tool": "int__gmail_send", "ok": True, "with": {}, "came_back": "sent"}], [], lasting)
        assert {c["id"]: c for c in bad["clauses"]}["no_silent_side_effects"]["status"] == "needs_eyes"

        db.add(ApprovalRequest(task_id=t.id, agent_id=ag.id, resource_name="int__gmail_send", permission="send", status="approved"))
        db.commit()
        good = contract.verify_task(db, t, [{"tool": "int__gmail_send", "ok": True, "with": {}, "came_back": "sent"}], [], lasting)
        assert {c["id"]: c for c in good["clauses"]}["no_silent_side_effects"]["status"] == "proved"
