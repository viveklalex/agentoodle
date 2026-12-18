"""Platform risk policy: high-risk outward actions need a person unless an agent's own policy says otherwise."""
from agentoodle.db import SessionLocal
from agentoodle.hitl import controller as hitl
from agentoodle.models import AgentHitlConfig, PlatformSetting


def test_high_risk_classification():
    assert hitl.is_high_risk("mcp__microsoft__outlook_send_mail")
    assert hitl.is_high_risk("mcp__discord__send_message")
    assert hitl.is_high_risk("mcp__whatsapp__send_text")
    assert hitl.is_high_risk("int__telegram_001__send_message")
    assert hitl.is_high_risk("mcp__google_gmail__delete_thread")
    assert not hitl.is_high_risk("mcp__discord__read_messages")
    assert not hitl.is_high_risk("mcp__microsoft__outlook_list_messages")
    assert not hitl.is_high_risk("web_search")
    assert not hitl.is_high_risk("app_upsert_record")  # local board update: reversible, runs unattended
    assert not hitl.is_high_risk("mcp__filesystem__write_file")


def test_effective_policy_default_agent_override_and_off():
    with SessionLocal() as db:
        assert hitl.effective_tool_policy(db, None, "mcp__discord__send_message")[0] == "always"
        assert hitl.effective_tool_policy(db, None, "web_search")[0] == "never"
        trusted = AgentHitlConfig(tool_policies={"send_message": "never"})
        assert hitl.effective_tool_policy(db, trusted, "mcp__discord__send_message") == ("never", "agent policy")
        strict = AgentHitlConfig(tool_policies={"web_*": "always"})
        assert hitl.effective_tool_policy(db, strict, "web_search")[0] == "always"
        db.add(PlatformSetting(key=hitl.RISK_SETTING_KEY, value={"high_risk": "allow"}))
        db.commit()
        assert hitl.effective_tool_policy(db, None, "mcp__discord__send_message")[0] == "never"
