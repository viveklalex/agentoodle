from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Agentoodle"
    environment: str = "development"
    database_url: str = "postgresql+psycopg://agentoodle:agentoodle@localhost:5432/agentoodle"
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:3b"
    ollama_timeout_seconds: float = 180.0
    # Ollama defaults to a 2048-token window, which silently truncates the planner prompt and tool schemas.
    ollama_num_ctx: int = 8192
    # Hard cap on generated tokens per call: a small model that starts looping stops here instead of at the timeout.
    ollama_max_output_tokens: int = 2048
    # Small, fast model used only for routing decisions (intent / reason). Empty = OLLAMA_MODEL.
    decision_model: str = ""
    # Ollama discovery: OLLAMA_BASE_URL first, then these (default: host Ollama, the ollama container, localhost).
    # The first that already has the model is used; if none has it, the first reachable pulls it (OLLAMA_AUTO_PULL).
    ollama_fallback_urls: str = ""
    ollama_auto_pull: bool = True
    # Reads screenshots when the main model can't see images: OCR + a short description, given to the main model as text.
    # Empty = the first installed Ollama model that reports vision support. Small OCR-capable models work well.
    ollama_vision_model: str = ""
    # Text inference backend: "llamacpp" (default) or "ollama". With llamacpp, text calls go to the OpenAI-compatible
    # inference gateway (scheduler in front of llama-server: shared slots, priorities, backpressure); image calls and
    # embeddings stay on Ollama. If the gateway is unreachable, calls fall back to Ollama (LLAMACPP_FALLBACK_OLLAMA).
    llm_backend: str = "llamacpp"
    llamacpp_url: str = "http://localhost:18081"
    llamacpp_fallback_ollama: bool = True
    infer_api_key: str = ""
    llamacpp_ctx_tokens: int = 8192        # context one request may use (llm-server shares a 16K pool)
    telegram_api_base: str = "https://api.telegram.org"
    api_key: str | None = None
    workspace_dir: Path = Path("./workspace")
    # Desktop automation is done by the TryCua CUA Driver ("cua-driver mcp"). When the binary is installed it is registered
    # as MCP server "cua", switched OFF until a person switches it on in MCP & tools (or CUA_AUTO=true here).
    # Install it from MCP & tools → Built-in tools; CUA_DRIVER_PATH points at it when it is not on PATH.
    cua_auto: bool = False
    cua_driver_path: str = ""
    # Docker installs: the containers have no screen, so CUA runs on the host through the desktop host helper
    # (scripts/desktop-host.ps1). DESKTOP_HOST_URL is where the containers reach it, e.g. http://host.docker.internal:8765
    desktop_host_url: str = ""
    desktop_host_token: str = ""
    # With the desktop host helper, Terminal Execution runs on the computer too (false: inside the worker container).
    terminal_on_host: bool = True
    # With the desktop host helper, the web browser (Playwright) also runs on the computer, using its Chrome/Edge.
    browser_on_host: bool = True
    # Computer files (mcp__computer_files__*): read/write files on the computer. Scope (whole computer or chosen folders)
    # is set in MCP & tools; switch the server off there to remove file access entirely.
    computer_files: bool = True
    # Independent critic checks of every agent answer against its tool evidence (0 = off). Each round can send the
    # agent back to fix its work.
    critic_rounds: int = 2
    # Model for the critic (empty = the agent's own model). A different model gives a more independent check.
    critic_model: str = ""
    # Fallback only: Agentoodle's own minimal computer server (screenshots, apps, mouse, keyboard). Off by default.
    computer_use: bool = False
    # Built-in Terminal Execution MCP ("terminal"): run shell commands and background processes. Every command is a
    # high-risk action that waits for approval under the risk policy.
    terminal_exec: bool = True
    terminal_max_seconds: int = 600
    knowledge_dir: Path = Path("./data/knowledge")  # DuckDB store + caches of the query engine
    knowledge_max_file_mb: int = 200
    worker_poll_seconds: float = 2.0
    scheduler_poll_seconds: float = 5.0
    task_lock_timeout_seconds: int = 300  # 5 missed 60 s heartbeats = the worker is gone
    max_tool_rounds: int = 4                 # after so many steps the agent is asked whether it has enough
    max_tool_rounds_total: int = 20          # and it goes on by itself while it learns something new, up to this many
    max_parallel_agents: int = 0          # 0 = decided live from free memory, CPU and the model queue
    # Agent Execution Manager: per-agent retries, timeout and fallback model (a node may override each).
    agent_max_attempts: int = 2
    agent_retry_backoff_seconds: float = 3.0
    agent_timeout_seconds: int = 900
    fallback_model: str = ""
    max_planned_agents: int = 12
    # Imported workflow definitions (JSON, from the UI or CLI) skip the LLM planner and may be larger.
    max_imported_agents: int = 250
    max_agent_delegation_depth: int = 3
    default_timezone: str = ""      # empty: found out by itself (whereabouts.py)
    plan_model: str | None = None
    external_database_url: str | None = None
    mcp_servers_json: str = ""
    data_source_encryption_key: str = ""
    app_default_refresh_seconds: int = 15
    app_query_timeout_seconds: int = 8
    app_max_rows: int = 500
    # MySQL is an optional data plane for generated apps; PostgreSQL remains the platform database.
    app_mysql_host: str = "127.0.0.1"
    app_mysql_port: int = 3307
    app_mysql_admin_user: str = "root"
    app_mysql_admin_password: str = ""
    app_mysql_admin_url: str = ""

    @property
    def ollama_api_base(self) -> str:
        return self.ollama_base_url.rstrip("/") + "/api"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    settings = Settings()
    settings.workspace_dir.mkdir(parents=True, exist_ok=True)
    return settings
