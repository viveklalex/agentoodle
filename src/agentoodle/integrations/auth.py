"""Auth headers for remote (streamable HTTP) MCP servers.

A plugin config may carry ``auth``:

* ``{"type": "bearer", "token_env": "SLACK_USER_TOKEN"}`` – static token from the plugin's encrypted secrets.
* ``{"type": "google_oauth"}`` – Google Workspace MCP servers. Uses ``GOOGLE_ACCESS_TOKEN`` when given, otherwise
  mints a short-lived access token from ``GOOGLE_CLIENT_ID`` / ``GOOGLE_CLIENT_SECRET`` / ``GOOGLE_REFRESH_TOKEN``
  (cached until shortly before expiry).

Secrets are decrypted only in memory (``config["env"]``) and never logged or returned by the API.
"""
from __future__ import annotations

import time
from typing import Any

import httpx

GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
_cache: dict[tuple[str, str], tuple[str, float]] = {}


class AuthError(RuntimeError):
    pass


async def _google_token(env: dict[str, str], token_url: str) -> str:
    if env.get("GOOGLE_ACCESS_TOKEN"):
        return env["GOOGLE_ACCESS_TOKEN"]
    cid, secret, refresh = env.get("GOOGLE_CLIENT_ID"), env.get("GOOGLE_CLIENT_SECRET"), env.get("GOOGLE_REFRESH_TOKEN")
    if not (cid and secret and refresh):
        raise AuthError("Google MCP needs GOOGLE_ACCESS_TOKEN, or GOOGLE_CLIENT_ID + GOOGLE_CLIENT_SECRET + GOOGLE_REFRESH_TOKEN")
    key = (cid, refresh)
    cached = _cache.get(key)
    if cached and cached[1] > time.time() + 60:
        return cached[0]
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.post(token_url, data={"client_id": cid, "client_secret": secret,
                                                  "refresh_token": refresh, "grant_type": "refresh_token"})
    if resp.status_code != 200:
        raise AuthError(f"Google token refresh failed ({resp.status_code}): {resp.text[:200]}")
    data = resp.json()
    token = data.get("access_token")
    if not token:
        raise AuthError("Google token refresh returned no access_token")
    _cache[key] = (token, time.time() + float(data.get("expires_in") or 3000))
    return token


async def http_auth_headers(config: dict[str, Any]) -> dict[str, str]:
    """Headers to send to an HTTP MCP server (static headers + resolved auth)."""
    headers = {str(k): str(v) for k, v in (config.get("headers") or {}).items()}
    auth = config.get("auth") or {}
    env = config.get("env") or {}
    kind = auth.get("type")
    if kind == "bearer":
        token = env.get(auth.get("token_env") or "BEARER_TOKEN")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        elif auth.get("required", True):
            raise AuthError(f"Missing secret {auth.get('token_env') or 'BEARER_TOKEN'}")
    elif kind == "google_oauth":
        headers["Authorization"] = f"Bearer {await _google_token(env, auth.get('token_url') or GOOGLE_TOKEN_URL)}"
    return headers
