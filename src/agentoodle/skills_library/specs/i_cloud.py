"""I. Cloud and infrastructure. Read first; every change needs approval."""
from agentoodle.skills_library.specs import PY, T

DEFAULTS = {
    "domain": "cloud", "folder": "engineering/infrastructure", "tools": [f"{T}run_command", f"{PY}run_python", "web_fetch"],
    "approve": ["any create, change, scale, delete or deploy on real infrastructure", "anything that costs money"],
    "never": ["print cloud credentials", "delete production resources", "open firewall ports to the internet without explicit request"],
    "not_": ["No credentials are configured for that cloud — explain how to connect instead of guessing."],
}


def _c(name, title, d, trig, use, steps, verify, **kw):
    return {"name": name, "title": title, "d": d, "trig": trig, "use": [use], "steps": steps, "verify": [verify], **kw}


READ_FIRST = "List/describe current state first (read-only commands)."
PLAN = "Show the exact change (command or plan output) and its cost/risk; wait for approval."
SKILLS = [
    _c("cloud-management", "Cloud resources", "Inventory and manage cloud resources across providers.",
       ["cloud", "resources", "account"], "Questions or changes about cloud resources.",
       [READ_FIRST, "Summarise resources, regions, costs.", PLAN, "Apply; re-describe to verify."], "Re-described state matches the plan."),
    _c("aws-operations", "AWS", "Operate AWS with the aws CLI: read first, least privilege, approval for changes.",
       ["aws", "s3", "ec2", "lambda", "iam"], "AWS tasks.", ["aws sts get-caller-identity to confirm the account.", READ_FIRST, PLAN, "Apply; verify."],
       "aws describe/list shows the result."),
    _c("azure-operations", "Azure", "Operate Azure with the az CLI.", ["azure", "az ", "resource group"], "Azure tasks.",
       ["az account show to confirm subscription.", READ_FIRST, PLAN, "Apply; verify."], "az show/list shows the result."),
    _c("gcp-operations", "Google Cloud", "Operate GCP with gcloud.", ["gcp", "google cloud", "gcloud"], "GCP tasks.",
       ["gcloud config list to confirm project.", READ_FIRST, PLAN, "Apply; verify."], "gcloud describe shows the result."),
    _c("kubernetes-management", "Kubernetes", "Inspect and operate clusters with kubectl.", ["kubernetes", "kubectl", "pod", "k8s", "helm"],
       "Cluster tasks.", ["kubectl config current-context — confirm the cluster.", "get/describe/logs first.", PLAN, "Apply; watch rollout status."],
       "Rollout status successful; pods ready.", adapted_from="agentic-awesome-skills/kubernetes-ops"),
    _c("container-management", "Container runtimes", "Docker/Podman containers outside Agentoodle's own stack.", ["container", "podman", "runtime"],
       "Managing containers.", ["ps / inspect / logs first.", PLAN, "Apply; check health."], "Container healthy.",
       never=["stop or remove Agentoodle's own containers unless the person asks"]),
    _c("server-management", "Servers", "Operate Linux and Windows servers: services, updates, logs.", ["server", "service", "systemd", "uptime"],
       "Server administration.", [READ_FIRST, "Check service status and logs.", PLAN, "Apply; confirm service healthy."], "Service healthy after change.",
       adapted_from="agentic-awesome-skills/server-management"),
    _c("network-diagnostics", "Network diagnostics", "Diagnose connectivity, DNS and latency problems.", ["network", "dns", "ping", "can't connect", "latency"],
       "Connectivity problems.", ["Test layer by layer: interface → gateway → DNS → target (ping, nslookup, Test-NetConnection/curl).",
                                  "Report where it breaks with outputs."], "Each layer's test output is shown."),
    _c("firewall-management", "Firewalls", "Review and (with approval) change firewall rules.", ["firewall", "port", "allow", "block"],
       "Opening/closing ports or reviewing rules.", [READ_FIRST, "Explain exposure of each rule.", PLAN, "Apply; test the port."], "Port test matches intent."),
    _c("storage-management", "Disk and object storage", "Find what uses space and free it safely.", ["disk space", "storage", "full", "bucket"],
       "Low disk space or storage tasks.", ["Measure usage by folder (largest first).", "Propose what to remove with sizes.", "Delete only approved items."],
       "Free space increased by the expected amount."),
    _c("monitoring-observability", "Logs, metrics and traces", "Use logs, metrics and traces to understand system behaviour.",
       ["logs", "metrics", "traces", "observability", "dashboard"], "Investigating behaviour or setting up monitoring.",
       ["Find the relevant logs/metrics for the time window.", "Correlate errors with events.", "Report findings with log lines."], "Cited log lines exist."),
    _c("infrastructure-as-code", "Infrastructure as code", "Terraform and configuration management: plan, review, apply.",
       ["terraform", "iac", "ansible", "pulumi"], "Infra changes via code.", ["terraform plan; summarise adds/changes/destroys.",
                                                                       "Any destroy → highlight; approval required.", "apply; verify state."],
       "terraform plan shows no drift after apply.", adapted_from="agentic-awesome-skills/terraform-infrastructure"),
    _c("deployment-management", "Deployments", "Deploy applications with checks and a rollback plan.", ["deploy", "release", "rollout"],
       "Shipping a new version.", ["Pre-checks: tests green, config present.", "Rollback plan written.", PLAN, "Deploy; health check; roll back on failure."],
       "Health check passes on the new version."),
    _c("incident-response", "Production incidents", "Handle outages: stabilise, diagnose, communicate, learn.", ["outage", "incident", "down", "sev"],
       "A production system is failing.", ["Assess impact and severity.", "Stabilise (rollback/restart) with approval.", "Diagnose root cause from evidence.",
                                           "Write timeline and follow-ups."], "Service restored and timeline recorded.",
       adapted_from="agentic-awesome-skills/incident-response"),
]
