"""One-click sign-in for apps: a click opens the app's own sign-in page, the person allows access there, and the app is connected.

Nothing here knows any app. An app that has an MCP server says itself where its sign-in is (RFC 9728, RFC 8414) and most let a program
register itself (RFC 7591), so nobody has to copy a key. Where an app wants the owner to make a key first (Google, Slack, GitHub), that is
done once for each maker, and every further app of that maker is one click.

What is kept: the tokens, encrypted (integration_credentials). A password never passes through Agentoodle. Every sign-in uses PKCE and a
one-time state; a token is sent to the app it was made for and to nobody else.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import secrets
import time
from typing import Any
from urllib.parse import urlencode, urlsplit, urlunsplit
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.models import IntegrationConnection, IntegrationCredential, PlatformSetting
from agentoodle.services.audit import record_audit

KEYS = "signin_keys"                    # maker of a sign-in -> the encrypted key Agentoodle uses there
CALLBACK = "/api/v1/signin/callback"
WAIT = 900                              # seconds a started sign-in stays open
_open: dict[str, dict[str, Any]] = {}   # state -> a sign-in that was started and has not come back
_done: dict[str, dict[str, Any]] = {}   # state -> how it ended, for the page that is waiting


AGAIN = "Click Sign in again"                   # what only the person can mend says so with these words (drops.py)


class SignInError(RuntimeError):
    """Said to the person as it is."""


def _here(host: str | None) -> bool:
    return host in {"localhost", "127.0.0.1", "::1"}


def _safe(url: Any) -> str:
    """An address a sign-in may use: encrypted, or on this computer."""
    parts = urlsplit(str(url or ""))
    if parts.scheme == "https" or (parts.scheme == "http" and _here(parts.hostname)):
        return str(url)
    raise SignInError("This app names a sign-in address that is not encrypted, so Agentoodle does not use it.")


def _same(a: str, b: str) -> bool:
    return a.rstrip("/") == b.rstrip("/")


# ------------------------------------------------------------------------------------------------ what the app says about itself
async def _json(client: httpx.AsyncClient, url: str) -> dict[str, Any] | None:
    try:
        reply = await client.get(_safe(url), headers={"Accept": "application/json"})
        data = reply.json() if reply.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None
    return data if isinstance(data, dict) else None


async def discover(url: str) -> dict[str, Any]:
    """Where the sign-in of the app behind this MCP address is. Raises SignInError when it has none."""
    parts = urlsplit(_safe(url))
    origin = f"{parts.scheme}://{parts.netloc}"
    async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
        hello = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                 "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "Agentoodle", "version": "1"}}}
        try:
            reply = await client.post(url, json=hello, headers={"Accept": "application/json, text/event-stream"})
        except httpx.HTTPError as exc:
            raise SignInError(f"{parts.netloc} cannot be reached now ({type(exc).__name__}). Try again later.") from exc
        challenge = reply.headers.get("www-authenticate", "")
        named = re.search(r'resource_metadata="?([^",\s]+)', challenge)
        asked = re.search(r'scope="([^"]+)"', challenge)
        about = None
        for place in ([named[1]] if named else []) + [f"{origin}/.well-known/oauth-protected-resource{parts.path.rstrip('/')}",
                                                      f"{origin}/.well-known/oauth-protected-resource"]:
            if about := await _json(client, place):
                break
        about = about or {}
        resource = str(about.get("resource") or url)
        if urlsplit(resource).netloc != parts.netloc:
            raise SignInError("This app names another site as its own, so Agentoodle does not sign in there.")
        issuer = str((about.get("authorization_servers") or [origin])[0])
        at = urlsplit(_safe(issuer))
        base, path = f"{at.scheme}://{at.netloc}", at.path.rstrip("/")
        for place in (f"{base}/.well-known/oauth-authorization-server{path}", f"{base}/.well-known/openid-configuration{path}",
                      f"{base}{path}/.well-known/openid-configuration"):
            meta = await _json(client, place)
            if meta and meta.get("authorization_endpoint") and meta.get("token_endpoint"):
                break
        else:
            raise SignInError("This app has no sign-in that a program can open.")
    if meta.get("issuer") and about and not _same(str(meta["issuer"]), issuer):
        raise SignInError("The sign-in page of this app gives another name than the app does, so Agentoodle does not use it.")
    ways = meta.get("code_challenge_methods_supported")
    if ways and "S256" not in ways:
        raise SignInError("The sign-in of this app lacks a protection Agentoodle needs (PKCE).")
    return {"resource": resource, "issuer": str(meta.get("issuer") or issuer).rstrip("/"), "authorize": _safe(meta["authorization_endpoint"]),
            "token": _safe(meta["token_endpoint"]), "register": _safe(meta["registration_endpoint"]) if meta.get("registration_endpoint") else None,
            "revoke": _safe(meta["revocation_endpoint"]) if meta.get("revocation_endpoint") else None,
            "scopes": asked[1].split() if asked else list(about.get("scopes_supported") or []), "all_scopes": list(meta.get("scopes_supported") or []),
            "auth": list(meta.get("token_endpoint_auth_methods_supported") or []), "names_itself": bool(meta.get("authorization_response_iss_parameter_supported"))}


# ------------------------------------------------------------------------------------------------ the key Agentoodle has at a maker
def _fernet():
    from agentoodle.apps.connectors import DataSourceError
    from agentoodle.apps.connectors import _fernet as fernet

    try:
        return fernet()
    except DataSourceError as exc:
        raise SignInError(f"Agentoodle cannot store a sign-in safely yet: {exc}") from exc


def _keys(db: Session) -> dict[str, Any]:
    row = db.get(PlatformSetting, KEYS)
    return dict(row.value or {}) if row else {}


def _keep_key(db: Session, issuer: str, key: dict[str, Any]) -> None:
    kept = {**_keys(db), issuer: _fernet().encrypt(json.dumps(key).encode()).decode()}
    row = db.get(PlatformSetting, KEYS)
    if row:
        row.value = kept
    else:
        db.add(PlatformSetting(key=KEYS, value=kept))
    db.commit()


def key_for(db: Session, issuer: str) -> dict[str, Any] | None:
    blob = _keys(db).get(issuer)
    try:
        return json.loads(_fernet().decrypt(blob.encode())) if blob else None
    except Exception:  # noqa: BLE001 - the encryption key was changed: a new one is made
        return None


def owners_keys(db: Session) -> list[dict[str, Any]]:
    """The keys the owner put in, without their secret: where they are for, and how many connected accounts use them."""
    used = []
    for conn in db.scalars(select(IntegrationConnection).where(IntegrationConnection.status != "disconnected")):
        try:
            used.append((secret_of(db, conn.id)[1].get("key") or {}).get("client_id"))
        except Exception:  # noqa: BLE001 - connected in another way, or unreadable
            continue
    out = []
    for issuer in _keys(db):
        key = key_for(db, issuer)
        if key is None or key.get("by") == "owner":
            out.append({"issuer": issuer, "maker": urlsplit(issuer).hostname, "page": (key or {}).get("page", ""), "key": f"{key['client_id'][:12]}…" if key else "unreadable",
                        "accounts": used.count(key["client_id"]) if key else 0})
    return out


def forget_key(db: Session, issuer: str) -> bool:
    """Accounts connected with it keep working: each keeps the key it was connected with."""
    row = db.get(PlatformSetting, KEYS)
    if row is None or issuer not in (row.value or {}):
        return False
    row.value = {k: v for k, v in row.value.items() if k != issuer}
    record_audit(db, "integration.key_deleted", "signin_key", issuer, {}, actor_type="user", actor_id="owner")
    db.commit()
    return True


def owners_key(text: str, client_id: str = "", client_secret: str = "") -> dict[str, Any]:
    """The key the owner made at a maker: the file it gave them, or the two values."""
    if text.strip():
        try:
            data = json.loads(text)
        except ValueError:
            raise SignInError("That is not the key file. It is a small .json file that the page offers for download.") from None
        inner = next((v for v in data.values() if isinstance(v, dict) and v.get("client_id")), data) if isinstance(data, dict) else {}
        client_id, client_secret = str(inner.get("client_id") or ""), str(inner.get("client_secret") or "")
    if not client_id.strip():
        raise SignInError("The key has no client ID. Paste the client ID, or choose the downloaded .json file.")
    return {"client_id": client_id.strip(), "client_secret": client_secret.strip() or None, "by": "owner"}


async def _register(meta: dict[str, Any], redirect: str) -> dict[str, Any]:
    way = next((w for w in ("none", "client_secret_post", "client_secret_basic") if w in meta["auth"]), "none")
    ask = {"client_name": "Agentoodle", "redirect_uris": [redirect], "grant_types": ["authorization_code", "refresh_token"],
           "response_types": ["code"], "token_endpoint_auth_method": way, "application_type": "native"}
    async with httpx.AsyncClient(timeout=20) as client:
        try:
            reply = await client.post(meta["register"], json=ask)
            data = reply.json() if reply.status_code in {200, 201} else {}
        except (httpx.HTTPError, ValueError) as exc:
            raise SignInError(f"The app did not answer when Agentoodle introduced itself ({type(exc).__name__}). Try again later.") from exc
    if not isinstance(data, dict) or not data.get("client_id"):
        raise SignInError(f"This app does not accept Agentoodle by itself yet (answer {reply.status_code}). It only admits programs it knows.")
    return {"client_id": data["client_id"], "client_secret": data.get("client_secret"), "way": data.get("token_endpoint_auth_method") or way,
            "redirect": redirect, "by": "itself"}


# ------------------------------------------------------------------------------------------------ the sign-in
async def start(db: Session, app: dict[str, Any], home: str, *, again: UUID | None = None, new_key: bool = False) -> dict[str, Any]:
    """{"open": address of the app's sign-in page, "state"}, or {"needs_key": ...} when the owner has to make a key there first."""
    if not _here(urlsplit(home).hostname):
        raise SignInError("Sign-ins come back to this computer only. Open Agentoodle at http://localhost:8001 and click again.")
    _fernet()                                           # no encryption key: said now, not after the person has signed in
    meta, redirect = await discover(app["url"]), home.rstrip("/") + CALLBACK
    key = key_for(db, meta["issuer"])
    if key and key["by"] == "itself" and key.get("redirect") != redirect:
        key = None
    if new_key and not meta["register"]:                # the owner's key belongs to another account there; accounts connected with it keep it
        key = None
    if key is None:
        if not meta["register"]:
            return {"needs_key": {"maker": urlsplit(meta["issuer"]).hostname, "issuer": meta["issuer"], "redirect": redirect}}
        key = await _register(meta, redirect)
        _keep_key(db, meta["issuer"], key)
    scopes = list(app.get("scopes") or meta["scopes"])
    if "offline_access" in meta["all_scopes"] and "offline_access" not in scopes:
        scopes.append("offline_access")                 # so that nobody has to sign in again every hour
    verifier, state = secrets.token_urlsafe(64), secrets.token_urlsafe(32)
    for old in [s for s, o in _open.items() if o["at"] < time.time() - WAIT]:
        _open.pop(old, None)
    _open[state] = {"at": time.time(), "app": app, "meta": meta, "key": key, "redirect": redirect, "verifier": verifier, "again": again}
    ask = {"response_type": "code", "client_id": key["client_id"], "redirect_uri": redirect, "state": state, "resource": meta["resource"],
           "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode(), "code_challenge_method": "S256",
           **({"scope": " ".join(scopes)} if scopes else {}), **(app.get("ask") or {})}
    page = urlsplit(meta["authorize"])
    return {"open": urlunsplit(page._replace(query="&".join(q for q in (page.query, urlencode(ask)) if q))), "state": state}


def _token_call(key: dict[str, Any], form: dict[str, str]) -> dict[str, Any]:
    form = {**form, "client_id": key["client_id"]}
    if key.get("client_secret") and key.get("way") == "client_secret_basic":
        return {"data": form, "auth": (key["client_id"], key["client_secret"])}
    return {"data": {**form, **({"client_secret": key["client_secret"]} if key.get("client_secret") else {})}}


def _tokens(reply: httpx.Response, before: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        data = reply.json()
    except ValueError:
        data = {}
    if reply.status_code != 200 or not isinstance(data, dict) or not data.get("access_token"):
        why = str(data.get("error_description") or data.get("error") or f"answer {reply.status_code}") if isinstance(data, dict) else "no answer"
        raise SignInError(f"The app did not hand out access: {why[:200]}")
    try:
        lasts = float(data.get("expires_in") or 0)
    except (TypeError, ValueError):
        lasts = 0
    return {"access": data["access_token"], "refresh": data.get("refresh_token") or (before or {}).get("refresh"),
            "until": time.time() + lasts if lasts else None, "scope": data.get("scope") or (before or {}).get("scope"), "id_token": data.get("id_token")}


def _who(id_token: Any) -> dict[str, str]:
    """Whose account it is, from the note the maker sent with the tokens (it came straight from the maker, encrypted)."""
    try:
        body = str(id_token).split(".")[1]
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        return {k: str(data[k])[:160] for k in ("email", "name") if data.get(k)}
    except (IndexError, ValueError, TypeError):
        return {}


def ended(state: str) -> dict[str, Any]:
    return _done.get(state) or {"status": "waiting" if state in _open else "unknown"}


def _end(state: str, **how: Any) -> dict[str, Any]:
    while len(_done) > 50:
        _done.pop(next(iter(_done)))
    _done[state] = how
    return how


async def finish(db: Session, state: str, code: str, issuer: str = "", refused: str = "") -> dict[str, Any]:
    """The person came back from the app's page. The state is good for one use."""
    begun = _open.pop(state, None)
    if begun is None or begun["at"] < time.time() - WAIT:
        return {"status": "failed", "why": "This sign-in is no longer open. Click Connect again in Agentoodle."}
    app, meta, key = begun["app"], begun["meta"], begun["key"]
    try:
        if (issuer and not _same(issuer, meta["issuer"])) or (meta["names_itself"] and not issuer):
            raise SignInError("The answer came from another sign-in page than the one that was opened.")
        if refused or not code:
            raise SignInError("You did not allow access, so nothing was connected." if refused == "access_denied" else f"The app refused: {(refused or 'no answer')[:200]}")
        async with httpx.AsyncClient(timeout=30) as client:
            reply = await client.post(meta["token"], headers={"Accept": "application/json"}, **_token_call(key, {
                "grant_type": "authorization_code", "code": code, "redirect_uri": begun["redirect"], "code_verifier": begun["verifier"], "resource": meta["resource"]}))
        tokens = _tokens(reply)
        who = _who(tokens.pop("id_token", None))
        secret = {"tokens": tokens, "key": key, "token_url": meta["token"], "revoke_url": meta["revoke"], "resource": meta["resource"]}
        from agentoodle.integrations.platform.apps import connected

        conn = await connected(db, app, secret, who, again=begun["again"])
        return _end(state, status="connected", namespace=conn.namespace, name=conn.name)
    except SignInError as exc:
        return _end(state, status="failed", why=str(exc))
    except httpx.HTTPError as exc:
        return _end(state, status="failed", why=f"The app could not be reached ({type(exc).__name__}). Click Connect again.")


# ------------------------------------------------------------------------------------------------ using it afterwards
def secret_of(db: Session, conn_id: UUID, lock: bool = False) -> tuple[IntegrationCredential, dict[str, Any]]:
    ask = select(IntegrationCredential).where(IntegrationCredential.connection_id == conn_id)
    row = db.scalar(ask.with_for_update() if lock else ask)
    if row is None:
        raise SignInError("This app is not signed in. Click Sign in again under Integrations.")
    return row, json.loads(_fernet().decrypt(row.secret_enc.encode()))


def store(row: IntegrationCredential, secret: dict[str, Any]) -> None:
    row.secret_enc, row.fingerprint = _fernet().encrypt(json.dumps(secret).encode()).decode(), "signed in"


def access_token(conn_id: UUID, refused: str | None = None) -> str:
    """The token to use now, renewed when it has run out or when the app just refused it (`refused`). The page and the worker are two
    programs with one sign-in, and many apps accept a renewal once only: whoever comes second waits and takes what the first one got."""
    from agentoodle.db import SessionLocal

    with SessionLocal() as db:
        row, secret = secret_of(db, conn_id, lock=True)
        tokens = secret["tokens"]
        if tokens["access"] != refused and (not tokens.get("until") or tokens["until"] > time.time() + 60):
            return tokens["access"]
        conn = db.get(IntegrationConnection, conn_id)
        if not tokens.get("refresh"):
            why = "The sign-in has run out."
        else:
            try:
                with httpx.Client(timeout=20) as client:
                    reply = client.post(secret["token_url"], headers={"Accept": "application/json"}, **_token_call(secret["key"], {
                        "grant_type": "refresh_token", "refresh_token": tokens["refresh"], "resource": secret["resource"]}))
                if reply.status_code >= 500 or reply.status_code == 429:
                    raise SignInError("The app cannot renew the sign-in right now. It is tried again later.")
                secret["tokens"] = {k: v for k, v in _tokens(reply, tokens).items() if k != "id_token"}
                store(row, secret)
                db.commit()
                return secret["tokens"]["access"]
            except httpx.HTTPError as exc:
                raise SignInError(f"The app cannot be reached to renew the sign-in ({type(exc).__name__}).") from exc
            except SignInError as exc:
                if "tried again" in str(exc):
                    raise
                why = "The app ended the sign-in."
        if conn is not None:
            conn.status, conn.last_error = "error", f"{why} {AGAIN}."
            db.commit()
        raise SignInError(f"{why} The owner has to click Sign in again under Integrations.")


async def sign_out(secret: dict[str, Any]) -> bool:
    """Tell the app that the access is over, so that the token is worth nothing any more. True when the app confirmed it."""
    token = secret["tokens"].get("refresh") or secret["tokens"]["access"]
    if not secret.get("revoke_url"):
        return False
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            return (await client.post(secret["revoke_url"], **_token_call(secret["key"], {"token": token}))).status_code == 200
    except httpx.HTTPError:
        return False


class SignedIn(httpx.Auth):
    """Puts the token on each request to the app it belongs to. The token is fetched for every request, so one that was renewed in the
    meantime is used at once and a connection can stay open for days."""

    def __init__(self, conn_id: str, url: str) -> None:
        self.conn_id, self.host = UUID(str(conn_id)), urlsplit(url).netloc

    async def async_auth_flow(self, request: httpx.Request):
        if request.url.netloc.decode() != self.host:
            yield request
            return
        token = await asyncio.to_thread(access_token, self.conn_id)
        request.headers["Authorization"] = f"Bearer {token}"
        reply = yield request
        if reply.status_code == 401:
            request.headers["Authorization"] = f"Bearer {await asyncio.to_thread(access_token, self.conn_id, token)}"
            yield request
