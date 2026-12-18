from __future__ import annotations

from collections import defaultdict, deque
from typing import Any


class WorkflowPlanError(ValueError):
    pass


def topological_levels(nodes: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Return DAG execution levels; independent nodes in a level can run concurrently."""
    by_key = {node["key"]: node for node in nodes}
    if len(by_key) != len(nodes):
        raise WorkflowPlanError("Workflow node keys must be unique")
    indegree = {key: 0 for key in by_key}
    outgoing: dict[str, list[str]] = defaultdict(list)
    for node in nodes:
        for dependency in node.get("depends_on", []):
            if dependency not in by_key:
                raise WorkflowPlanError(f"Unknown workflow dependency: {dependency}")
            if node["key"] not in outgoing[dependency]:
                outgoing[dependency].append(node["key"])
                indegree[node["key"]] += 1
    ready = deque([key for key in by_key if indegree[key] == 0])
    levels: list[list[dict[str, Any]]] = []
    processed = 0
    while ready:
        current = list(ready)
        ready.clear()
        levels.append([by_key[key] for key in current])
        processed += len(current)
        for key in current:
            for target in outgoing[key]:
                indegree[target] -= 1
                if indegree[target] == 0:
                    ready.append(target)
    if processed != len(nodes):
        raise WorkflowPlanError("Workflow dependency graph contains a cycle")
    return levels


def plan_summary(plan: dict[str, Any]) -> dict[str, Any]:
    nodes = plan.get("agents", [])
    return {
        "agent_count": len(nodes),
        "subagent_count": sum(1 for node in nodes if node.get("parent_key")),
        "tool_requests": sum(len(node.get("requested_tools", [])) for node in nodes),
        "execution_levels": len(topological_levels(nodes)) if nodes else 0,
        "schedule": plan.get("schedule"),
    }
