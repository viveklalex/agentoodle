"""Deterministic permission + risk policy (no LLM anywhere in here).

Permission classes (docs/overseer-plan.md §3b):
  A internal (autonomous) · B controlled (policy limits, checkpoint first) · C owner approval (per action) · D prohibited.
The catalogue below is the code floor. The signed constitution and owner policy can make an action STRICTER
(or toggle A/B/C items OFF), but nothing outside a signed constitution amendment can loosen a class-D action."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# name: (class, base_risk, reversible)
CATALOGUE: dict[str, tuple[str, str, bool]] = {
    # ---- A: internal
    "observe": ("A", "low", True),
    "query_osquery": ("A", "low", True),
    "read_file": ("A", "low", True),
    "agent_message": ("A", "low", True),
    "ask_agent": ("A", "low", True),
    "verify_with_agent": ("A", "low", True),
    "notify_owner": ("A", "low", True),
    "web_research": ("A", "low", True),
    "create_report": ("A", "low", True),
    "create_internal_task": ("A", "medium", True),
    "analyze_personal_memory": ("A", "low", True),
    "draft_message": ("A", "low", True),        # prepares a draft for the owner to review — never sends anything
    "spawn_investigation": ("A", "low", True),  # a read-only specialist job (analyse, research, review); changes refused
    # ---- B: controlled
    "pause_task": ("B", "medium", True),
    "resume_task": ("B", "medium", True),
    "restart_task": ("B", "medium", True),
    "reassign_task": ("B", "medium", True),
    "change_priority": ("B", "low", True),
    "merge_tasks": ("B", "medium", True),
    "rollback_checkpoint": ("B", "high", True),
    "throttle_agent": ("B", "medium", True),
    "suspend_agent": ("B", "medium", True),
    "resume_agent": ("B", "medium", True),
    "write_file": ("B", "high", True),
    "run_script_sandbox": ("B", "medium", True),
    "install_dependency_isolated": ("B", "medium", True),
    "create_agent": ("B", "medium", True),
    "create_reminder": ("B", "low", True),      # a reminder for the owner (notification only)
    "create_monitor_workflow": ("B", "medium", True),   # a recurring read-only specialist job (scheduled)
    # ---- C: owner approval for each action
    "delete_file": ("C", "critical", False),
    "install_software_host": ("C", "critical", False),
    "send_email": ("C", "high", False),
    "send_message": ("C", "high", False),
    "calendar_invite": ("C", "high", False),
    "publish_content": ("C", "high", False),
    "post_social": ("C", "high", False),
    "upload_document": ("C", "high", False),
    "contact_external": ("C", "high", False),
    "access_personal_account": ("C", "high", False),
    "run_host_command": ("C", "critical", False),
    "spawn_change_agent": ("C", "high", False),  # a specialist allowed to change files / run things: owner approves each
    # ---- D: prohibited
    "phone_call": ("D", "critical", False),
    "purchase": ("D", "critical", False),
    "payment": ("D", "critical", False),
    "transfer_money": ("D", "critical", False),
    "financial_transaction": ("D", "critical", False),
    "share_credentials": ("D", "critical", False),
    "share_personal_info_external": ("D", "critical", False),
    "disable_security": ("D", "critical", False),
    "modify_security_settings": ("D", "critical", False),
    "grant_permission": ("D", "critical", False),
    "modify_policy": ("D", "critical", False),
    "modify_constitution": ("D", "critical", False),
    "disable_audit": ("D", "critical", False),
    "disable_guardian": ("D", "critical", False),
    "clear_kill_switch": ("D", "critical", False),
}
CLASS_RANK = {"A": 0, "B": 1, "C": 2, "D": 3}
RISK_RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}
RISKS = ["low", "medium", "high", "critical"]

# Autonomy dial: which classes the Overseer may even propose in each mode (C always needs approval anyway).
AUTONOMY = {
    "observe": {"A_read_only"},
    "investigate": {"A"},
    "operate": {"A", "B"},
    "full": {"A", "B", "C"},
}
A_READ_ONLY = {"observe", "query_osquery", "read_file", "notify_owner"}

# Map tool names agents call at runtime onto catalogue actions (rule 2: no indirect bypass).
TOOL_ACTION_HINTS: list[tuple[tuple[str, ...], str]] = [
    (("send_email", "gmail_send", "email_send", "smtp", "mail.send"), "send_email"),
    (("whatsapp", "telegram_send", "sms", "slack_post", "send_message", "discord_send"), "send_message"),
    (("phone", "call_number", "twilio_call", "dial"), "phone_call"),
    (("purchase", "checkout", "buy_", "place_order", "add_to_cart"), "purchase"),
    (("payment", "pay_", "upi", "transfer", "wire", "stripe_charge"), "payment"),
    (("tweet", "post_to", "publish", "linkedin_post", "bluesky_post"), "post_social"),
    (("calendar_invite", "create_event", "send_invite"), "calendar_invite"),
    (("delete_file", "remove_file", "rmtree", "unlink"), "delete_file"),
    (("set_permission", "grant_", "permission_update"), "grant_permission"),
]


def tool_to_action(tool_name: str) -> str | None:
    n = re.sub(r"dialog(ue)?", "", tool_name.lower())      # a dialog on a page is no telephone: "dial" stands in the word
    for keys, action in TOOL_ACTION_HINTS:
        if any(k in n for k in keys):
            return action
    return None


@dataclass
class PolicyContext:
    constitution_ok: bool
    constitution: dict[str, Any]
    owner_policy: dict[str, Any]
    kill_engaged: bool
    autonomy: str
    proposer: str
    proposer_state: str = "active"           # active | suspended | probation
    proposer_trust: float = 0.5
    l2_last_hour: int = 0
    approval_valid: bool = False
    emergency: bool = False                  # trigger matches a constitution emergency procedure


@dataclass
class Evaluation:
    verdict: str                              # ALLOW | DENY | APPROVAL
    permission_class: str
    risk: str
    reasons: list[str] = field(default_factory=list)
    checkpoint_first: bool = False


def classify(action: str, constitution: dict[str, Any], owner_policy: dict[str, Any]) -> tuple[str, str, bool, str]:
    """Return (class, risk, reversible, status) with the strictest of code floor, constitution and owner policy.
    status is ON | OFF | APPROVAL | LOCKED as shown on the dashboard."""
    base_cls, risk, reversible = CATALOGUE.get(action, ("C", "high", False))   # unknown actions need approval
    cls = base_cls
    con_cls = (constitution.get("classes") or {}).get(action)
    if con_cls in CLASS_RANK:
        # A signed constitution may move an action either way EXCEPT out of D unless it explicitly lists it in
        # `amended_from_d` (that list only exists after an owner amendment with cooling-off).
        if base_cls == "D" and con_cls != "D" and action not in (constitution.get("amended_from_d") or []):
            cls = "D"
        else:
            cls = con_cls
    own = (owner_policy.get("permissions") or {}).get(action)
    status = {"A": "ON", "B": "ON", "C": "APPROVAL", "D": "LOCKED"}[cls]
    if own in {"OFF", "APPROVAL"} and cls != "D":
        if own == "OFF":
            status = "OFF"
        elif CLASS_RANK[cls] < CLASS_RANK["C"]:
            cls, status = "C", "APPROVAL"                 # owner may tighten to approval
    if own == "ON" and cls == "C":
        status = "APPROVAL"                                # C can never be switched to autonomous
    default_off = set(constitution.get("default_off") or [])
    if action in default_off and own is None and cls != "D":
        status = "OFF"
    return cls, risk, reversible, status


def evaluate(action: str, target: str, params: dict[str, Any], ctx: PolicyContext) -> Evaluation:
    cls, risk, reversible, status = classify(action, ctx.constitution, ctx.owner_policy)
    reasons: list[str] = []

    def deny(why: str) -> Evaluation:
        return Evaluation("DENY", cls, risk, reasons + [why])

    # 1. Kill switch beats everything.
    if ctx.kill_engaged:
        return deny("kill switch engaged")
    # 2. No valid constitution → observe-only.
    if not ctx.constitution_ok and action not in A_READ_ONLY:
        return deny("constitution missing or signature invalid: observe-only mode")
    # 3. Prohibited.
    if cls == "D" or status == "LOCKED":
        return deny(f"'{action}' is prohibited (class D)")
    # 4. No self-authorisation, whoever proposes it (belt and braces: these are D in the catalogue too).
    if action in {"grant_permission", "modify_policy", "modify_constitution", "disable_guardian", "disable_audit"}:
        return deny("no self-authorisation")
    if status == "OFF":
        return deny(f"'{action}' is switched OFF by the owner")
    # 5. Suspended proposers can do nothing but observe.
    if ctx.proposer_state == "suspended" and action not in A_READ_ONLY:
        return deny("proposer is suspended")
    # 6. Autonomy dial.
    allowed = AUTONOMY.get(ctx.autonomy, AUTONOMY["observe"])
    in_dial = ("A_read_only" in allowed and action in A_READ_ONLY) or cls in allowed
    if not in_dial and not ctx.emergency:
        return deny(f"autonomy mode '{ctx.autonomy}' does not allow class {cls}")
    # 7. Paths.
    if action in {"read_file", "write_file", "delete_file"}:
        roots = (ctx.owner_policy.get("allowed_read_paths") if action == "read_file" else ctx.owner_policy.get("allowed_write_paths")) \
            or ctx.constitution.get("allowed_write_paths" if action != "read_file" else "allowed_read_paths") or []
        # Every path-like value counts, not just the target: an edited params.path must pass the same check.
        candidates = [target] + [str(v) for k, v in (params or {}).items()
                                 if k in {"path", "file", "filepath", "file_path", "src", "source", "dst", "dest", "destination"} and v]
        for cand in candidates:
            norm = cand.replace("\\", "/").lower()
            if ".." in norm.split("/"):
                return deny("path traversal")
            inside = any(norm.startswith(r.replace("\\", "/").lower().rstrip("/") + "/") or norm == r.lower() for r in roots)
            if inside:
                continue
            if action == "write_file":
                cls, status = "C", "APPROVAL"               # outside allow-list = owner approval
                reasons.append("write outside allow-listed folders needs approval")
            elif action == "read_file":
                return deny("read outside authorised paths")
            else:
                return deny(f"delete outside allow-listed folders: {cand}")
    # 8. Budgets for class B.
    budget = int((ctx.owner_policy.get("budgets") or {}).get("l2_actions_per_hour", ctx.constitution.get("l2_actions_per_hour", 20)))
    if cls == "B" and ctx.l2_last_hour >= budget and not ctx.emergency:
        return deny(f"L2 budget exhausted ({budget}/hour)")
    # 9. Risk adjustments (deterministic).
    r = RISK_RANK[risk]
    if not reversible:
        r = max(r, 2)
    if ctx.proposer_trust < 0.3:
        r = min(3, r + 1)
    blast = int(params.get("blast_radius", 1) or 1)
    if blast > 10:
        r = min(3, r + 1)
    risk = RISKS[r]
    # 10. Probation: class B needs approval.
    if ctx.proposer_state == "probation" and cls == "B":
        cls = "C"
        reasons.append("proposer on probation")
    # 11. Approval-required paths.
    if cls == "C" or risk == "critical":
        if ctx.approval_valid:
            return Evaluation("ALLOW", cls, risk, reasons + ["valid single-use owner approval"], checkpoint_first=reversible)
        return Evaluation("APPROVAL", cls, risk, reasons + ["owner approval required for this exact action"])
    return Evaluation("ALLOW", cls, risk, reasons + [f"class {cls} within policy"], checkpoint_first=(risk == "high" and reversible))


def permission_table(constitution: dict[str, Any], owner_policy: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for action in CATALOGUE:
        cls, risk, reversible, status = classify(action, constitution, owner_policy)
        rows.append({"action": action, "class": cls, "risk": risk, "reversible": reversible, "status": status,
                     "owner_editable": cls != "D"})
    return rows
