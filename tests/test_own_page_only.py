import pytest
from fastapi.testclient import TestClient

from agentoodle.main import app


@pytest.mark.parametrize("host,origin,method,refused", [
    ("localhost:8001", None, "GET", False),
    ("localhost:8001", "http://localhost:8001", "POST", False),
    ("127.0.0.1:8001", None, "POST", False),                         # the command line and the computer helper send no Origin
    ("192.168.1.20:8001", "http://192.168.1.20:8001", "POST", False),
    ("evil.example", None, "GET", True),                             # a foreign name pointed at this computer
    ("evil.example:8001", "http://evil.example:8001", "POST", True),
    ("localhost.evil.example", None, "GET", True),
    ("localhost:8001", "http://evil.example", "POST", True),         # a form or script on another website
    ("localhost:8001", "null", "POST", True),
    ("localhost:8001", "http://localhost:3000", "DELETE", True),
])
def test_only_our_own_page_may_use_the_app(host, origin, method, refused):
    headers = {"host": host, **({"origin": origin} if origin else {})}
    got = TestClient(app).request(method, "/api/v1/approvals/00000000-0000-0000-0000-000000000000/approve", headers=headers)
    assert (got.status_code == 403) is refused, got.text
