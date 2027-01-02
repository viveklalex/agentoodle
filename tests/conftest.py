import os
import shutil
import tempfile
from pathlib import Path

# Never inherit DATABASE_URL: every test drops and recreates all tables, which would wipe a real database
# exported in the shell. Point TEST_DATABASE_URL at a throwaway database to test against PostgreSQL.
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "sqlite+pysqlite:///:memory:")
os.environ.setdefault("WORKSPACE_DIR", str(Path("/tmp/agentoodle-test-workspace")))
os.environ["KNOWLEDGE_DIR"] = str(Path("/tmp/agentoodle-test-knowledge"))  # never the running platform's own store
os.environ.setdefault("ENVIRONMENT", "test")
os.environ["AGENTOODLE_MEMORY_STRICT"] = "1"  # a question to the memory without a name behind it fails (door.py)
_VAULT = Path(tempfile.gettempdir(), f"agentoodle-test-vault-{os.getpid()}")
os.environ["OWNER_VAULT_URL"] = f"sqlite:///{(_VAULT / 'vault.db').as_posix()}"  # never the person's own vault
os.environ["OVERSEER_VAULT_KEK"] = "A" * 43
os.environ.setdefault("API_KEY", "")
# Tests must not depend on the developer's .env (e.g. launching real MCP servers).
os.environ.setdefault("MCP_SERVERS_JSON", "")
os.environ["DESKTOP_HOST_URL"] = ""  # tests never talk to a real desktop host helper
os.environ["CAPABILITIES_AUTO_BASE"] = "false"  # tests never install software
os.environ["CAPACITY_DISK_STOP_MB"] = "0"  # a full drive of the developer must not make a test wait for ever
os.environ["LLM_BACKEND"] = "ollama"  # tests mock the Ollama API; the llama.cpp path has its own tests
os.environ.setdefault("ETHICS_REVIEW", "off")  # tests never call the ethics model (tested on its own)
os.environ["EMBED_MODEL"] = "none"  # tests never call a real embedding model (skill choice falls back to trigger words)
# Tests never reach a real model server: an unmocked call fails at once instead of waiting behind live jobs.
os.environ["OLLAMA_BASE_URL"] = "http://127.0.0.1:9"
os.environ["LLAMACPP_URL"] = "http://127.0.0.1:9"
os.environ["OLLAMA_FALLBACK_URLS"] = "http://127.0.0.1:9"  # nor look for the developer's own Ollama ...
os.environ["OLLAMA_AUTO_PULL"] = "false"  # ... and download gigabytes into it, as happened on 2026-12-23

import sys

import pytest
from sqlalchemy.orm import Session

from agentoodle.db import Base, engine
from agentoodle import models  # noqa: F401
from agentoodle import fsguard as _fsguard  # noqa: F401
from agentoodle.overseer import models as _overseer_models  # noqa: F401
from agentoodle.jobs import service as _jobs  # noqa: F401
from agentoodle.overseer import rooms as _rooms  # noqa: F401
from agentoodle.cognition import models as _cog_models  # noqa: F401
from agentoodle.evomind import storage as _evomind  # noqa: F401


_made = Session.__init__


def _by_whom(self, *args, **kwargs):
    """A session that a test opens for itself looks at everything; one the program opens has to say who asks."""
    _made(self, *args, **kwargs)
    if f"{os.sep}tests{os.sep}" in sys._getframe(2 if sys._getframe(1).f_code.co_filename.startswith(os.path.dirname(sys.modules["sqlalchemy"].__file__)) else 1).f_code.co_filename:
        from agentoodle.door import PLATFORM

        self.info.setdefault("who", PLATFORM)


Session.__init__ = _by_whom


def pytest_sessionfinish():
    from agentoodle.overseer.vault import store

    if store._sessionmaker.cache_info().currsize:
        store._sessionmaker().kw["bind"].dispose()
    shutil.rmtree(_VAULT, ignore_errors=True)


@pytest.fixture(autouse=True)
def clean_database():
    _VAULT.mkdir(parents=True, exist_ok=True)               # Windows puts empty folders away when the drive is nearly full
    Base.metadata.drop_all(bind=engine)
    from agentoodle.core import structure as _structure  # noqa: F401
    from agentoodle.voice import models as _voice  # noqa: F401

    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)
    from agentoodle.overseer.vault import store

    if store._sessionmaker.cache_info().currsize:           # only what a test used is emptied
        with store.vault_session() as vault:
            for table in store.VaultBase.metadata.sorted_tables:
                vault.execute(table.delete())
            vault.commit()
