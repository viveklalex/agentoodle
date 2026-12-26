"""Every version that ran well is kept, and one click brings it back (versions.py). With a real database it is tried in the container."""
import pytest

from agentoodle import versions


def _program(tmp_path, name, text):
    home = tmp_path / name
    home.mkdir()
    (home / "a.py").write_text(text)
    return home


def test_a_program_has_one_name_as_long_as_it_is_the_same(tmp_path):
    one, same, other = (_program(tmp_path, n, t) for n, t in (("a", "1"), ("b", "1"), ("c", "2")))
    (one / "__pycache__").mkdir()
    (one / "__pycache__" / "a.pyc").write_bytes(b"x")
    assert versions.fingerprint(one) == versions.fingerprint(same) != versions.fingerprint(other)


class Db:
    def __init__(self, row):
        self.row = row

    def execute(self, *_a):
        return self

    def fetchone(self):
        return self.row


def test_only_a_program_with_the_right_seal_is_run_beside_the_secrets(tmp_path, monkeypatch):
    home, secrets = _program(tmp_path, "p", "1"), tmp_path / "secrets"
    secrets.mkdir()
    monkeypatch.setattr(versions, "SECRETS", secrets)
    assert versions._key(make=True) is None                # the empty folder of a service that must not see them
    name, packed = versions.fingerprint(home), versions.pack(home)
    (secrets / "vault").write_text("x")
    assert versions._key() == b"" and versions._unpacked(Db((packed, "")), name, tmp_path / "u0") is None
    key = versions._key(make=True)
    assert len(key) == 32 and versions._key(make=True) == key
    right = versions.seal(key, name, packed)
    assert versions._unpacked(Db((packed, "made up")), name, tmp_path / "u1") is None
    assert versions._unpacked(Db((packed, right)), "another", tmp_path / "u2") is None
    got = versions._unpacked(Db((packed, right)), name, tmp_path / "u3")
    assert got is not None and (got / "a.py").read_text() == "1"


def test_outside_of_the_services_the_installed_program_runs(monkeypatch):
    monkeypatch.delenv(versions.FROM, raising=False)
    assert versions.begin(["here"]) == ["here"]
    monkeypatch.setenv(versions.FROM, "/kept")
    assert versions.begin(["here"]) == ["/kept"]


def test_what_is_new_is_told_with_every_version():
    new = versions.news()
    assert new["title"] and all(isinstance(p, str) for p in new["points"])


def test_the_page_says_so_where_no_versions_are_kept(monkeypatch):
    from fastapi import HTTPException

    from agentoodle.api.routes import versions as page
    monkeypatch.setattr(versions, "installed", "")
    assert page.show()["versions"] == []
    with pytest.raises(HTTPException):
        page.use("x", None)
