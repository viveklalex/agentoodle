import pytest

from agentoodle.tools.gateway import tool_gateway


def test_workspace_path_traversal_is_blocked():
    with pytest.raises(ValueError, match="escapes"):
        tool_gateway._safe_path("../../etc/passwd")


def test_workspace_path_is_inside_workspace():
    path = tool_gateway._safe_path("notes/readme.txt")
    assert tool_gateway.workspace in path.parents
