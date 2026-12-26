"""Every version that ran well is kept, and one click brings it back.

Updates that break what worked are among the things people complain about most (207 of 277,038 posts counted in 2026 asked for just this), and nobody gives them a way back.
The program of each version lies packed in the database. When a service starts, `begin` looks which version is wanted; if it is an earlier one, that one is unpacked and Python loads the
program from there. A new version that does not come up five times in a row gives way to the last good one by itself. Data is not touched: tables only ever gain columns.

A kept program is only run when its seal is right. The seal is made with a key that lies beside the owner's secrets: whoever can write into the database, but does not see the secrets, cannot bring
program code to the services that do.

This runs before anything else of the program is loaded, so it uses nothing of it. Whatever goes wrong here, the installed version runs.
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import io
import json
import logging
import os
import re
import signal
import sys
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

logger = logging.getLogger("agentoodle.versions")
HOME = Path(__file__).resolve().parent                     # the installed program
CHANNEL = "agentoodle_version"
STEADY = 60                                                # seconds a service has to run before its version counts as one that works
TRIES = 5                                                  # starts in a row without that
KEPT = 12                                                  # programs that lie ready; of older ones the name stays
SECRETS = Path("data/overseer/secrets")
FROM = "AGENTOODLE_RUNS_FROM"                              # programs that a service starts run the same version
TABLES = """
create table if not exists kept_versions (fingerprint text primary key, made_at timestamptz not null default now(), label text not null default '', points jsonb not null default '[]', pack bytea, seal text not null default '', good_at timestamptz);
create table if not exists version_starts (fingerprint text, service text, starts int not null default 0, primary key (fingerprint, service));
create table if not exists version_choice (one int primary key default 1 check (one = 1), fingerprint text not null, instead_of text not null, why text not null default '', by_itself boolean not null default false, at timestamptz not null default now());
"""
running = installed = ""


def _files(home: Path) -> list[Path]:
    return sorted(p for p in home.rglob("*") if p.is_file() and "__pycache__" not in p.parts and p.suffix not in {".pyc", ".pyo"})


def fingerprint(home: Path = HOME) -> str:
    whole = hashlib.sha256()
    for p in _files(home):
        whole.update(p.relative_to(home).as_posix().encode())
        whole.update(hashlib.sha256(p.read_bytes()).digest())
    return whole.hexdigest()[:16]


def pack(home: Path = HOME) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for p in _files(home):
            z.write(p, p.relative_to(home).as_posix())
    return out.getvalue()


def news(home: Path = HOME) -> dict[str, Any]:
    """What this version brings, in the words of whoever made it: the first entry of whats_new.json."""
    try:
        return dict(json.loads((home / "whats_new.json").read_text(encoding="utf-8"))[0])
    except (OSError, ValueError, IndexError, TypeError):
        return {}


def _key(make: bool = False) -> bytes | None:
    """The key for the seals; None for a service that does not see the owner's secrets (it has nothing to lose to a wrong program, and makes no seal)."""
    try:
        there = {p.name for p in SECRETS.iterdir()}
        if not there:
            return None
        if "versions.key" not in there and make:
            with contextlib.suppress(FileExistsError), os.fdopen(os.open(SECRETS / "versions.key", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
                f.write(os.urandom(32))
        return (SECRETS / "versions.key").read_bytes()
    except FileNotFoundError:
        return b"" if SECRETS.is_dir() else None           # the secrets are here and the key is not: nothing can be checked, so nothing fits


def seal(key: bytes, name: str, packed: bytes) -> str:
    return hmac.new(key, name.encode() + b"\0" + packed, hashlib.sha256).hexdigest()


def _connect(**more: Any) -> Any:
    import psycopg

    return psycopg.connect(re.sub(r"^postgresql\+\w+", "postgresql", os.environ["DATABASE_URL"]), connect_timeout=10, autocommit=True, **more)


def _unpacked(db: Any, wanted: str, under: Path) -> Path | None:
    """The program of a kept version on the disk of this service; checked against its fingerprint."""
    home, key = under / wanted / "agentoodle", _key()
    row = db.execute("select pack, seal from kept_versions where fingerprint = %s", (wanted,)).fetchone()
    if not row or not row[0]:
        return None
    if key is not None and not (key and hmac.compare_digest(seal(key, wanted, bytes(row[0])), row[1])):
        logger.warning("the kept version %s does not carry the right seal and is not run", wanted)
        return None
    if not home.is_dir():
        fresh = under / f"{wanted}.{os.getpid()}"
        with zipfile.ZipFile(io.BytesIO(bytes(row[0]))) as z:
            z.extractall(fresh / "agentoodle")
        if not home.parent.exists():
            fresh.rename(home.parent)
    return home if fingerprint(home) == wanted else None


def choose(db: Any, here: str, service: str) -> str:
    """The version this service is to run now: the installed one, the one the person went back to, or the last good one when the installed one does not come up."""
    chosen = db.execute("select fingerprint, instead_of from version_choice").fetchone()
    if chosen and chosen[1] != here:                       # another version was installed since: that is what is wanted now
        db.execute("delete from version_choice where instead_of = %s", (chosen[1],))
        chosen = None
    wanted = chosen[0] if chosen else here
    starts = db.execute("insert into version_starts values (%s, %s, 1) on conflict (fingerprint, service) do update set starts = version_starts.starts + 1 returning starts", (wanted, service)).fetchone()[0]
    if not chosen and starts > TRIES:
        last = db.execute("select fingerprint from kept_versions where good_at is not null and pack is not null and fingerprint <> %s order by good_at desc limit 1", (here,)).fetchone()
        if last:
            db.execute("insert into version_choice (fingerprint, instead_of, why, by_itself) values (%s, %s, %s, true) on conflict (one) do nothing",
                       (last[0], here, f"The new version did not come up: its {service} stopped {TRIES} times in a row before it had run for a minute."))
            db.execute("select pg_notify(%s, '')", (CHANNEL,))
            return last[0]
    return wanted


def begin(path: list[str]) -> list[str]:
    """Where Python is to load the program from. Called once, by the package itself."""
    global running, installed
    if os.environ.get(FROM):
        return [os.environ[FROM]]
    if os.name != "posix" or os.getpid() != 1 or not os.environ.get("DATABASE_URL", "").startswith("postgresql"):
        return path                                        # not one of the services
    service = re.sub(r"\W+", " ", " ".join(a for a in sys.argv if not a.startswith("-"))).strip() or "service"
    service = {"-m": ""}.get(service, service)
    try:
        orig = getattr(sys, "orig_argv", sys.argv)
        service = next((a for a in orig if a.startswith("agentoodle.")), service)
        installed = running = fingerprint()
        with _connect() as db:
            try:
                db.execute(TABLES)
            except Exception:  # noqa: BLE001 - two services made them at the same moment, or this one may not make tables
                logger.debug("tables of the versions", exc_info=True)
            wanted = choose(db, installed, service)
            if wanted != installed:
                home = _unpacked(db, wanted, Path(os.environ.get("TMPDIR", "/tmp")) / "agentoodle-versions")
                if home:
                    running, path = wanted, [str(home)]
                    os.environ[FROM] = str(home)
        threading.Thread(target=_stay, args=(service,), daemon=True, name="versions").start()
    except Exception:  # noqa: BLE001
        logger.warning("the kept versions could not be looked at; the installed one runs", exc_info=True)
    return path


def keep(db: Any, service: str) -> None:
    """This service has run for a while: its version works. The program itself is packed once."""
    db.execute("update version_starts set starts = 0 where fingerprint = %s and service = %s", (running, service))
    if running == installed and (key := _key(make=True)) and not db.execute("select 1 from kept_versions where fingerprint = %s", (installed,)).fetchone():
        new, packed = news(), pack()
        db.execute("insert into kept_versions (fingerprint, label, points, pack, seal) values (%s, %s, %s, %s, %s) on conflict do nothing",
                   (installed, str(new.get("title") or ""), json.dumps(new.get("points") or []), packed, seal(key, installed, packed)))
        db.execute("update kept_versions set pack = null where pack is not null and fingerprint not in (select fingerprint from version_choice) and "
                   "fingerprint not in (select fingerprint from kept_versions where pack is not null order by made_at desc limit %s)", (KEPT,))
    db.execute("update kept_versions set good_at = coalesce(good_at, now()) where fingerprint = %s", (running,))


def _stay(service: str) -> None:
    began, kept = time.monotonic(), False
    while True:
        try:
            with _connect() as db:
                db.execute(f"listen {CHANNEL}")
                while True:
                    row = db.execute("select fingerprint, instead_of from version_choice").fetchone()
                    if (row[0] if row and row[1] == installed else installed) != running and (not row or row[0] != running):
                        return _start_anew()
                    if not kept and time.monotonic() - began >= STEADY:
                        keep(db, service)
                        kept = True
                    for _ in db.notifies(timeout=5 if not kept else 300, stop_after=1):
                        pass
        except Exception:  # noqa: BLE001 - the database restarts now and then
            time.sleep(5)


def _start_anew() -> None:
    """The service ends as when it is stopped, and Docker starts it again; then it loads the version that is wanted."""
    logger.warning("another version is wanted: starting anew")
    os.kill(os.getpid(), signal.SIGTERM)
    time.sleep(25)
    os._exit(0)


# ------------------------------------------------------------------------------------------------ for the page
def listed() -> dict[str, Any]:
    with _connect() as db:
        rows = db.execute("select fingerprint, made_at, label, points, good_at, coalesce(octet_length(pack), 0) from kept_versions order by made_at desc").fetchall()
        choice = db.execute("select why, by_itself, at from version_choice where instead_of = %s", (installed,)).fetchone()
    return {"running": running, "newest": installed, "went_back": {"why": choice[0], "by_itself": choice[1], "at": choice[2]} if choice else None,
            "versions": [{"can_run": bool(r[5]) and r[4] is not None, "id": r[0], "made_at": r[1], "label": r[2], "points": r[3], "works": r[4] is not None, "bytes": r[5], "running": r[0] == running, "newest": r[0] == installed} for r in rows]}


def use(wanted: str) -> None:
    """Go back to a kept version, or to the newest again. Every service starts anew with it."""
    with _connect() as db:
        if wanted == installed:
            db.execute("delete from version_choice")
            db.execute("update version_starts set starts = 0 where fingerprint = %s", (wanted,))
        elif db.execute("select 1 from kept_versions where fingerprint = %s and good_at is not null and pack is not null", (wanted,)).fetchone():
            db.execute("insert into version_choice (fingerprint, instead_of, why) values (%s, %s, 'You went back to it.') on conflict (one) do update set fingerprint = excluded.fingerprint, "
                       "instead_of = excluded.instead_of, why = excluded.why, by_itself = false, at = now()", (wanted, installed))
        else:
            raise KeyError(wanted)
        db.execute("select pg_notify(%s, '')", (CHANNEL,))


if __name__ == "__main__":                                 # when the page itself does not come up: docker exec agentoodle-api python -m agentoodle.versions [back|newest|<id>]
    installed = running = fingerprint()
    said = listed()
    what = sys.argv[1] if len(sys.argv) > 1 else ""
    if what:
        good = [v["id"] for v in said["versions"] if v["works"] and v["id"] != installed]
        use(installed if what == "newest" else (good or [""])[0] if what == "back" else what)
        print("Done. The services start anew.")
    for v in said["versions"]:
        print(v["id"], f"{v['made_at']:%Y-%m-%d %H:%M}", "works" if v["works"] else "new", "newest" if v["newest"] else "", v["label"])
