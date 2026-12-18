import hmac

from fastapi import Header, HTTPException, status

from agentoodle.config import get_settings


def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    """Optional single-key protection for a trusted, single-tenant MVP deployment."""
    expected = get_settings().api_key
    if not expected:
        return
    if not x_api_key or not hmac.compare_digest(x_api_key, expected):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or missing API key")
