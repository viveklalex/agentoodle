"""Envelope encryption: each sensitive memory has a key of its own, locked with the master key of the vault, which is kept outside the database.

A sealed value is bytes: the locked key (60 bytes: 12 nonce, 32 key, 16 tag), then 12 nonce and the locked content. In a JSON column it is written as {"sealed": base64}.
Names are locked with one key, so that the same name gives the same text; whoever has the database alone sees that two things have the same name, not which."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from functools import lru_cache
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM, AESSIV
from sqlalchemy import JSON, Text
from sqlalchemy.types import TypeDecorator

STRICT_CLASSES = ("personal", "confidential", "highly_sensitive")
_KEY = b"agentoodle-memory-key"
NAME = "sealed:"


@lru_cache(maxsize=4)
def _lock_of(master: bytes) -> AESGCM:
    return AESGCM(master)


def _master() -> bytes:
    from agentoodle.overseer.vault.store import _kek

    return _kek()


def sealed_bytes(raw: bytes) -> bytes:
    own, n1, n2 = secrets.token_bytes(32), secrets.token_bytes(12), secrets.token_bytes(12)
    return n1 + _lock_of(_master()).encrypt(n1, own, _KEY) + n2 + AESGCM(own).encrypt(n2, raw, None)


def opened_bytes(blob: bytes) -> bytes:
    own = _lock_of(_master()).decrypt(blob[:12], blob[12:60], _KEY)
    return AESGCM(own).decrypt(blob[60:72], blob[72:], None)


def sealed(value: Any) -> bytes:
    return sealed_bytes(json.dumps(value, ensure_ascii=False, default=str).encode("utf-8"))


def opened(blob: bytes) -> Any:
    return json.loads(opened_bytes(blob))


def is_sealed(value: Any) -> bool:
    return isinstance(value, dict) and set(value) == {"sealed"}


def closed(value: Any) -> dict[str, str]:
    """For a JSON column."""
    return value if is_sealed(value) else {"sealed": base64.b64encode(sealed(value)).decode("ascii")}


def plain(value: Any) -> Any:
    return opened(base64.b64decode(value["sealed"])) if is_sealed(value) else value


# ---------------------------------------------------------------------------- names: the same name gives the same sealed text, so that a thing is found again by it
@lru_cache(maxsize=4)
def _names(master: bytes) -> AESSIV:
    return AESSIV(hmac.new(master, b"names", hashlib.sha512).digest())


def closed_name(name: str) -> str:
    return name if name.startswith(NAME) or not name else NAME + base64.b64encode(_names(_master()).encrypt(name.encode("utf-8"), None)).decode("ascii")


def plain_name(name: Any) -> Any:
    return _names(_master()).decrypt(base64.b64decode(name[len(NAME):]), None).decode("utf-8") if isinstance(name, str) and name.startswith(NAME) else name


# ---------------------------------------------------------------------------- columns: what is marked as secret is locked on its way into the database, and opened on its way out
class SecretText(str):
    pass


class SecretDict(dict):
    pass


def secret(value: Any) -> Any:
    return SecretText(value) if isinstance(value, str) else SecretDict(value) if isinstance(value, dict) else value if value is None else SecretDict({"value": value})


class SealableText(TypeDecorator):
    impl = Text
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        return closed_name(value) if isinstance(value, SecretText) else value

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        return plain_name(value)

    def compare_values(self, x: Any, y: Any) -> bool:
        return x == y and isinstance(x, SecretText) == isinstance(y, SecretText)


class SealableJSON(TypeDecorator):
    """`{"label": …}` beside other things is locked by itself (`secret_label`); a SecretDict or SecretText as a whole."""
    impl = JSON
    cache_ok = True

    def coerce_compared_value(self, op: Any, value: Any) -> Any:
        return self.impl.coerce_compared_value(op, value)

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        if isinstance(value, SecretText | SecretDict):
            return closed(value)
        if isinstance(value, dict) and isinstance(value.get("label"), SecretText):
            return {**value, "label": closed_name(value["label"])}
        return value

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        value = plain(value)
        if isinstance(value, dict) and isinstance(value.get("label"), str) and value["label"].startswith(NAME):
            return {**value, "label": plain_name(value["label"])}
        return value

    def compare_values(self, x: Any, y: Any) -> bool:
        def kind(v: Any) -> Any:
            return type(v), type(v.get("label")) if isinstance(v, dict) else None
        return x == y and kind(x) == kind(y)
