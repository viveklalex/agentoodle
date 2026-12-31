import os
from pathlib import Path

# Never inherit DATABASE_URL: every test drops and recreates all tables, which would wipe a real database
# exported in the shell. Point TEST_DATABASE_URL at a throwaway database to test against PostgreSQL.
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "sqlite+pysqlite:///:memory:")
os.environ.setdefault("WORKSPACE_DIR", str(Path("/tmp/agentoodle-test-workspace")))
os.environ["KNOWLEDGE_DIR"] = str(Path("/tmp/agentoodle-test-knowledge"))  # never the running platform's own store
os.environ.setdefault("ENVIRONMENT", "test")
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

import pytest

from agentoodle.db import Base, engine
from agentoodle import models  # noqa: F401
from agentoodle import fsguard as _fsguard  # noqa: F401
from agentoodle.overseer import models as _overseer_models  # noqa: F401
from agentoodle.jobs import service as _jobs  # noqa: F401
from agentoodle.cognition import models as _cog_models  # noqa: F401
from agentoodle.evomind import storage as _evomind  # noqa: F401


@pytest.fixture(autouse=True)
def clean_database():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)
