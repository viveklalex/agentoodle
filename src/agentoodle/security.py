import hmac
import ipaddress
import os
from urllib.parse import urlsplit

from fastapi import Header, HTTPException, status
from fastapi.responses import JSONResponse

from agentoodle.config import get_settings


def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    """Optional single-key protection for a trusted, single-tenant MVP deployment."""
    expected = get_settings().api_key
    if not expected:
        return
    if not x_api_key or not hmac.compare_digest(x_api_key, expected):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or missing API key")


class OwnPageOnly:
    """Only Agentoodle's own page may use Agentoodle from a browser. Any website the owner opens can send requests to this computer: with
    its own name pointed here (a foreign Host) it could read everything, and from its own page (a foreign Origin) it could approve or start
    things. Both are refused. Names reachable from outside a private network have to be listed in ALLOWED_HOSTS (comma separated)."""

    def __init__(self, app) -> None:
        self.app = app
        self.allowed = {h.strip().lower() for h in os.environ.get("ALLOWED_HOSTS", "").split(",") if h.strip()}

    def _own(self, host: str) -> bool:
        name = (urlsplit(f"//{host}").hostname or "").rstrip(".")
        try:
            ipaddress.ip_address(name)
            return True                      # an address is no name somebody else can point here
        except ValueError:
            return "." not in name or name.endswith(".localhost") or name == "host.docker.internal" or name in self.allowed

    def refusal(self, scope) -> str | None:
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        host, origin = headers.get("host", ""), headers.get("origin")
        if not self._own(host):
            return "Agentoodle does not answer under this name. Add it to ALLOWED_HOSTS if it is yours."
        changes = scope["type"] == "websocket" or scope.get("method") not in {"GET", "HEAD", "OPTIONS"}
        if changes and origin is not None and urlsplit(origin).netloc.lower() != host.lower():
            return "Another website may not change anything in Agentoodle."
        return None

    async def __call__(self, scope, receive, send) -> None:
        why = self.refusal(scope) if scope["type"] in {"http", "websocket"} else None
        if why is None:
            await self.app(scope, receive, send)
        elif scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008, "reason": why[:120]})
        else:
            await JSONResponse({"detail": why}, status_code=403)(scope, receive, send)
