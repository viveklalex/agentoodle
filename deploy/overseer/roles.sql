-- Optional least-privilege DB roles for the Overseer (run once as the DB owner; change the passwords).
-- Brain: read everything, write only its own observations/decisions/proposals/messages. Cannot touch policy,
-- verdicts, approvals, kill switch or the audit chain. Use it via OVERSEER_BRAIN_DATABASE_URL.
CREATE ROLE overseer_ro LOGIN PASSWORD 'change_me_brain';
GRANT CONNECT ON DATABASE agentoodle TO overseer_ro;
GRANT USAGE ON SCHEMA public TO overseer_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO overseer_ro;
GRANT INSERT, UPDATE ON overseer_events, overseer_cursors, overseer_decisions, overseer_proposals,
      overseer_messages, overseer_briefings, overseer_world_items, overseer_sensor_status, overseer_agent_trust TO overseer_ro;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO overseer_ro;
REVOKE INSERT, UPDATE, DELETE ON overseer_policies, guardian_verdicts, overseer_approvals, overseer_kill_switch,
      overseer_audit, overseer_owner_sessions FROM overseer_ro;
-- Guardian/Gateway keep the normal application role.
