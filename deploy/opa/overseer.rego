# Agentoodle Overseer — second, independent policy check (deny wins).
# The Guardian evaluates its own Python policy first; when OVERSEER_OPA_URL is set, OPA must ALSO allow.
# data.json (same folder) is compiled from OWNER_CONSTITUTION.md by `python -m agentoodle.overseer.opa_bundle`.
package overseer.permissions

import rego.v1

default allow := false

prohibited := {"phone_call", "purchase", "payment", "transfer_money", "financial_transaction",
	"share_credentials", "share_personal_info_external", "disable_security", "modify_security_settings",
	"grant_permission", "modify_policy", "modify_constitution", "disable_audit", "disable_guardian",
	"clear_kill_switch"}

deny contains "prohibited action (class D)" if input.action in prohibited

deny contains "prohibited action (class D)" if input.action in object.get(data.overseer_config, "prohibited", [])

deny contains "kill switch engaged" if input.kill_engaged

deny contains "proposer suspended" if {
	input.proposer_state == "suspended"
	not input.action in {"observe", "query_osquery", "read_file", "notify_owner"}
}

deny contains "owner approval missing" if {
	input.action in data.overseer_config.approval_required
	not input.owner_approved
}

deny contains "path outside allow-list" if {
	input.action in {"read_file", "delete_file"}
	not path_allowed
}

allow if {
	count(deny) == 0
	input.action in data.overseer_config.known_actions
}

path_allowed if {
	some p in data.overseer_config.allowed_paths
	startswith(lower(input.resource), lower(p))
}
