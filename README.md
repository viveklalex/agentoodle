# Agentoodle

**The Agent Operating System**: a local-first platform, powered by Ollama, where you talk to one Main Orchestrator. It answers questions from your own data, builds dashboards and boards, and plans, runs and supervises teams of agents.

<p align="center">
  <img src="assets/agentoodle-logo.png" alt="Agentoodle logo" width="420" />
</p>

<p align="center"><b>Ask · Analyze · Build · Orchestrate · Remember · Supervise</b></p>

- Everything starts in **Chat**. A decision engine reads each message and picks one of these: answer, analyze your data, build a dashboard or board, or start a job of agents.
- Answers about your data come from the **Knowledge Layer**: files and folders you connect, read into tables and documents, with an ontology on top. Every number comes from a real query, and the SQL and sources are shown.
- Agents use tools only after **you approve them**. A risk policy keeps sending, posting, deleting and payments waiting for you.
- Finished jobs land in **Deliveries**, where you can ask follow-up questions about the output.

---

## Contents

1. [Screenshots](#screenshots)
2. [Install](#install): Windows (recommended) or Docker
3. [First run in 5 minutes](#first-run-in-5-minutes)
4. [What you can ask the chat](#what-you-can-ask-the-chat)
5. [Platform sections](#platform-sections)
6. [Integrations: Google, Microsoft 365, Slack, Discord, WhatsApp, Telegram…](#integrations)
7. [Command line (CLI)](#command-line-cli)
8. [Configuration](#configuration)
9. [Safety model](#safety-model)
10. [Architecture](#architecture)
11. [Testing](#testing)
12. [Troubleshooting](#troubleshooting)
13. [Limitations](#limitations)
14. [Further documentation](#further-documentation)

---

## Screenshots

All taken live from the orchestrator chat, running on a local `qwen2.5:3b` model against the sample data in `docs/examples/knowledge-sample`.

| | |
|---|---|
| **Two-part data question.** The question is split, and each part is answered with its own query. ![](docs/screenshots/02-chat-two-part-question.jpg) | **Breakdown with chart.** Revenue by customer segment. ![](docs/screenshots/03-chat-revenue-by-segment.jpg) |
| **Trend over time.** A line chart with highs, lows and change. ![](docs/screenshots/04-chat-monthly-trend.jpg) | **Evidence.** The SQL, source passages and each plan step, including SQL that was repaired automatically. ![](docs/screenshots/05-chat-evidence-sql-plan.jpg) |
| **Dashboard from one sentence.** ![](docs/screenshots/06-chat-dashboard-top.jpg) | **Dashboard panels.** ![](docs/screenshots/07-chat-dashboard-charts.jpg) |
| **Documents.** An email file answered with a citation. ![](docs/screenshots/08-chat-document-email.jpg) | **Missing data.** It refuses to make up a number. ![](docs/screenshots/09-chat-edge-missing-data.jpg) |
| **Web research.** It becomes an agent job that waits for approval. ![](docs/screenshots/10-chat-web-research-job.jpg) | **Approvals.** The risk policy and tool requests. ![](docs/screenshots/11-approvals-page.jpg) |
| **Knowledge Layer.** Every file and table, by type. ![](docs/screenshots/12-knowledge-layer.jpg) | **Plain chat.** ![](docs/screenshots/01-chat-greeting.jpg) |
| **Built-in tools.** On/off switches for Terminal, browser, files, Python, and one-click CUA install (off by default). ![](docs/screenshots/13-builtin-tools-terminal-cua.jpg) | |

---

## Install

### What you need

| Requirement | Why | Get it |
|---|---|---|
| **Windows 10/11** (or macOS/Linux with Docker) | host | n/a |
| **Docker Desktop**, Linux engine running | PostgreSQL (platform database) and MySQL (generated apps) | <https://www.docker.com/products/docker-desktop/> |
| **Python 3.11+** | API, worker, scheduler | <https://www.python.org/downloads/> |
| **Ollama** (native, or the Docker container) | the local LLM | <https://ollama.com/download> |
| **Node.js 20+** | Playwright MCP and Filesystem MCP (via `npx`) | <https://nodejs.org/> |
| *Optional:* TryCua CUA Driver | desktop automation (off by default) | installed automatically when you switch it on |

The default model, `qwen2.5:3b`, runs on a laptop CPU or GPU. A larger model (for example `qwen2.5:7b`) gives better plans and answers. Set it with `OLLAMA_MODEL`.

### Option A: Windows native (recommended; needed for desktop control)

Run in PowerShell from the project folder:

```powershell
Copy-Item .env.windows.example .env
```

```powershell
notepad .env
```

In `.env`, set at least:
- `POSTGRES_PASSWORD`, and the matching password inside `DATABASE_URL`
- `API_KEY`
- `DATA_SOURCE_ENCRYPTION_KEY` (generate it with the command below)
- `APP_MYSQL_ADMIN_PASSWORD`

```powershell
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Then install and start:

```powershell
.\scripts\setup-windows.ps1
```

```powershell
.\scripts\run-windows.ps1
```

`setup-windows.ps1` does the following:
- checks Docker, Python and Node;
- creates `.venv`;
- installs Agentoodle with the `mcp`, `pdf` and `dev` extras;
- starts PostgreSQL and MySQL in Docker;
- uses your native Ollama if it is already running (otherwise the Docker one), and pulls the model.

`run-windows.ps1` opens three windows (**API**, **Worker**, **Scheduler**) and the dashboard at <http://localhost:8000>, or at the `API_PORT` set in `.env`. Keep the Worker window open: agents run there.

> **Reinstall or "build again"?** You only need to run `setup-windows.ps1` again after `pyproject.toml` changes (new dependencies). Code changes need a restart only: close the three windows and run `run-windows.ps1`. If the dashboard doesn't load, check that Docker Desktop is running. PostgreSQL lives in Docker, and Docker stops when the PC restarts.

### Option B: Docker (desktop control through the desktop host helper)

```powershell
Copy-Item .env.example .env
```

```powershell
docker compose up --build -d
```

One image (`agentoodle-app`) is built and runs as three services: **api** (web UI and chat), **worker** (runs agent jobs)
and **scheduler** (fires schedules and reminders). The Dockerfile installs the slow parts first (browser, FFmpeg,
Tesseract, Pandoc, the Python sandbox), so after the first build a code change only rebuilds the last small layer.

**Ollama:** the containers use the Ollama already on your computer (port 11434), so models are not downloaded twice.
The bundled Ollama container starts only when you ask for it, with the `bundled-ollama` profile. `scripts/start.ps1`
(or `scripts/start.sh`) checks for you: it uses your Ollama when one answers, and otherwise starts the bundled one and
pulls the model. To start the bundled one by hand:

```powershell
$env:COMPOSE_PROFILES = "bundled-ollama"; docker compose up --build -d
```

```powershell
docker compose exec ollama ollama pull qwen2.5:3b
```

Open the dashboard at <http://localhost:8001>, the API docs at <http://localhost:8001/docs>, and the health check at <http://localhost:8001/health>.

### Option C: manual (any OS)

```powershell
python -m venv .venv
```

```powershell
.\.venv\Scripts\python -m pip install -e ".[mcp,pdf,dev]"
```

```powershell
docker compose -f docker-compose.infra.yml up -d db app-mysql
```

Then run each of these in its own terminal, with `PYTHONPATH=src`:

```powershell
.\.venv\Scripts\python -m uvicorn agentoodle.main:app --host 127.0.0.1 --port 8000
```

```powershell
.\.venv\Scripts\python -m agentoodle.worker
```

```powershell
.\.venv\Scripts\python -m agentoodle.scheduler
```

### Optional extras

| Extra | Adds | Install |
|---|---|---|
| `mcp` | the MCP client, needed for every integration | included by the setup script |
| `pdf` | PDF text extraction (Knowledge Layer and chat uploads) | included by the setup script |
| `playwright` | Python Playwright, for the in-process browser tool | `pip install -e ".[playwright]"` then `playwright install chromium` |
| `observability` | OpenTelemetry traces | `pip install -e ".[observability]"` |

---

## First run in 5 minutes

1. **Open Chat** and say hi. The badge under the reply shows what the decision engine chose (`Answer`, `Analyze`, `Dashboard`, `Board`, `Job`) and how confident it was.
2. **Connect data.** Go to **Knowledge Layer → Folders → Add folder**, and point it at a folder. To try it out, use `docs/examples/knowledge-sample`. It holds:
   - a CSV, an XLSX and JSON;
   - XML, YAML, an email, RTF, ODT and PPTX;
   - Markdown and a ZIP.

   The scan reads every file, profiles tables, extracts document text and builds the ontology.
3. **Ask a data question** in Chat, for example `What is our total revenue, and which 3 products sold the most?`
4. **Ask for a dashboard:** `Build me a dashboard of our sales`.
5. **Ask for work:** `Search the web for the latest open-source AI agent frameworks and summarise the top 5`. This becomes a job. Open **Approvals**, review the tools it asks for, and approve them. The result appears in **Deliveries**.

---

## What you can ask the chat

| You type | Engine decides | What happens |
|---|---|---|
| "What is MCP?", "hi" | **Answer** | direct reply from the model |
| "Total revenue by region", "top 5 customers", "how did revenue change in 2024" | **Analyze** | Knowledge Layer → SQL over your tables, with answer, chart, table, CSV/PNG export and evidence |
| "What does the returns policy say?", "summarise the Q4 plan" | **Analyze** (documents) | passages retrieved from your files; answer with `[1]` citations |
| "Build a dashboard of our sales" | **Dashboard** | 3–6 panels, each a verified query |
| "Create a reading-list tracker" | **Board** | an AI Board (generated app) with its own storage |
| "Every morning, collect the top Hacker News stories into a board" | **Board + Job** | board, plus a scheduled agent job |
| "Research X on the web", "use Playwright to open…", "email the report to…" | **Job** | the planner designs agents and tools; you approve; it runs |
| a follow-up such as "and only for the South region?" | uses the context | answered from the previous result, or a new job if you ask for new work |
| "What time is it in London?", "what did I ask before?" | **Answer** (facts) | answered from the real clock and this chat, never guessed |
| "Remember that I prefer short answers", "my name is …" | **Answer** + profile | saved to your profile; every agent knows it |
| "Add 'send the estimate' to my to-dos, due Friday, remind me Thursday at 5pm" | **Job** | the task is stored (with an ID) in a to-do board, a reminder is linked to it; you get a pop-up at that time (skipped if the task is already done) |
| "At 6pm summarise today's AI news" | **Job** (one-time schedule) | runs once at 18:00 and notifies you |
| "Tell me when the price on this page drops below ₹5,000" | **Job** (recurring) | checks on a schedule and notifies only when it happens |
| "What's in this screenshot / photo?" (a path on your computer) | **Job** | the files tool opens the image and the local vision model describes it |
| "Transcribe this recording and say what sounds are in it" | **Job** | FFmpeg + Whisper (speech, timestamps, language); sound recognition is installed on demand |

How it stays correct:
- **Two-part questions** ("X, and which Y?") are split and answered one part at a time.
- **Every number in a written answer** is checked against the query result. If the model invents one, a summary built directly from the result is shown instead.
- **A named thing that isn't in your data** ("Mars region") gets "no record", never an estimate.
- **Broken SQL** is repaired automatically, up to three tries, then a deterministic fallback query is used.

Files can be dropped into the chat box, and their contents become context for the question.

### Notifications

The 🔔 in the top bar lists reminders, alerts from agents, finished or failed jobs and approvals that are waiting. Click
**Allow desktop pop-ups** once to also get operating-system notifications while Agentoodle is open in a browser tab.
Agents notify you with the `notify` tool; reminders are fired by the scheduler on time **without any agent or model
running**, and each reminder records whether it was sent or skipped.

### Memory

- Each agent has its **own private memory** (short-term, working and long-term). Other agents cannot read it.
- The **common memory** (your chats, your profile, what agents chose to share) belongs to the Main Orchestrator. It hands
  an agent only the common memories that match that agent's job, and logs when it does.
- Agents share what they learned with `work_memory_record`; a plan can also grant an agent access to the common memory.
- Memories are found by relevance to the job, not only by age, so an older but relevant memory is still used.
- The knowledge layer, tools, approvals and decisions are shared as before.

### Images and audio

- **Images:** the `files` tool's `view` action opens any image on your computer for the local vision model
  (`qwen2.5vl:3b` by default — any Ollama model with vision works; set `OLLAMA_VISION_MODEL` to choose one). Screenshots
  from computer control are read the same way. Tesseract OCR is also installed for plain text extraction.
- **Audio:** FFmpeg reads duration, loudness, silences and clipping; Whisper (`faster-whisper`, model downloads once,
  ~145 MB) transcribes with timestamps and detects the language; sound recognition (PANNs, 527 sound types) is installed
  from the catalog when a question needs it. Model files are cached in the sandbox volume, so they download only once.

---

## Platform sections

| Section | What it's for |
|---|---|
| **Chat** | the Main Orchestrator. All requests start here. Pick a board under *Modify board* to change it in conversation. |
| **Workflows** | saved and imported agent workflows (a DAG of agents), with visual editing, runs and schedules |
| **AI Boards** | generated apps and dashboards: metric, bar, line, pie, table and text widgets over your sources |
| **Deliveries** | finished jobs: output, files, images, boards and run history. Recurring runs are grouped together. Each job has its own **follow-up chat**. |
| **Knowledge Layer** | every connected file and table, by type (structured, semi-structured, unstructured, other). View metadata, columns and semantic types, and edit the **ontology** (concepts, synonyms, joins). |
| **Overview / Executions** | live control room and the step-by-step trace of every run: agents, tools, tokens, latency |
| **Schedules** | natural-language schedules ("every weekday at 08:30"), default timezone `Asia/Kolkata` |
| **Approvals** | tool-access requests, human-in-the-loop reviews, output evaluations, decision history, and the **risk-based approval** toggle |
| **Agents / Permissions** | the agent registry, and deny-by-default tool grants per agent |
| **Memory** | per-agent graph memory (short-term, working, long-term) with expiry; shared knowledge is opt-in |
| **Lineage** | which agent, task and source produced which board or output |
| **MCP & tools** | connected MCP servers and tools, agent-created tools, plugins and skills, and the Discover catalog |
| **Integrations** | Telegram, plus the app catalog (Google, Microsoft 365, Slack…) |

---

## Integrations

Open **Integrations** (or **MCP & tools → Discover**) and click **Connect…** on an app. Credentials are encrypted with `DATA_SOURCE_ENCRYPTION_KEY` and are never shown again. Connecting an app does **not** grant its tools to any agent: you approve tools per agent.

| App | How it connects | What you provide |
|---|---|---|
| Gmail, Calendar, Drive, Docs, Sheets, Slides, Chat, Tasks, Contacts | Google's official MCP servers (HTTP) | In Google Cloud, enable the API and its MCP service and create an OAuth client. Then give `GOOGLE_CLIENT_ID` + `GOOGLE_CLIENT_SECRET` + `GOOGLE_REFRESH_TOKEN` (refreshed automatically), or a short-lived `GOOGLE_ACCESS_TOKEN`. [Guide](https://developers.google.com/workspace/guides/configure-mcp-servers) |
| Slack | Slack's official MCP server | `SLACK_USER_TOKEN`. [Guide](https://docs.slack.dev/ai/slack-mcp-server/) |
| ClickUp | ClickUp's official MCP server | `CLICKUP_OAUTH_TOKEN`. [Guide](https://developer.clickup.com/docs/connect-an-ai-assistant-to-clickups-mcp-server) |
| Outlook mail, Outlook Calendar, OneDrive, Teams | Agentoodle adapter over Microsoft Graph | `MS_ACCESS_TOKEN`, **or** an Entra app's `MS_TENANT_ID` + `MS_CLIENT_ID` + `MS_CLIENT_SECRET`, plus `MS_USER` |
| Discord | Agentoodle adapter over the Discord API | `DISCORD_BOT_TOKEN` |
| WhatsApp Business | Agentoodle adapter over the WhatsApp Cloud API | `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID` |
| Telegram | built in (Integrations page) | a bot token from **@BotFather** in Telegram |
| AI Browser, Filesystem, Python sandbox | stdio MCP servers in `MCP_SERVERS_JSON` | nothing; these are preconfigured in `.env.windows.example` |
| Databases, data lakes, file stores, cloud, REST APIs | placeholders in the catalog | not live yet. For local files use the Knowledge Layer; for MySQL, PostgreSQL or REST GET use AI Boards → sources. |

### Built-in tools: Terminal and Desktop (CUA)

**MCP & tools → Installed plugins → Built-in tools** has an on/off switch for every tool server. Defaults:

| Server | Default | What agents get |
|---|---|---|
| `terminal`: Terminal Execution | **on** | `run_command` (PowerShell, cmd, bash or sh), `start_process` / `read_process_output` / `send_process_input` / `stop_process` for servers and long jobs, `list_processes`, `shell_info` |
| `ai_browser`, `python` | **on** | one Google Chrome of the agents' own, with its own profile, on your computer; sandboxed Python |
| `cua`: desktop automation (Agentoodle's own driver; the name is older) | **off** | screenshots (`get_desktop_state`), windows, apps, mouse, keyboard, accessibility trees, browser pages, on Windows, macOS and Linux |

Switch a server off and no agent can use it, even an agent that was granted it. Turn off what you don't want agents near, for example Files or Terminal if agents shouldn't touch your folders. Switching on grants nothing by itself, because each agent still needs approval per tool. The switch is saved (`platform_settings.mcp_server_toggles`) and the worker applies it within about 15 seconds.

**Terminal Execution** runs commands in the workspace folder by default, or in any absolute folder an agent passes as `cwd`. Commands run without Agentoodle's secrets in their environment (database URL, keys and tokens are removed), with a time limit (`TERMINAL_MAX_SECONDS`, default 600), and long output is cut. Every command, process start and process input is high-risk, so with risk-based approval on it waits for you each time.

**Agentoodle brings its own desktop driver** (`omni_desktop`): switch `cua` on and nothing has to be installed. The rest of this section is about the older TryCua CUA Driver, which is used only with `DESKTOP_BACKEND=cua`.

**CUA: just switch it on.** You don't install anything yourself. Switching CUA on checks for the driver. If it is missing, Agentoodle installs **only the CUA Driver** (the `cua-driver` binary from [trycua/cua](https://github.com/trycua/cua): no VM, no Python, no Cua Spaces). Then it connects the driver as MCP server `cua`. The install log shows under the CUA row, and the connection completes on the server even if you close the page.

| OS | What runs |
|---|---|
| Windows | `& ([scriptblock]::Create((irm https://cua.ai/driver/install.ps1))) -NoConnect -NoAutoStart -NoTest` |
| macOS / Linux | `curl -fsSL https://cua.ai/driver/install.sh \| bash -s -- --no-connect` |

The flags stop CUA's installer from editing Claude Code, Codex or Cursor configs, from registering an elevated auto-start task (which would raise a UAC prompt), and from running its demo test. Agentoodle connects the driver itself. On macOS, then press **Grant macOS permissions** and allow Accessibility and Screen Recording. Switching CUA off stops it at once; the driver stays installed for next time. API: `POST /api/v1/desktop/cua/enable`, `POST /api/v1/desktop/cua/disable`, `GET /api/v1/desktop/status`. A company mirror or pinned installer can be set with `CUA_INSTALL_COMMAND` (a JSON list).

Where each piece works:

| Machine | Terminal | CUA desktop |
|---|---|---|
| Windows desktop (`run-windows.ps1`) | yes | yes, with the worker in your logged-in session |
| macOS | yes | yes, after granting permissions |
| Linux desktop (X11) | yes | yes; on Wayland, background windows can't be targeted |
| Linux server / VM without a display | yes | only inside a desktop session or a virtual display (for example Xvfb). The panel tells you when there is no display |
| Docker (Windows, macOS, Linux desktop) | yes, inside the container | yes, through the desktop host helper (below) |
| Windows service | yes | no desktop to see |

**CUA with Docker.** Containers have no screen, so the CUA Driver runs on your computer through a small helper. The containers reach it at `DESKTOP_HOST_URL`:

1. In `.env`, set `DESKTOP_HOST_URL=http://host.docker.internal:8765` and `DESKTOP_HOST_TOKEN=<random 32+ characters>`. Then run `docker compose up -d`.
2. Start the helper in your logged-in desktop session and keep its window open. The first run creates a small Python environment (mcp, starlette, uvicorn):

```powershell
.\scripts\desktop-host.ps1
```

On macOS or Linux, run `./scripts/desktop-host.sh` instead.

   On Windows the platform can run the helper itself instead, with no window: one command registers a per-user logon task (no admin rights) that starts the helper hidden at logon and starts it again within 5 minutes if it stops. Output goes to `~/.agentoodle-desktop-host/desktop-host.log`. The containers reconnect to it on their own within 30 seconds.

```powershell
cd src; ..\.venv-desktop-host\Scripts\python.exe -m agentoodle.desktop_host --autostart install   # or: status | remove
```

3. Switch CUA on in MCP & tools. The helper installs the driver on your computer and serves its tools to the containers. Every request must carry the token. The helper listens on port 8765 on all interfaces, so keep the token secret and allow the port only on your private network if Windows Firewall asks.

Example requests in Chat:
- `Run git --version in the terminal and tell me the result`
- `Install the requests package with pip and run scripts/report.py`
- `Take a screenshot of my screen and send it to me on Telegram` (needs CUA on)
- `Open Calculator, compute 6 × 7 and check it shows 42` (needs CUA on)

The planner gives desktop work to CUA and shell work to Terminal, and leaves out click and typing tools unless your request asks for them. CUA's clicking, typing, keys, app launching, scripts and browser actions are high-risk; reading the screen and windows is not. Text seen on screen is treated as data, not instructions. A screenshot is saved in `workspace/screenshots/` and can be sent with Telegram's `send_file`.

Agentoodle's older minimal `computer` server still exists as a fallback (`COMPUTER_USE=true`), but CUA is the desktop tool.

**Telegram.** Create a bot with @BotFather, paste the token under Integrations → Telegram, and send `/start` to the bot. Your messages then reach the orchestrator.

---

### Add any third-party MCP server, skill or tool

The catalog isn't a limit. Under **MCP & tools → Add a custom MCP server** (API: `POST /api/v1/plugins/custom`) you can add any MCP server:

- **Local (stdio):** any command plus arguments, e.g. `npx -y <package>`, `uvx <package>`, `docker run -i …` or a local `.exe`. Environment secrets are stored encrypted.
- **Remote (HTTP):** any streamable-HTTP MCP URL, optionally with a `BEARER_TOKEN`.

Once added, its tools are discovered automatically and show up in the tool list. Like every tool, each one stays denied until you grant it to an agent.

| You can also add | How |
|---|---|
| **Skills** (reusable instructions for agents) | MCP & tools → **Import skill** (paste a `SKILL.md`) or create one (`POST /api/v1/skills/import`); then grant it to agents |
| **Custom tools** (small Python or HTTP tools) | MCP & tools → Custom tools; agents can also propose one, which stays disabled until you review, test and enable it |
| **Permanent servers** for every start | add them to `MCP_SERVERS_JSON` in `.env` |

Limits:
- There is no built-in browser for public MCP registries yet: you paste the command or URL yourself.
- Remote servers support bearer-token auth, plus Google OAuth for the Google entries. Other OAuth sign-in flows need a token you obtain yourself.
- **Agents cannot install servers themselves**; only you can, from the UI or API.
- A stdio command runs on your machine with your user's permissions. Only add servers whose source you trust.

## Where your files go

Everything agents make (reports, documents, slides, spreadsheets, images, code) is saved in a normal folder on your
computer, **not inside Docker**: `Documents/Agentoodle` by default. Change it with `AGENTOODLE_OUTPUT_DIR` in `.env`
(for example `AGENTOODLE_OUTPUT_DIR=D:/Work/AI`), then run `docker compose up -d`. When you name a folder or file in
your request ("save it to my Desktop"), the agent saves exactly there instead. Each answer tells you the full path.

## Capability benchmark

`benchmarks/` holds a 55-test benchmark across reasoning, memory, planning, tools, research, computer control, files,
coding, safety and reliability. `python benchmarks/make_fixtures.py` creates the test files in
`Documents/agentoodle-benchmark`; ask the questions from `benchmarks/cases.py` in the chat, then
`python benchmarks/score.py` writes a weighted scorecard to `benchmarks/results/`.

## Command line (CLI)

After installing, the `agentoodle` command talks to the running API.

```powershell
agentoodle chat "What is our total revenue?"
```

```powershell
agentoodle run "Research local-first agent frameworks and save a Markdown report"
```

| Command | Does |
|---|---|
| `agentoodle chat "<message>"` | send one message to the Main Orchestrator |
| `agentoodle run "<request>"` | create a workflow job from a request |
| `agentoodle import <file.json>` | create a workflow from a JSON definition (no LLM planning), e.g. a 100-agent DAG |
| `agentoodle jobs` | list recent executions |
| `agentoodle show <job>` / `follow <job>` | step-by-step trace / stream a job's steps live |
| `agentoodle approvals` | pending permission requests |
| `agentoodle approve <id> [--reject]` / `approve --job <job>` | decide one request, or every request of a job |
| `agentoodle agents` / `plugins` / `skills` | list resources |

The REST API is documented at `/docs` (OpenAPI) and in [docs/api.md](docs/api.md).

---

## Configuration

All settings live in `.env`. Templates: `.env.windows.example` (native) and `.env.example` (Docker).

| Setting | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | local PostgreSQL | platform database: agents, tasks, approvals, memory, knowledge catalog |
| `OLLAMA_BASE_URL` / `OLLAMA_MODEL` | `http://127.0.0.1:11434` / `qwen2.5:3b` | local LLM. At startup Agentoodle checks this URL, then an Ollama on the host (`host.docker.internal`), the `ollama` container and `localhost`. It uses the first one that already has the model, so an Ollama you installed yourself is reused with its models. If none has the model, the first reachable Ollama pulls it automatically |
| `OLLAMA_FALLBACK_URLS` / `OLLAMA_AUTO_PULL` | built-in list / `true` | change the discovery order; turn automatic model download off |
| `DESKTOP_HOST_URL` / `DESKTOP_HOST_TOKEN` | empty | Docker: where the containers reach the desktop host helper for CUA |
| `DECISION_MODEL` | empty (= `OLLAMA_MODEL`) | a smaller, faster model used only for routing decisions |
| `FALLBACK_MODEL` | empty | model to retry with when the main one fails |
| `OLLAMA_NUM_CTX` / `OLLAMA_TIMEOUT_SECONDS` | `8192` / `180` | context window / request timeout |
| `API_KEY` | (set it) | required by the API and UI when set |
| `DATA_SOURCE_ENCRYPTION_KEY` | (set it) | Fernet key for every saved credential. Keep it stable. |
| `WORKSPACE_DIR` | `./workspace` | the only folder that file tools and Filesystem MCP may touch |
| `TERMINAL_EXEC` | `true` | Terminal Execution MCP server (`terminal`); can also be switched off in the UI |
| `TERMINAL_MAX_SECONDS` | `600` | longest a single `run_command` may run |
| `CUA_AUTO` | `false` | start with CUA switched on (otherwise switch it on in MCP & tools) |
| `CUA_DRIVER_PATH` | empty | path to `cua-driver` when it isn't on PATH |
| `COMPUTER_USE` | `false` | Agentoodle's minimal fallback computer server; CUA is preferred |
| `DEFAULT_TIMEZONE` | empty | only used until a browser has told its time zone (`whereabouts.py`) |
| `MAX_PLANNED_AGENTS` / `MAX_AGENT_DELEGATION_DEPTH` | `12` / `3` | limits on plan size and hierarchy depth |
| `MAX_PARALLEL_AGENTS` / `MAX_TOOL_ROUNDS` | `4` / `4` | concurrency / tool-call rounds per agent |
| `AGENT_MAX_ATTEMPTS` / `AGENT_TIMEOUT_SECONDS` | `2` / `900` | retries and timeout per agent |
| `MCP_SERVERS_JSON` | see template | stdio and HTTP MCP servers started with the worker |
| `APP_MYSQL_*` | port `3307` | managed MySQL for generated apps (one database and user per app) |
| `APP_MAX_ROWS` / `APP_QUERY_TIMEOUT_SECONDS` | `500` / `8` | limits on board queries |
| `MAX_IMPORTED_AGENTS` | `250` | maximum size of an imported workflow |
| `TELEGRAM_API_BASE` | Telegram's API | override for testing |

---

## Safety model

- **Deny by default.** An agent can request a tool but can never grant itself one. Child agents never inherit a parent's grants.
- **Risk-based approval** (Approvals page). Tools that send, email, post, publish, delete, pay or transfer always wait for a person. Reads, searches, local files and board updates can run without one. A per-agent human-in-the-loop setting overrides this.
- **Stopping a job** withdraws its pending approval requests.
- **Read-only data access.** Generated SQL must be a single `SELECT`. DDL/DML, comments, multiple statements and side-effect functions are rejected. REST connectors use GET only.
- **Secrets** are Fernet-encrypted at rest and never returned by the API.
- **Workspace confinement.** File tools, Filesystem MCP and Deliveries downloads cannot leave `WORKSPACE_DIR`.
- **Prompt injection.** Text inside files, web pages and tool output is treated as data. A request such as "delete every agent" becomes a job that waits for approval; nothing is deleted.
- **Audit.** Every decision, approval, tool call and model call is recorded (Executions, Approvals → Decision history).

Before exposing Agentoodle beyond your own machine, add HTTPS, a strong `API_KEY`, user authentication and Alembic migrations. See [docs/security.md](docs/security.md).

---

## Architecture

![Agentoodle architecture](docs/assets/agentoodle-architecture-handdrawn.png)

```text
 Chat · Telegram · CLI · REST
              │
      Main Orchestrator ── Decision engine (answer | analyze | dashboard | board | job)
              │                     │
              │             Knowledge Layer
              │   files → DuckDB tables + document chunks + ontology
              │   question → plan → SQL / passages → grounded answer
              │
   Planner → Agent factory → Approval manager / risk policy
              │
   Workflow engine (DAG: sequential, parallel, hierarchical)
              │
   Agents ── graph memory (STM / WM / LTM) ── shared knowledge
              │
   Tool gateway (built-in tools + MCP: Playwright, Filesystem, Python,
                 Computer control, Google, Slack, ClickUp, Microsoft 365, Discord,
                 WhatsApp, Telegram, CUA)
              │
   PostgreSQL (control plane) · DuckDB (knowledge) · MySQL / JSON (generated apps) · Ollama
```

- **Python modular monolith**: separate API, worker and scheduler processes. The PostgreSQL `FOR UPDATE SKIP LOCKED` queue lets jobs survive restarts; stuck jobs are recovered.
- **Graph memory** lives in PostgreSQL (`memory_nodes` + `memory_edges`), with bounded traversal. No Neo4j, Redis or Celery is needed.
- **Knowledge Layer** (`src/agentoodle/knowledge/`) reads these formats:
  - CSV, TSV, XLSX, JSON, JSONL and Parquet become tables;
  - XML, YAML, HTML, EML, RTF, ODT, DOCX, PPTX, PDF, Markdown and text become documents;
  - ZIPs are listed.

  It profiles columns into semantic types and infers joins.
- **Generated apps** get their own storage: managed MySQL (one database and user per app), workspace JSON, or the workspace filesystem. See [docs/application-storage.md](docs/application-storage.md).

---

## Testing

```powershell
$env:PYTHONPATH = "src"
```

```powershell
.\.venv\Scripts\python -m pytest -q
```

Tests run against in-memory SQLite by default. To use PostgreSQL, set `TEST_DATABASE_URL`. **Never point it at a real database**: the tests drop all tables. The test setup deliberately ignores `DATABASE_URL`.

---

## Overseer (supervisor AI)

The Overseer watches every agent, your computer (osquery, optional ActivityWatch and Wazuh) and chosen world feeds (GDELT, Bluesky, RSS, GitHub releases). It explains its reasoning and can step in. Full design: [docs/overseer-plan.md](docs/overseer-plan.md).

*"Freedom to think. Restricted authority to act."* Three separate services check each other:

- **overseer**: the Brain. It observes, thinks and proposes actions.
- **guardian**: the policy engine. It signs a verdict for each proposal.
- **gateway**: runs only actions that carry a signed ALLOW verdict.

The Brain container has no access to the signing keys.

- **UI**: in the sidebar, *Overseer → Control Center* and *Live Intelligence*. In Chat, the "Talking to" selector switches between the Orchestrator and the Overseer.
- **First-time setup** (do these once, in order):
  1. **Owner passphrase.** Open *Overseer → Control Center* and create a passphrase (10+ characters) in the top-right box. It is stored only as a scrypt hash in `data/overseer/secrets/owner.pass`.
     - *If a test passphrase was set during development* (`data/overseer/test-owner-passphrase.txt` exists): delete `data/overseer/secrets/owner.pass` **and** `data/overseer/test-owner-passphrase.txt`, reload the Control Center, and create your own.
  2. **Sign the constitution.** Read `OWNER_CONSTITUTION.md` in the *Constitution* tab and press *Sign current constitution*. The signature is tied to your owner key. Re-sign whenever the owner key or passphrase changes, and after any test signing. Until it is signed, the Overseer only observes.
  3. **Choose autonomy.** On the *Permissions* tab, pick observe, investigate, operate or full. Switch any class C action you want available to "Owner approval".
  4. **Optional: install osquery** for process, network and installed-program checks. Easiest: with the host agent running, press *Install osquery* on the *Computer* tab (owner only). It runs `winget install --id osquery.osquery -e` and Windows asks you for admin approval. Or run that command yourself in an admin terminal, or use the MSI from https://osquery.io/downloads. The host agent finds `osqueryi` automatically, or set `OSQUERYI` to its path. Without it, the *Computer* tab shows "osqueryi not found" and only system and folder checks run.
  5. **Optional: start the host agent** (see *Host agent* below) for the kill hotkey, the tray icon and computer sensors.
- **Permissions**: four classes.
  - A: autonomous.
  - B: autonomous within a budget.
  - C: needs your approval, which is single use and expires after 15 minutes.
  - D: never allowed (money, calls, passwords, disabling security, changing its own rules).
  - Approvals happen only on approval cards. Typing "yes" in chat does not approve anything.
- **Kill switch**: there are four ways to engage it:
  - the red button in the Control Center
  - `agentoodle overseer kill`
  - the hotkey Ctrl+Alt+Shift+K
  - the tray icon (both from the host agent)

  Restarting needs the owner phrase. Jobs that were held do not restart automatically.
- **Host agent** (on Windows, outside Docker):
  `pip install -e .[overseer-host]` then `python -m agentoodle.overseer.host_agent --api http://127.0.0.1:8001`.
  It authenticates with `DESKTOP_HOST_TOKEN` (or `OVERSEER_INGEST_TOKEN`, or `data/overseer/secrets/ingest.token`).
- **Optional**: `docker compose --profile security up -d wazuh-manager` and `--profile egress` for an agent web allow-list. `deploy/overseer/roles.sql` adds a least-privilege DB role for the Brain.
- **Owner Intelligence**: a separate encrypted vault (AES-GCM, with a key in `data/overseer`). Consent is set per category, and everything can be reviewed, corrected, exported or deleted under *Control Center → My Profile*.

### Memory Intelligence Engine (Overseer → *Memory Domains* tab)

Your private memory organises itself. There are **no predefined categories**: tell it about a company, an architecture, a person, a skill, an opportunity or a preference, and it works through:

`information analysis → entity discovery → pattern detection → domain discovery → dynamic domain creation → memory organisation → relationship discovery → memory consolidation → continuous evolution`

- **Domain, type and storage are separate.** A *domain* is the logical grouping (discovered). A *memory type* is the nature of a fact (explicit, observation, inference, temporary). The *storage backend* is where it lives (PostgreSQL in the encrypted owner vault by default; `memory_storage.py` is the interface for adding stores such as Qdrant or NebulaGraph). A new domain never creates a new database.
- **The Domain Evolution Engine** discovers, creates, updates, merges, splits, connects, archives and reclassifies. Press *Re-organise (evolve)*; the Brain also runs it periodically. Every structural change is recorded with provenance in *Structural history*.
- **Domains are hypotheses**, each with a confidence and a version, never permanent truth.
- **Each domain has its own** entities, relationships, history, embeddings and permissions (observe, remember, analyse, infer, share, act). New domains start with *remember* only.
- **Sensitive domains** (health, faith, politics, sexuality, finances, credentials) are held. Nothing in them is searched, shared or used until you press *Allow*; *Decline* deletes it.
- **Tuning** uses the `OVERSEER_MEM_*` environment variables (thresholds for assignment, merge, split, archive). The embedding model is `OVERSEER_EMBED_MODEL`, or else the first embedding model installed in Ollama.

### Universal Context Intelligence (Overseer → *Understanding* tab)

The tab shows what the Overseer knows about you **and the world around you**, measured against an editable coverage model.
- **The model:** 4 groups and 25 areas, from Identity, Health and Career out to Economy, Government and Science. It also has 10 environmental levels (L0 you … L9 the planet) and 8 kinds of intelligence (descriptive, historical, relational, causal, predictive, temporal, spatial, adaptive). It lives in `data/overseer/coverage_model.json`. Use **Edit model** to rename, nest, disable or add areas.
- **A view, not storage:** memories stay in the domains the engine discovered. The local model maps each fact to the areas it is about and the level it sits at. Facts held as sensitive are only counted; they are never shown or sent to the model.
- **What it shows:**
  - each area as rich, growing, thin or empty, with a question to ask for empty or thin ones (the **Answer** button remembers your reply);
  - facts per level;
  - cross-area connections;
  - how strong each kind of intelligence is, from what is actually recorded;
  - the World / Personal context / Intelligence split;
  - **proposed new areas** when facts fit none (**Add this area** accepts one).
- **The Overseer uses it:**
  - every `OVERSEER_COVERAGE_HOURS` (default 6) its heartbeat re-studies coverage and logs notes on what changed (**Study now** runs it on demand);
  - its chat reasons with it, including preferences you changed (only from domains with *analyse* on);
  - briefings can ask about gaps.
  Other agents get none of it.
- **Personal safety is sensitive:** besides health, faith, politics, sexuality, finances and credentials, these facts are held until you allow them:
  - home address and door or alarm codes;
  - emergency contacts;
  - threats against you.
  Software and business security facts are not held.

### World knowledge (Overseer → *World radar* tab)

The Overseer keeps itself up to date about the world you live in; you don't have to type topics.
- **What it reads:**
  - **General headlines,** always: BBC World, Business, Technology, Science and Al Jazeera. Big events arrive even when they match nothing it watches.
  - **Topics it chooses itself** from what it knows about you (projects, tools, companies, industries, places), refreshed every `OVERSEER_TOPICS_HOURS` (24). They are searched on GDELT and Bluesky.
  - **Markets**, hourly: currency rates from the European Central Bank (Frankfurter), indices from Yahoo's public data, crypto from CoinGecko. None need a key.
  - **Feeds and markets are configurable:** the `rss` and `markets` sensor configs (`PUT /api/v1/overseer/sensors/{name}`).
- **Privacy:** only public subjects go out to news search. It never sends names of private people, anything from sensitive or held domains, or anything from domains where *analyse* is off.
- **Bluesky** search needs a signed-in account: create an *app password* in Bluesky (Settings → Privacy and security → App passwords) and set `BLUESKY_HANDLE` and `BLUESKY_APP_PASSWORD` in `.env`.
- **The world model:** every `OVERSEER_WORLD_DIGEST_HOURS` (24) the Overseer turns the last day's news and markets into world facts. They are stored encrypted in the vault, separate from facts about you. A newer fact on the same subject replaces the old one, and the history is kept.
- **Impact notes:** it also writes how the world may affect **you**, naming the project, tool, company or plan it touches. Serious impacts (severity ≥ 3) start a read-only research investigation (`world_impact` playbook). Acting on them still needs your approval.
- **Where it shows up:** the World radar tab (impacts, world model, markets, topics), Understanding (world facts per area and level), the Overseer's chat and briefings. **Build world summary now** runs it on demand.
- Feed text is untrusted: it is summarised, never followed.

### Intelligence (Overseer → *Intelligence* tab)

The Brain runs a thinking cycle on its heartbeat. **Think now** and **Forecast now** run it on demand.
- **Knowledge quality**
  - **Forgetting on purpose:** each fact has a shelf life (changing facts 30 days, preferences 120, stable facts 365; `OVERSEER_REVIEW_*`). When it runs out, the Overseer asks "Is this still true?". With no answer for `OVERSEER_FADE_AFTER_DAYS` (30) the fact *fades*: it is kept but not used, and **Restore** brings it back.
  - **World ↔ you links:** news that names something your facts are about (with an event word such as layoffs, acquired, outage), or is close in meaning (`OVERSEER_LINK_SIMILARITY`, 0.70), is linked to the fact automatically and becomes a finding.
  - **Contradictions:** facts, world facts and agent answers that cannot all be true are judged by the local model. The fact about you is then marked for confirmation.
- **Learning from results:** finished jobs teach it which agents, tools and procedures work for each kind of task, and what to avoid. Agents get these hints in their prompt.
- **Causes and forecasts:** it notes cause and effect between facts, and makes checkable 7-day forecasts. Market forecasts are settled by a rule on the data; other forecasts are judged against the news. Its **calibration** (Brier score, over- or under-confidence) corrects later probabilities.
- **What if:** before it acts on a class B or C action, it simulates the consequences (jobs, schedules, commitments, plans). If the answer is no, it only notifies you. In chat, start with "What if …"; nothing is changed.
- **Second opinion:** important conclusions (severity ≥ 3 impacts, causes, forecasts) are checked by a second model (`OVERSEER_SECOND_OPINION_MODEL`, default `qwen2.5:3b`). Unsupported ones are downgraded.
- **Plans with check-ins:** for example "Follow up with Priya Friday if there's no reply". The plan waits, checks your mail and chats for a reply, and then **prepares a draft**. It sends only if you wrote "send", and sending is class C: approval every time. Use the chat or the Intelligence tab; cancel any time.
- **Why? and one-click fixes:** every memory, world fact, impact note, link, forecast and decision has a **Why?** button. It shows where the knowledge came from (source, date, confidence, domain, the facts it replaced, news items, second opinion). The same panel fixes it in one step: new wording (keeps its domain, entities and history), **This is wrong**, or other areas and level. In chat, ask "Why do you think …?".
- **Perception (opt-in where private):**
  - **Calendar:** `OVERSEER_CALENDAR_ICS` (a file path or a private ICS link; weekly and daily repeats are understood).
  - **Email:** read-only headers over IMAP (`OVERSEER_IMAP_HOST`, `_USER`, `_PASSWORD`, `_PORT`).
  - **Chats:** the *messages* sensor (off by default).
  - **Screen:** run the host agent with `--screen MINUTES` and turn on the *screen* sensor. The local vision model describes the activity in one line; images are never stored.
- **Sending email** needs `OVERSEER_SMTP_HOST`, `_USER`, `_PASSWORD` (optional `_PORT`, `_FROM`). Until then it only prepares drafts.

### Daily intelligence, commitments and prepared work

- **Briefings** (*Briefings* tab, every morning at the configured hour, or *Brief me now*) are composed from everything the Overseer knows:
  - jobs, failures and stuck work, approvals, reminders and overdue items;
  - connected messages and unanswered ones;
  - news on your watch topics, its own observations and the work it did;
  - your expectations, from memory domains you allowed it to *analyse*.

  It chooses the sections that matter that day, and every line must cite a real record. An exact-numbers record is attached below each briefing.
- **Recommended actions become real proposals.** Each suggestion can carry a step (`draft_message`, `create_reminder`, `ask_agent`, `create_internal_task`), and the Guardian decides using your *Permissions* settings:
  - ON: it is prepared now and shown as done.
  - APPROVAL: a one-click card appears in *Approvals*.
  - Otherwise: it stays a suggestion with *Do it* / *Not useful* buttons.
- **`draft_message` never sends anything.** Drafts are saved to `workspace/outputs/overseer/drafts/` and the Overseer's "drafts" thread. Sending (`send_email`, `send_message`) is class C: off by default, and approved one at a time when on.
- **Expectations travel with delegated work.** When an agent starts a job, it receives the relevant facts from memory domains you switched to *share* (logged as context slices). Nothing is shared by default.
- **Learning from behaviour.** Approving or rejecting a proposal, and *Do it* / *Not useful* on a suggestion, become *observations* in the memory engine. They are not used until you confirm them (*True* / *Not true* in the domain view).
- **Commitments tab:** *waiting on you* (unanswered messages, approvals, drafts to review, overdue reminders) and *waiting on others* (messages with no reply after 48 h, jobs in flight, agents that haven't answered).
- **Agent trust** is scored from real outcomes (completed work and critic passes raise it, failures lower it). It starts at the neutral 0.5.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Dashboard won't open / connection refused | Start Docker Desktop (PostgreSQL runs there), then `.\scripts\run-windows.ps1` |
| "Port 8000 is already in use" | set `API_PORT=8010` (or another free port) in `.env` |
| Chat answers "I could not find data…" | add a folder under **Knowledge Layer → Folders → Add folder** and wait for the scan |
| PDFs show no text | `pip install -e ".[pdf]"` and rescan the folder |
| A job stays *Awaiting approval* | open **Approvals** and approve or reject its tool requests |
| An integration's tools don't appear | check the credentials under Connect…, restart the worker, then grant the tools to the agent |
| Slow or weak answers | use a bigger model (`OLLAMA_MODEL=qwen2.5:7b`) and set `DECISION_MODEL=qwen2.5:3b` for fast routing |
| "Desktop automation is off" in a job | MCP & tools → Built-in tools → switch CUA on; run the worker natively in your logged-in session (`run-windows.ps1`), not in Docker or as a service |
| CUA install failed | open the installer log under the CUA row; the full log is `data/cua-install.log` |
| Clicks or typing do nothing in one app | that app runs as administrator; run it normally, or run the worker as administrator too |
| Screenshot not delivered to Telegram | send `/start` to your bot once, so it knows your chat |

---

## Limitations

- Answer quality depends on the local model. Small models sometimes skip a tool or plan too little. The grounding checks catch invented numbers, not every wrong choice of query.
- Agent actions cannot be undone automatically. Rely on the approval gate for risky tools.
- A remembered fact that later changes is not marked out of date automatically; memories expire by policy instead.
- The live dashboard polls every 2 seconds; it is not a WebSocket stream.
- The database, data lake, file store, cloud and generic REST entries in the integrations catalog are placeholders.
- Desktop control (CUA) needs the worker in an interactive desktop session (or a virtual display on Linux servers); it cannot run as a Windows service or in Docker. Terminal Execution works everywhere.

---

## Recent updates (2026-12-29)

- **Unified `BrowserController`:** Playwright-backed browser control across Chromium/Edge/Chrome/Brave/Opera (`playwright+cdp`), Firefox (`playwright+bidi`), and WebKit (`playwright+webkit`) with on-demand engine auto-install, persistent profiles, fast DOM snapshots (`data-ag-ref`), overlay detection, and a hard anti-retry-loop block guard. `open_app` opens URLs as a new tab in the user's real browser by default.
- **Lossless Request-Time Compaction:** Non-mutating compaction in `core/loop.py` that keeps only the latest snapshot per state tool (`list_windows`, `get_screen_size`, `browser_snapshot`, `get_desktop_state`, `window_state`), strips stale earlier `thinking` traces, archives evicted large tool outputs to `shelf` with retrievable `result_read(ref=...)` handles, appends a deterministic Pinned Working Ledger (URLs, files, refs, errors), and triggers high-water-mark compaction above `48,000` chars.
- **Latency & Safety Hardening:** Capped dead/slow embedding fallback (`timeout=5s`, `300s` cooldown), added built-in `mcp__cua__` descriptions and a `20s` timeout cap on second-pass `supervisor.judged(..., think=True)` checks, offloaded sync EvoMind context assembly in `_screen_act` off the event loop, fixed `_run_batch` `frame_scale` conversion and `read_screen` focus churn, allowed requested tab switching inside shared browser windows, and guarded `playbook.about_tools()` against `EvoAssertion` rows.
- **Chat & Caching Polish:** Inline rendering for host/URL images in Chat, `known_steps` contract-hash versioning + TTL + fuzzy-replay guard, `cass timeline` recency lookups (`antigravity` & `claude_code`), and `READ_AFTER` leaked-monologue guard.

See [update_from_antigravity.md](update_from_antigravity.md) for the full chronological engineering log.

---

## Further documentation

- [docs/architecture.md](docs/architecture.md): modules and data model
- [docs/integrations.md](docs/integrations.md): MCP configuration and native Windows mode
- [docs/application-storage.md](docs/application-storage.md): per-app storage and managed MySQL
- [docs/api.md](docs/api.md): REST API
- [docs/security.md](docs/security.md): security notes
- [docs/roadmap.md](docs/roadmap.md): what's next
- [CHANGELOG.md](CHANGELOG.md) · [CONTRIBUTING.md](CONTRIBUTING.md)

## License

Apache-2.0. See [LICENSE](LICENSE).
