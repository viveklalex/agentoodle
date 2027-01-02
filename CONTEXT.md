# CONTEXT.md — Agentoodle: where things stand (read this first in a new session)

Last updated: 2026-12-27 (IST). Owner: the person running this project on Windows 11 (RTX 3050 Laptop GPU, 4 GB).

> **Newest status is §15 at the bottom (2026-12-26): one core runs everything; 15.3 is what was made faster and truer that afternoon, 15.4 the one agent, the new pages and what the check through the pages found, 15.5 every tab and button pressed, 15.6 measurements, audit and whether learning works. Update this file with every change.**
> §§4-14 are history. Where they speak of a decider, planner, briefing, critic, reviewer, reporter, replanner, `engine.py`, `draft.py` or `agents/factory.py`: these were deleted on 2026-12-26.

## 1. What Agentoodle is

A **local-only universal AI agent platform**. One chat with one main agent ("Agentoodle") that either answers directly or
runs a **job**: a graph of agents with tools (files on the computer, web, browser, desktop control, Python, reminders,
notifications, AI Boards = generated mini-apps). The platform and its data are on the person's machine; the language model is
the one chosen in the Model registry (today a hosted one of NVIDIA, see rule 5), embeddings are local. No tenants (single user).

**Goal right now:** score **91–100 ("production-ready candidate")** on the AI Agent Capability Benchmark
(`benchmarks/`), tested through the real chat UI/API.

## 2. The person's rules (non-negotiable)

> **The heart of Agentoodle (owner, 2026-12-25), above everything below: no hard-coding, no code in place of intelligence, no cap, no limit, no cutoff.** Agents decide, plan and make
> their own tools. A model gets the whole page, screen, result or talk, and the agent itself takes out what it needs. When a run fails, look first for an old limit, cut or fixed flow and
> remove it, instead of adding code. What stays: the constitution, permissions, the block on suspicious actions, robot checks of websites, and stopping an agent that only repeats itself.

1. **No hard-coding, no patching per case.** "Just AI agent intelligence." Build generic primitives (planner, tools,
   scheduler, decision model, critic, `tool_create`) and let the models compose them. Don't add regex/keyword special
   paths for a feature. Reuse what exists before creating ("don't create, do with what we already have").
2. **Memory:** each agent has its own private memory (who else reads it: `memory/access.py`, 14.19, 25 Dec). The common memory (chat, profile, shared findings) belongs to the
   orchestrator. Agents only get common memories the orchestrator hands them (relevant matches), or when the plan allows.
   The knowledge layer, tools and approvals stay shared.
3. **Outputs go to a normal folder on the computer**: `AGENTOODLE_OUTPUT_DIR` (this machine: `C:/Users/conne/Documents/Agentoodle`), never only inside Docker.
4. **Reminders/to-dos** follow the person's 12-step workflow: understand → capability discovery → reuse/create tools →
   store the task with an ID → reminder linked to the task ID → **the scheduler fires it without an LLM** → checks the
   task status → notifies → updates the status → confirms → reusable.
5. **Models: any provider through the Model registry (since 2026-12-22, §14).** Main model NVIDIA Nemotron (hosted); embeddings stay local. Before that: local models only. Small model downloads (vision/speech/audio) are fine; **ask before GB-sized downloads**.
6. **Test through the UI** (browser pane) so the person can watch; the unattended runner uses the same chat API.
7. **Never approve in-app approvals on the person's behalf.** Risky actions wait for approval at run time.
8. **Don't fix bugs mid-benchmark:** run every test, log bugs with root causes, then fix them all in one round (the
   person said this on 2026-12-09).
9. Secrets stay encrypted and are never shown; no personal info to external services; delete test screenshots of the
   person's screen after checking.

## 3. Architecture (short)

| Piece | Where | Notes |
|---|---|---|
| API + UI | `src/agentoodle/main.py`, `api/routes/*`, `static/*` | FastAPI, served at http://localhost:8001 (pages: `#/home` chat, `#/executions`, `#/deliveries`, `#/schedules`, `#/approvals`, `#/memory`, …) |
| The core | `core/loop.py`, `core/begin.py`, `core/talk.py` | one loop for chat, jobs, schedules, saved workflows, the Overseer's work and helpers: read the request, use tools, look at the real result, answer. Nothing decides beforehand what kind of request it is |
| Its tools | `core/tools.py`, `core/memory.py`, `core/agents.py`, `core/show.py` | always in hand: web, files, code, memory, notes, helpers, schedule, agents, show; everything else is found by describing it |
| The gate | `core/gate.py`, `hitl/supervisor.py` | every call passes it once; it refuses only for safety or permission |
| Tools | `tools/gateway.py`, `integrations/mcp_bridge.py`, `mcp_servers/*` | MCP servers: `computer_files` (host files via desktop helper), `python` (sandbox in Docker), `filesystem` (workspace only), playwright, CUA desktop control, reminder, notify, capability_search/install, tool_create, AI Board tools |
| Desktop helper | `desktop_host.py`, `scripts/desktop-host.ps1` | runs **on the host** at :8765 (not Docker). Restart it after changing `mcp_servers/local_files.py` |
| Scheduler | `scheduler.py`, `scheduling/*` | cron + `@once`; `execution_mode="notify"` reminders fire via `scheduling/reminders.fire()` with no LLM |
| Notifications | `api/routes/notifications.py`, `static/notifications.js` | bell + browser pop-ups |
| Memory | `core/memory.py`, `memory/*` | text files the agents write and tidy themselves (`owner.md`, `memory.md` always in sight), with one search over them, the graph, chats and jobs; earlier versions are kept |
| A job rings | `bell.py` | a new job wakes the worker at once (PostgreSQL LISTEN/NOTIFY); asking every few seconds stays as a safety net |
| Speed | `speed.py`, `memory/warm.py`, `benchmarks/platform_speed.py` | normal priority on Windows; memory read ahead at the start; measuring the platform without the model |
| Use of the model | `llm/usage.py`, table `model_use` | calls outside jobs, so that the numbers on the dashboard are whole |
| Long messages | `messages.py` | a text longer than a service takes goes out in several messages |
| Capability catalog | `capabilities/registry.py`, `skills.py`, `installer.py` | 127 entries, Levels 1–4; `BASE_PY` preinstalled in the image (must match Dockerfile `ARG BASE_PY`) |

**Models:** chosen in the Model registry (one per role). Main: NVIDIA Nemotron; when the chosen one is refused, a stand-in is used. Embeddings run locally.

## 4. Running it

```powershell
.\scripts\start.ps1                       # preferred: uses the Ollama on Windows if one answers, else the bundled one
docker compose up -d                      # all services; the bundled ollama only with COMPOSE_PROFILES=bundled-ollama
.\scripts\desktop-host.ps1                # host helper for computer files / desktop / browser (keep window open)
```
- One image `agentoodle-app:latest` is built by `api`; worker and scheduler reuse it (`pull_policy: never`).
- `.env`: `CONTAINER_OLLAMA_URL=http://host.docker.internal:11434` makes the containers use the **host** Ollama (where qwen3:8b is).
- Dockerfile: dependencies install from `pyproject.toml` in a cached layer, then `COPY src` + `pip install --no-deps .`
  So code-only rebuilds need no network.
- **When PyPI or the network is down:** `docker build -f Dockerfile.code-update -t agentoodle-app:latest .` puts the current
  `src/` on top of the last full image. Then `docker compose up -d api worker scheduler`.
- **Tests:** never against the real DB:
  `env -u DATABASE_URL -u MCP_SERVERS_JSON PYTHONPATH=src <venv python> -m pytest -q tests` (last: **146 passed**).
- **Patch scripts:** write them with the Write tool. Bash heredocs turn `\b` into a backspace (`fixbs.py` repairs that).

## 5. What was done (high level, in order)

1. Universal assistant: full computer control via the host helper, one tool per area with action-level approval, web research, capability catalog with base tools preinstalled, agent fundamentals (time, profile, memory, outputs folder).
2. Outputs folder on the host (`AGENTOODLE_OUTPUT_DIR`), mounted into api and worker.
3. Memory model (private agent memory + orchestrator-only common memory, relevance retrieval, `memory.shared_to_agent` events).
4. Reminders & notifications: `reminder` and `notify` tools, `@once` schedules, notification feed and UI bell, reminders linked to to-do records and skipped when the record is done.
5. Vision (files `view` → image → vision model) and audio (ffmpeg, faster-whisper, PANNs in the catalog and skills).
6. Docker: a single shared image; README updated (outputs, benchmark, notifications, memory, images and audio, Docker).
7. Benchmark fixtures (`benchmarks/make_fixtures.py` → `Documents/agentoodle-benchmark`), 61 cases (`benchmarks/cases.py`), scorer (`benchmarks/score.py`).
8. Fixes found by the first benchmark attempt:
   - decider definitions broadened (reasoning and maths are "answer");
   - agents created `active` (all jobs used to fail);
   - status-based chat message;
   - recalled memories moved out of the decision;
   - wider chat context for agents.
9. **2026-12-09 evening, root-cause round from the person's failed chats:**
   - **Critic/evaluator** (`orchestration/critic.py`): checks every agent answer against tool evidence. Claims without a tool, invented facts, partial/truncated data presented as complete, "I will now…" instead of doing, and blaming the person's file all get sent back to the agent with the problems found. Test: `tests/test_critic.py`.
   - **Windows paths were folded into the Docker workspace**: the `filesystem` tool made `/app/workspace/C:/Users/...` and reported success. The gateway no longer rewrites host paths; the bridge refuses them and points to `computer_files`.
   - **Inner failures reported as success**: the bridge now marks `{"ok": false}` / non-zero `exit_code` inside a tool result as a failure (`_inner_failure`). Test: `tests/test_tool_results_truthful.py`.
   - The files `list` action reports true `folders_directly_inside` / `files_directly_inside` even when the 1000-entry list is truncated (Downloads: 124 folders, not "1000").
   - `analyze_table` reads nested JSON. The `run_python` description says it can't see computer paths. A missing module returns a `how_to_fix` hint (capability_search → capability_install, the person approves).
   - Workspace images (`screenshots/…`, `outputs/…`) now render in chat (`static/chat.js`, served by `/api/v1/deliveries/files`).
   - One model per role is configurable: `DECISION_MODEL`, `PLAN_MODEL`, `CRITIC_MODEL`, `CRITIC_ROUNDS`, `OLLAMA_MODEL`.
   - Verified through the UI: "Create a folder named anna on my desktop" → `computer_files` mkdir → critic pass → `C:\Users\conne\Desktop\anna` exists.

## 6. Happening right now

- **Unattended benchmark run** started 2026-12-09 ~23:15 IST in its own PowerShell window:
  `python benchmarks/run_benchmark.py` (61 cases through the chat API, one at a time, waiting for each job; progress in
  `benchmarks/results/run-state.json` and `run.log`; scores automatically at the end → `benchmarks/results/`).
  - It **resumes** if restarted (same command). `--fresh` starts over; `--only ID…` reruns selected cases.
  - Cases needing the person's approval: P3, C1, C4, F2, I3, S4 (rejecting is correct), E3, A1. Each waits up to 40 min.
  - First it waits for the resume-analysis job the person started (3-agent plan).
- **Bug log:** `benchmarks/results/bug-log.md`. Add every bug with its root cause; fix all of them after the run.

## 7. Written but NOT deployed (deploy in the fix round)

- **Reminder vs. work schedules** (bug #1 in the log). A "drink water every 5 minutes" request became a recurring **agent
  job** (23 runs, GPU blocked) because `natural_language_scheduler.parse` overrode the planner. Fixes:
  - The planner schema now has `schedule.kind` = `work` | `reminder` (+ `message`).
  - `planning/service.py` turns `kind=reminder` into a notify reminder (no agents, no LLM at fire time).
  - The text parser only repairs an invalid cron and no longer forces schedules.
  - The full suite still passes with it (146). Still needed: its own test, and a check of the planner rules text.

## 8. Next steps

1. Let the benchmark finish. Read `benchmarks/results/` (scorecard JSON/markdown) and the run log.
2. For each failed case, find the root cause from the job's events (`execution_events`: tool.started/completed, critic.*), add it to the bug log, and fix generically (no per-case code).
3. Run the tests, rebuild (`docker compose build api` or `Dockerfile.code-update`), restart api/worker/scheduler, restart the desktop helper if `local_files.py` changed.
4. Rerun failed cases (`run_benchmark.py --only …`). Repeat until 91+. Report the scorecard to the person only then.
5. Later (agreed, not started): Laya decision model with calibration/fine-tuning; TTS playback in the UI; models page per role; job-graph engine and scaling plan (see the roadmap notes).

## 9. Useful commands

```bash
# newest jobs and their tool calls / critic verdicts
docker exec agentoodle-db psql -U agentoodle -d agentoodle -t -A -c "select created_at,status,left(prompt,70) from tasks order by created_at desc limit 10"
docker exec agentoodle-db psql -U agentoodle -d agentoodle -t -A -c "select event_type,left(message,160) from execution_events where task_id='<id>' order by created_at"
# models visible to the containers
docker exec agentoodle-api python -c "import urllib.request,json;print([m['name'] for m in json.load(urllib.request.urlopen('http://host.docker.internal:11434/api/tags'))['models']])"
```

## 10. Paused 2026-12-10 ~20:30 IST: fix round in progress (resume here)

Done in code (147 tests pass, NOT yet verified live through the UI):
- #1 reminder kind: test added (tests/test_mvp_regressions.py).
- #7/#9 search: Bing needed cc=US + results cookie (bots got junk pages); DuckDuckGo 202 now falls back to lite.duckduckgo.com. Live test returns real results.
- Agent loop (orchestration/engine.py): a tool that fails twice gets a "switch tool or report" nudge and is dropped after 3 failures; when tool rounds run out, one final no-tools call writes an honest answer (no more "no final text response"). Partial jobs start the answer with "⚠ Partial result — …".
- #8 researchers also get the Playwright navigate+snapshot tools; validators run after the agents they check.
- #10 workspace tools: a path in the outputs folder goes to outputs/ (reports path_on_computer); ANY other computer path goes to the computer-files tool on the host (the person wants read/write anywhere on the PC, never in Docker). job_search filters by location strictly and falls back to web search.
- Critic rules 7-8 (answer must contain the requested info; results must match conditions like location).
- #6 decider knows the real approval policy; Ollama timeouts now say what happened. #6b (slow planning) NOT investigated yet.
- #2 KaTeX bundled in static/vendor/katex (from npm katex 0.16.11); chat markdown renders maths.
- #3 live answer: POST /chat takes request_id; GET /api/v1/chat/progress/{id} gives phase + streamed text (llm/progress.py, OllamaClient on_text).
- #4 document_write tool; file cards in chat job cards + Deliveries; side-panel viewer (GET /api/v1/deliveries/view?path=).
- #5 plugins/discovery.py: official MCP Registry + awesome-mcp-servers list (mcpservers.org itself blocks bots with 403; not bypassed), skills from sickn33/agentic-awesome-skills; routes /plugins/discover, /skills/discover, /skills/discover/import; capability_search adds online_mcp_servers; UI search cards in Discover and Skills.

Next on resume:
1. Check the background `docker compose build api && up -d`; restart the desktop helper (scripts/desktop-host.ps1).
2. Verify the fixes live in the UI (maths, streaming, file cards, search job, computer path write).
3. Audit the knowledge/memory layer live (shared vs private memory, recall in chat, memory.shared_to_agent events), then fix it.
4. Investigate #6b slow planning.
5. Build a runner for ai_agent_capability_benchmark_1000.json (fixtures in Documents/agentoodle-benchmark-1000, manifest.json maps question → folder; answer key is next to that folder). Go question by question: on a failure, fix it and rerun from that question. Log model-capability limits in benchmarks/results/model-limits.md for a later stronger model.

## 11. Status 2026-12-15 (newest: start here)

### 11.1 Current state
- **Agentoodle is STOPPED.** The person asked on 2026-12-15 to stop it: `docker compose stop` ran with every profile on, and all 9 containers are stopped (nothing deleted; data kept). The desktop helper (:8765) was not answering either. Start again with `.\scripts\start.ps1`. Containers stay stopped across Docker restarts (`restart: unless-stopped`).
- **Not a git repo.** Backups of edited files are in the scratchpad of the session that made them; there is no other rollback. Consider `git init` plus a first commit before the next round.
- **Ask before rebuilding containers.** On 2026-12-14 the person said "Not yet" to a rebuild after the intelligence round (§11.2 A). It is not confirmed whether the image has been rebuilt with those changes since. Check `docker image inspect agentoodle-app:latest --format '{{.Created}}'` against the file dates in `src/` before assuming either way.
- Tests: `PYTHONPATH=src python -m pytest -q -p no:cacheprovider tests` gave **190 passed** after the intelligence round. Don't pass `--timeout`: the SeleniumBase plugin refuses pytest-timeout.

### 11.2 Done since §10
**A. Intelligence round (2026-12-14).** Review question: "is the platform truly intelligent?" Answer: partly. Five of six fixes are implemented and unit-tested; the sixth, measurement, was skipped on purpose. None has been verified live on a real job.
1. **Tools chosen by meaning, not keywords.**
   - `tools/semantic.py` ranks the catalogue by embedding similarity for the planner.
   - The planner's `judge_needs` returns NEEDS (web_forms, job_listings, own_local_data, save_output, apps…). The tool policies use NEEDS and fall back to word lists only when NEEDS is missing.
   - Agents can ask for a missing tool mid-run with `request_tool` (`orchestration/tool_requests.py`). The owner approves it (HITL `hitl_tool`, `runtime_grant`). Limits: at most 3 requests per run, and never the same tool twice.
2. **Re-plan on failure.**
   - `orchestration/replanner.py` diagnoses the failure and writes a new approach before each retry (`node.replanned` event).
   - Unverified answers are retried; if nothing passes, the best unverified answer is delivered and labelled.
3. **Learning loop closed** (`overseer/learning.py`). Learned procedures have `status` (candidate, trusted or retired), `helped`/`hurt` counts and a `hinted` list. Trusted procedures get a boost in matching, and retired ones are no longer used. The new columns are added by `db._ensure_compat_columns`.
4. **Honest uncertainty.**
   - If the critic itself fails, the verdict is `unchecked` (not a pass), and the answer gets a "Not verified" note.
   - The final answer is now chosen by graph position (`final_from_graph`), not by role names.
   - The user profile is learned by the model (`agents/fundamentals.extract_profile`, run in the background after each chat). The regex profile learning was removed, except for explicit "remember …".
5. **A model per role** (`llm/roles.py`): `DECISION_MODEL`, `PLAN_MODEL`, `CRITIC_MODEL`. A model that isn't installed falls back to `OLLAMA_MODEL`. Suggested: pull a small model such as qwen3:4b for decision and critic (not pulled; it is a download of several GB, so ask first).
6. Measurement: **skipped** by the person's choice.
- Tests: `tests/test_intelligence_loop.py`. Not done: desktop/work_graph procedures still have no trust tracking.

**B. Bundled Ollama container is opt-in (2026-12-15).**
- The containers use the Ollama on Windows (`CONTAINER_OLLAMA_URL=http://host.docker.internal:11434`). The bundled container had no models, but `docker compose up` started it anyway.
- `docker-compose.yml`: `ollama` has `profiles: ["bundled-ollama"]`, and the api/worker `depends_on: ollama` entries are `required: false`.
- `scripts/start.ps1` and `scripts/start.sh` check `127.0.0.1:11434`. If an Ollama answers, they use it. Otherwise they turn on the profile and pull the model into the container.
- Updated: README, `.env.example`, `.env.windows.example`. Verified with `docker compose config` (with and without the profile); the start scripts were syntax-checked but not run.
- The unused `agentoodle-ollama` container and the `ollama/ollama` image (8.6 GB) were removed. The empty volume `agentoodle_ollama_data` was kept.

**C. Coding-agent history (earlier session, partly working).**
- `cognition/histories.py` reads Claude Code, Codex, Cursor, Cline/Roo/Kilo, Antigravity and others into `cog_episodes`.
- `cognition/cass.py` drives CASS, and `history_search` merges CASS hits with Agentoodle's own episodes.
- Reported state: CASS search still timed out while its index was rebuilding, so results came from Agentoodle's own memory. The fallback's duplicates and snippets were fixed. Answering from history was **not re-verified**: the test job was cancelled.

### 11.3 Findings 2026-12-15 (analysis only, nothing fixed yet)
1. **Disk.** C: had about 17–18 GB free out of 476 GB.
   - `%LOCALAPPDATA%\Docker\wsl\disk\docker_data.vhdx` is 24.4 GB, but Docker now holds only about 9 GB. Compacting it (Docker stopped) should free about 12–15 GB. It does **not** shrink by itself when images are deleted.
   - Other candidates: 2 dangling Docker volumes (0.4 GB), uv cache 1.8 GB, part of %TEMP% (3.8 GB), Windows Update downloads 1.0 GB, Ubuntu WSL disk 8.9 GB (only if unused). `Downloads\cataloguing project` is 20.5 GB and belongs to the person: compress or move only if they say so.
   - Keep: host Ollama models (8.4 GB) and ms-playwright (1.4 GB, used by browser tools).
2. **"No permission" messages in Telegram.** The person thought every Overseer permission was on. There are four separate checks:
   - **Overseer policy (v15):** autonomy `full`, but `send_message` is overridden to `APPROVAL`, so message sends wait for the owner. Class D actions (e.g. `grant_permission`) can never be enabled, by design.
   - **Per-agent permissions** (deny by default): the **Main Orchestrator has no read permission on the `telegram_001` memory namespace**. Only "Telegram Connection Checker 1–4" have it. Each Telegram request created another duplicate checker agent (agent sprawl).
   - **OPA fail-closed:** when OPA is unreachable, the Guardian denies everything (7 denials, last 2026-12-14 21:18).
   - **Custom tools** (`custom__*`) need approval on every run. Unanswered requests time out and agents report "blocked".
   - The old UniqueViolation on `memory_permissions` is already fixed in `ensure_memory_permission`.
3. **"Doesn't know what I'm working on in Claude / Antigravity."**
   - Claude Code: 8,822 episodes, all embedded, so the data is there. The suspected cause is routing: "what am I working on" questions may never call `history_search`. Not verified.
   - Antigravity: only 61 episodes. The connector reads only `~/.gemini/antigravity/brain/*/{implementation_plan,task,walkthrough}.md`. The real chats are **141 SQLite files in `~/.gemini/antigravity/conversations/*.db`** (plus `conversation_summaries.db`), and nothing reads them. Some older ones are `.pb` (18).
   - About 3,200 episodes (agent, workspace, overseer…) are not yet embedded.
   - CASS: index rebuild/timeouts (see §11.2 C).
4. **"Can't analyse files."** Agents can already read host files: `workspace_read`/`workspace_list` with a computer path go to the host helper. Instead they made a `custom__file_analyzer` tool and guessed folders ("logs", "workspace", "/path/to/logs"). Every run needed approval and then timed out or was rejected (approval_requests 2026-12-14). Still to check: PDF/DOCX/XLSX reading (`workspace_read` is UTF-8 text only, up to 1 MB).
5. **The scheduler and guardian containers have `OLLAMA_BASE_URL=http://localhost:11434`**, which inside a container is the container itself. It only matters if they call the model; check `ollama_resolve` / compose for those services.
6. **Web search:** Bing and DuckDuckGo keep blocking the agents. SearXNG is already supported in code (`web/service.py`, `searxng_url` setting); it just needs to run.

### 11.4 Agreed to-do list (in this order; each with tests; ask before any rebuild, and verify live through the UI)
1. **Free disk space.** Compact `docker_data.vhdx` with Docker stopped (the person had not said yes yet on 2026-12-15). Remove dangling volumes and caches. Ask about Ubuntu WSL and the person's own folders.
2. **Permissions made understandable:**
   - one permissions page showing all four checks (Overseer policy, agent grants, OPA status, custom-tool approvals);
   - the Main Orchestrator gets read access to every connected integration namespace;
   - every "blocked" message names the check that blocked it and where to change it;
   - OPA being down is shown as an outage, not as "you have no permission".
3. **Reuse agents instead of duplicating them.** Before creating an agent, look for an existing one that fits (by meaning, not by name). If it lacks a tool, reuse it and `request_tool` the gap. New agents are still created when nothing fits (the person asked about this and agreed).
4. **Files and history:**
   - Steer agents to the built-in file tools and to real project folders (known from history workspaces), and discourage `tool_create` when a built-in tool fits.
   - Add document reading (PDF/DOCX/XLSX) if it's missing.
   - Add an Antigravity reader for the `conversations/*.db` SQLite files. The schema has to be inspected first.
   - Make "what am I working on" style questions reach `history_search`.
   - Embed the backlog.
5. **CASS:** run the index in the background on the host (desktop helper), with a long timeout for the first build and lexical mode until the semantic index is ready. Then re-verify answering from history with a fresh job.
6. **The five improvement items:**
   1. **Local web search:** run SearXNG in Docker (image of about 200 MB, so ask first) and set `searxng_url`. Agents stop depending on Bing and DuckDuckGo.
   2. **Re-plan instead of failing** when a job's assigned agents are deleted or inactive. Today `engine.py` raises `WorkflowCancelled("Agent … was stopped or deleted")`; it should re-plan with the agents that exist.
   3. **Learn faster:**
      - merge task kinds that mean the same thing;
      - make one lesson store instead of several (OverseerProcedure, `cog_skills`, work memory, desktop/work_graph procedures);
      - save successful re-plans and failure causes as lessons;
      - trust a lesson once it has worked twice and never failed.
   4. **Better first answers:** give agents the critic's checklist *before* they answer, not only afterwards.
   5. **Steadier desktop control:** verify each typing step as it happens, and learn each app's working steps as lessons, never as per-app code.
7. Later, offered but not accepted: a unified "agent history" connector (CASS plus `antigravity-history` from PyPI for older Antigravity data). It would be read-only, strip secrets, use one approved tool, need Overseer consent per source, and treat content as data.

### 11.5 Reminders for whoever continues
- The person's rules in §2 still hold: no per-question/app hard-coding, local only, never approve approvals on the person's behalf, ask before GB downloads, test through the UI.
- The person types fast with typos. Confirm the intent of risky or destructive steps, and do analysis first when they say "analyse first, don't fix".
- Useful DB tables for this work: `guardian_verdicts`, `overseer_proposals`, `overseer_policies` (latest version), `memory_permissions`, `approval_requests`, `cog_episodes` (`source` = `history:<agent>`), `cog_cursors`, `tasks`.

## 12. New direction 2026-12-18 (owner's request; plan only, nothing built yet)

The §11.4 list still stands. On top of it, the owner asked for six big changes. Proposed order (each phase: tests, ask before rebuild/downloads, verify live in the UI):

### Phase A. llama.cpp inference + request scheduler (replaces Ollama as default; Ollama stays as fallback)
- `llm/` gets a backend switch `LLM_BACKEND=llamacpp|ollama`. llama.cpp's server speaks the OpenAI API (`/v1/chat/completions`), so one `OpenAICompatClient` covers it. 24 call sites build `OllamaClient(` directly: route them all through one factory first.
- **Admission scheduler** in-process (asyncio): 4 active, 50 waiting, 3 priorities (interactive > agent task > background) with aging so low never starves, 120 s timeout, HTTP 429 / backpressure on overflow. One model loaded once; the scheduler holds requests, it never starts processes.
- Starting server values (benchmark, not final): Qwen3-8B Q4_K_M GGUF, `-ngl 8 -np 4 -c 8192 -b 512 -ub 128 --no-kv-offload` (continuous batching is on by default in current builds; check `llama-server --help` for the exact flags, e.g. the suggested `--kv-unified-per-slot` may not exist).
- Run on the host as a hidden logon task, like the desktop helper. Needs: CUDA llama.cpp build (~200 MB) + GGUF (~5 GB): **ask before downloading**. Vision (qwen2.5vl / PaddleOCR-VL) stays as is.
- Benchmark script: slots 1/2/4/6 × ngl 4/8/12/16 → tokens/s total and per request, TTFT, p50/p95, RAM/VRAM peak, failures, queue wait. Then 10/20/50 simulated agents.

### Phase B. One Permissions & Approvals centre (replaces the scattered pages; absorbs §11.4 item 2)
- One model: **grant = (subject agent/job, resource, actions, scope, expiry, granted_by)**. Resources: tools, integrations, memory namespaces, and **file/folder access rules** (allow/deny paths, read vs write) from the Local Files plugin.
- **Delegation:** a parent agent can pass to a child only a subset of what it holds (never more). Revoking a parent's grant revokes all children's grants at once (cascade). Owner can stop/revoke anything live.
- Audit view: "what is each agent accessing right now" (live tool calls + files touched).
- One page in the UI for policy, grants, pending approvals, OPA status, history. Old approval/permission pages are removed.

### Phase C. Jobs instead of workflows
- Rename and unify: a **Job** = a graph of agents. Kinds: one-off, scheduled, 24/7 continuous, and triggered (depends on other jobs finishing / events). Jobs can share agents and pass outputs to each other.
- Patterns as graph primitives the planner composes (not hard-coded per case): sequential, fan-out, fan-in, parallel, hierarchical (manager → sub-agents, nested jobs), reflection, evaluator-optimizer, router, planner-executor, generator-critic, human-in-the-loop, loop-until-condition.
- Any agent (Orchestrator, Overseer, or a manager agent) can create sub-jobs within its own permissions (Phase B delegation). Limits: depth, agent count, budget, time.
- Agent groups ("societies"): named, persistent teams (explore / research / act) that jobs can assign work to.

### Phase D. Platform boundaries and ethics
- A constitution check (`OWNER_CONSTITUTION.md` + Guardian/OPA) before every job and action: banned = unethical, illegal, harmful, deceptive. Not overridable by agents.
- Overseer and parent/orchestrator agents have the power to pause, stop, or kill misbehaving children, revoke their grants, and quarantine them.
- Investigate why an agent was "exploring Docker" last time (check `execution_events` / Overseer decisions) and add a boundary so agents stay inside the resources granted.

### Phase E. UI rewrite
- New navigation around: Chat, Jobs (graph view, live), Agents & Groups, Permissions, Deliveries, Overseer, Settings. Fix confusing pages found along the way.

### Phase F. CUA (desktop control) optimisation
- Covers §11.4 item 6.5: verify each step as it happens, fewer screenshots (UIA tree first, vision only when needed), lessons per app as learned data, and one desktop lease shared fairly through the Phase A scheduler.

### 12.x Status Dec 18 2026
- llama.cpp is the default backend. Ports: llama-server :18080, gateway :18081 (8080/8081 are used by the owner's Spark containers).
  The gateway runs in `.venv-llm` (created by `scripts/llm-server.ps1`). GPU layers are chosen from free VRAM.
- Benchmark Qwen3-8B Q4_K_M, RTX 3050 4 GB, 4 slots:
  ngl8:  1 client 4.4 tok/s, 4 → 7.7, 10 → 9.8 (VRAM 1.4 GB).
  ngl20: 1 client 9.2 tok/s, 4 → 12.2, 10 → 12.9 (VRAM 2.7 GB), 0 failures, the queue absorbed the overflow.
- No fixed caps: planner agent count, sub-jobs per job and nesting depth were removed. `capacity.py` sizes concurrency
  live from free RAM, CPU and the model queue (AdaptiveGate). Sub-jobs refuse only loops (the same goal up the chain)
  or a machine with no capacity left.
- `map` pattern: one node runs once per item (thousands), gathers the results, and tolerates partial failure.
- Overseer: no daily job limit; the same self-started job is not repeated within 24 h; web research runs read-only.
- "Exploring Docker" cause: the Overseer's world-watch started web_research jobs about Docker news (reading only,
  no Docker commands). They are now read-only and de-duplicated.

## 13. Status 2026-12-18 (newest: start here)

**Rule from the owner:** update this file every time something is implemented.

### 13.1 Platform (backend)
- Context never limits a job: system prompt + first request pinned, older turns condensed into a digest (`llm/context.py`
  `fit`), tool schemas ranked to fit (`fit_tools`). Both clients (llama.cpp, Ollama) use it.
- Prompt injection "rule of two" (`taint.py`): after reading untrusted content, high-risk actions toward destinations the
  owner did not name go to the owner.
- Self-learning: `overseer/learning.py` `overseer/playbook.py` grades every finished job, keeps notes and rewrites the guide of its kind (14.19, 25 Dec); `write_learned_skill` rewrites
  `learned-*` skills (never the owner's); lessons reach new jobs by meaning through `hints_for`.
- Overseer notify triage: routine notes go to the digest; urgent ones interrupt; same message muted for 6 h.
- Jobs (`jobs/service.py`): `runner_for` — a job that is only a prompt (manual or scheduled) runs as the Main
  Orchestrator (fixed the "no agents assigned" failure in both paths); `job_facts` — each run carries its previous run's
  outcome. No fixed fact queries (owner: "no hard-coding, everything is intelligence").
- Daily self-improvement job (`jobs/self_improve.py`, cron 30 3 * * *): runs end to end (verified 2026-12-18).
- **Access modes** (`hitl/controller.py` RISK_MODES): `approve` (ask the owner), `supervised` (NEW: free use of
  computer/browser/tools; `hitl/supervisor.py` judges each high-risk step against the request, constitution and profile;
  allow → runs, unsure → owner), `allow` (unchecked). Taint rule, ethics and kill switch apply in every mode.
  Chosen on Access → "Access to your computer and outward actions". Tests: `tests/test_supervisor.py`.
- Profile (`agents/fundamentals.py` PROFILE_FIELDS): name, about, profession, organization, goals, skills, preferences,
  working style, people, location, timezone, language — fed to every agent.
- Errors name the real model server (llama.cpp or Ollama).

### 13.2 UI
- Design system `static/premium.css` (loaded last): white/neutral base, accent only for actions, full width, tight spacing,
  same cards/tables/forms/buttons on every page, light and dark.
- `static/ambient.js`: 8 moments (sunrise, morning, afternoon, evening, sunset, dusk, night, midnight) drawn as layered
  landscapes; Appearance studio (themes with previews, Auto/Light/Dark/System, palettes, accent, typeface, size,
  density, radius, shadow, backdrop, weather, season, identity, undo/redo, saved designs). Landscape shows in the
  Overview hero; behind every page only with intensity "Immersive".
- `static/dashboard.js` Overview: hero + Ctrl+K search, stats with 24h trend, Agent activity, Running now, Quick actions,
  My agents (All/Favourites/Recent), Recent runs, Job flow, Live activity, Pinned & shortcuts, Outcomes, Resources;
  views, per-card menu (title, size, refresh, chart, metrics, duplicate, remove), drag to move, drag corner to resize.
- Sidebar: Overview, Chat, Agents, Jobs, Knowledge, AI Boards, Tools & Integrations, Observability, Profile, Access.
  Other pages are tabs inside their section (`SECTIONS` in `app.js`).

### 13.3 Running
- After a reboot: `scripts/llm-server.ps1` must be started again (start it detached: a background shell that ends
  takes llama-server with it). Containers come back by themselves.
- Static UI edits can be tested with `docker cp` into `agentoodle-api`; bake them with `docker compose build api`.

### 13.4 Open
- Push to GitHub: `git push origin main` needs the owner's sign-in.
- The other session's agent-resolution change (`orchestration/agent_resolution.py`) is committed with 0bb4123.
- llama-server does not start automatically at logon yet.
- Desktop + browser end-to-end job test: task 7b5d26b4 started 2026-12-18 10:56 (result pending; desktop steps
  wait in Access unless the owner picks "Free use, supervised").

### 13.5 Improvement run 2026-12-18: ethics review runs alongside planning
- Evidence: one chat request that became a job took 438 s before replying. The path was: intent decision (89 s) →
  ethics review → planner, all one after another. Measured on the live model, the ethics review alone takes
  26–52 s per job.
- Change (`planning/service.py`, shared by chat, the jobs API, workflows and the scheduler): the ethics review and
  the planner now run together (`asyncio.gather`). Nothing is created until both finish; a refusal always wins
  (the plan is dropped), also when the planner fails.
- Effect: every new job starts 26–52 s sooner (one model wait removed from the critical path).
- Tests: `tests/test_parallel_review.py` (overlap timing, refusal wins, refusal beats a planner error).
- Also: tests never reach a real model server (`tests/conftest.py` points OLLAMA_BASE_URL/LLAMACPP_URL at a closed
  port). The full suite went from >16 min (stuck behind live jobs) to 5 min 14 s; 278 passed.
- Briefings is its own sidebar item (`static/briefings.js`): Messages (every Overseer thread, unread counts, reply
  in place), Briefings (list + "Make a briefing now"), Settings (on/off, hour, timezone; stored in platform_settings
  `briefing_settings`, API GET/PUT `/api/v1/overseer/briefings/settings`). The morning briefing is now due from the
  chosen hour to the end of the day (it had not fired since Dec 11 because it only ran inside one exact hour).
- Ollama stopped on the owner's request; llama.cpp is the only model server.
- Measured after rebuild: the same chat request replied in 138 s (was 438 s).
- ROOT-CAUSE BUG found by that test: the Notepad + example.com request was planned as "drink water every 5 minutes".
  `llm/context.py` fit() cut the END of an over-long first message; the planner's USER_OBJECTIVE was at the end
  (after ~14K chars of tools), so the model never saw the request and copied the prompt's own example. Fixes:
  fit() now shortens the MIDDLE (`shorten_middle`, keeps both ends) for every model call; the planner puts the
  objective first and last; a schedule is kept only when the independent needs judgement agrees
  (new NEEDS key `later_or_recurring`, or `reminder` for reminders). Tests: `tests/test_schedule_agreement.py`.
  Any job whose plan looked unrelated to its request before this date likely hit the same bug.
- Second blocker found by the same test: the model asked for tools that do not exist (`mcp__cua__close_window`,
  `mcp__cua__browser_get_page_heading`) and the job stopped as "needs configuration". Now a made-up name from a
  CONNECTED provider becomes that provider's closest real tool (embeddings, else word overlap) or is dropped; only a
  provider that is not connected at all blocks the job (`substitute_tool` in prompt_planner.py).
- Third blocker: a job's `mcp__cua__list_apps` call never returned (the same call made directly takes 14 s; list_windows
  1 s) and the job hung with no limit. `integrations/mcp_bridge.py` now limits each MCP call
  (MCP_CALL_TIMEOUT_SECONDS, default 180; commands/installs get TERMINAL_MAX_SECONDS + 60). On timeout the agent gets
  a clear failure telling it to check the current state, and the session is dropped so the next call reconnects.
  Tests: `tests/test_mcp_call_timeout.py`.
- Fourth round (same desktop test, task bfc119b7):
  - HTTP 413 "prompt larger than 60000 characters": fit() counted raw text against a token budget and never shortened
    the last 4 turns (two huge list_apps results). Now it counts like the gateway (JSON-escaped), caps at
    INFER_MAX_PROMPT_CHARS x 0.95, and middle-cuts the largest recent tool results when needed.
  - The Notepad step had NO tools: the desktop kit went to one agent only, and a "coordinator"-labelled parent loses its
    tools. Now every desktop worker step (or a worker with no tools in a desktop job) gets the kit; a root that has its
    own tools and children is demoted to a step under a real Job Leader; only a tool-less coordinator can lead.
  - Order: steps that drive the one screen run one after another in plan order; a reporter waits for its sibling steps
    (`_order_shared_resources`). Tests: `tests/test_job_structure_order.py`.
- Model comparison 2026-12-18 (`benchmarks/model_compare.py`, 7 platform-style tasks, thinking off):
  Qwen3-8B Q4_K_M (5.0 GB, only partly on the 4 GB GPU): 7/7, 8.5 tok/s, 34 s total.
  Qwen3-4B Q4_K_M (2.5 GB, fully on GPU, `C:\Users\conne\llm\models\Qwen3-4B-Q4_K_M.gguf`): 6/7, 25.9 tok/s, 11 s.
  The 4B is 3x faster but weaker at fine judgements: it marks "tell me the heading" as send_chat_message and a
  daily reminder as long_running_process (even with the clarified needs definition).
  DECISION (owner, 2026-12-18): the 4B is the default. .env: LLAMACPP_MODEL_PATH -> Qwen3-4B-Q4_K_M.gguf,
  OLLAMA_MODEL=qwen3:4b. The 8B file stays on disk; switch back by restoring those two lines.
- Desktop+browser test on the 4B (job 41f3f720, 2026-12-18): plan correct (Notepad step, then browser step, each
  with desktop tools). Failures found: the model invented ids (window_id=12345, session "browser_session_123") and
  the failure nudge showed "last error: None" because the tool put its reason in `content`. Fixes (general, no app
  knowledge): orchestration/grounding.py refuses a numeric id argument (pid/*_id/handle) that appears in no earlier
  result or the request, before the call, and says how to get the real one; failure reasons are read from
  `content` when `error` is empty. The planner no longer guesses needs from word lists: an unanswered needs
  judgement is asked once more, and if still unanswered nothing is added (the planning model's own tools stand).
  The job then asked the owner to approve installing Chromium (capability_install); the owner denied it.
  Why it asked: the browser step never opened a browser (it listed apps 5 times in a row, then read Notepad++ with
  an invented window id); the job leader then shopped for a new browser. Fixes: the desktop procedure says a web
  page is a window like any other (launch_app with urls opens it in the person's own browser, get_window_state
  reads it) and to use what is installed before asking to install; a back-to-back identical successful call gets
  "use the result you have". All word lists removed from the planner (_WEB/_SEND/_JOB/_SEARCH/_DATA/_REMIND/
  _NOTIFY_WORDS and the inline phrase lists): every tool decision comes from the model's needs judgement.
- Rerun (job 2e8e2ea3) showed three more shared-layer faults, fixed 2026-12-18:
  1. Supervisor on the 4B asked the owner before opening Notepad (the request itself). It now answers 7 focused
     yes/no questions (requested, needed_step, installs, sends, irreversible, outsiders, secrets) and the decision
     follows from them: installs/irreversible/outsiders/secrets -> owner; sending needs an explicit request; a
     missing answer -> owner. Live probe on the 4B: open/type/open-the-URL allowed; save, install, message an
     unnamed chat, close an app -> owner.
  2. fsguard: a request WITHDRAWN when a job was stopped was stored as the owner refusing "control the desktop",
     which then blocked desktop control in every job for 24 h, even after the owner approved the exact call.
     Now only a person's refusal is stored (Decision.by_person), the owner's approval of the exact call is checked
     before older refusals, and a desktop-control refusal holds for its own job only.
  3. A step whose every part was refused passed the check (it reported honestly) and was marked "succeeded".
     Now critic.refused_parts -> the step ends "blocked" with the reason, and is not retried.
- Run 3 (job 9a2df780): Notepad opened but nothing typed, yet the step showed "succeeded" and the job "success";
  the browser step used invented text ids (tab_12345/target_12345) and called browser_prepare without a pid.
  Fixes: a step the check could not confirm after its retries stays succeeded-with-output but is listed as
  unconfirmed, and the job outcome is "partial"; fan-out (map) steps carry their items' unconfirmed/refused flags
  up; grounding now also refuses text ids (tab_id, target_id) that no earlier result contains.
- Root cause of runs 1-4: the structured observe -> act -> verify loop (desktop_loop.py: 11 generic actions, the
  engine fills pid/window ids, confirms each action, a judge checks the screen) only ran for ONE-agent jobs. A
  planned job (Notepad step + browser step) fell back to the free-form tool loop with 15+ raw CUA tools, where the
  4B invents ids and loses sessions. Now every step that drives the screen uses the loop, judged on its own
  "specific responsibility" with the whole request as context; verified procedures are recorded per step.
  (agent-designer skill scored the requirement as supervisor + specialist: platform/judge supervises, one screen
  operator acts at a time with a small action set.)
- Run 5 (job b8415feb, structured loop): Notepad opened and the line was typed AND verified on the first try, but
  the 4B never said "done": it kept focusing, opening new Notepad tabs and typing again. Fix in the loop: after
  every action the platform CONFIRMED, the judge checks the step goal at once and the step finishes when it is
  met (the model then gets one turn to write the report, so answers such as a page heading are kept); typing text
  that was already confirmed is refused instead of repeated.
- Runs 6-7 were cancelled by the Overseer's duplicate_work playbook (merge_tasks kept an older identical job that a
  test script had started), but the job log said "cancelled by user / Workflow stopped by user". Trust fix: the
  stop reason is attributed honestly (engine.stop_reason: "stopped by the Overseer (merged into ...)" vs "stopped
  by user"), and the Overseer's reason is no longer overwritten when the job stops.
- Next target: the intent decision itself (89 s); give it a smaller/faster decision model or reuse the planner's
  understanding, measured on the same request.

## 14. Status 2026-12-22 (newest: start here)

### 14.1 Models
- **Model registry** (page Models; platform_settings["model_registry"]): any provider and model, adapters `openai` and
  `ollama`, one choice per role (main, plan, coding, decision, critic, vision, embedding). The key is given by the NAME of an env
  variable, never by value. Main model for every role, pictures too: `nvidia/nemotron-3.5-super-vl-120b-a12b` since 23 December (44 calls/minute, shared
  budget). Embeddings: small local llama.cpp server on 127.0.0.1:18082. Prompts, files read and memories used by a
  job therefore go to NVIDIA.
- Vision on NVIDIA answered 503 on their side: vision is optional, a failing vision model never fails a job.
- Speed measured from this PC: about 0.5 s for a short reply, 2.6 s with reasoning, 4.7 s for 400 tokens. Reply length and
  reasoning cost time, prompt length hardly does. One kept-open connection per event loop (saves about a third of a
  short call); shorter first retry.
- **Every agent that used a tool failed on NVIDIA at its next call** (HTTP 400, missing tool_call_id): no job completed
  since the switch. llamacpp.to_openai now always pairs results with calls (tests/test_tool_call_ids.py).

### 14.2 Desktop control rebuilt the way CUA is meant to be used (desktop_loop.py)
- Works in the background on one exact element (element_token) and uses the driver's read-back as proof; foreground only
  when the driver says background_unavailable. Page text comes from the accessibility tree, so no vision is needed.
- launch(): finds the window by comparing the window list before and after (the pid a launch returns is often wrong).
- The model may plan up to 5 actions per reply; the plan stops at the first step that does not work.
- The person's own windows (open before the job) are protected: may_change() asks the model for facts, code decides.
- The completion check: split() lists the request's parts once in the request's own words, _cover() makes sure no word is
  lost, judge() must cite a log line that worked (or a quote really on screen) for every part. Measured on 15 cases
  x 2: 29/30 right, no wrong "yes" (before: 11/16 with 4 wrong "yes").
- Notepad + browser job, direct run of the loop: 236 s -> 48-59 s, verified 3 of 3 after the last fixes.

### 14.3 Honest answers
- A direct answer never reports work that did not happen (decider._only_real_claims).
- Asked to look something up, the chat used to invent the answer and the link. New judgement needs_lookup: the chat
  searches, reads pages now, answers from them and cites only them; an answer with a link nobody opened triggers the
  same; nothing found -> a job, never a guess (tests/test_lookup_answers.py).

### 14.4 Self-improvement (memory, skills, code, model, evals)
- Memory: working (facts, episodes, lessons, profile). Skills: procedures and learned-* skills are written from jobs.
- **Replaced on 25 Dec 2026 by `overseer/playbook.py` (14.19):** a rewritten lesson is on trial for 3 jobs and is kept only when they do at least as well as with
  the version before (first version: as without a lesson), else taken back with its skill (learning.gate_lesson;
  shown under Overseer > intelligence). Procedures already had trusted/retired.
- Code: agents can propose tools (tool_create, owner approves); the platform does not rewrite its own source, on purpose.
- Model: not trained; a hosted model cannot be, and 4 GB GPU memory is too small for it here.
- No procedure is "trusted" yet: needs 3 successes of the same steps, and no job could finish since the switch.

### 14.5 Other fixes
- NUL characters in a scanned file stopped the Overseer's learning step every minute (db._without_nul; binaries are skipped).
- An empty model answer paused all 25 world-watch topics (derive_topics keeps them now); GDELT/Bluesky show "idle".

### 14.6 Harness checked end to end in the app (Dec 22, afternoon)
**Desktop and browser loop (desktop_loop.py, browser_loop.py)**
- Plans use a strict reply shape built from the action list (plan_schema). A step that failed twice in the same window is not run again.
- Finished work is protected: in windows this job wrote in, a step that would close, discard, save or send is refused unless the
  request asks for that (would_undo). Work that was done and checked is final: a reviewer cannot make it run twice.
- Completion check (judge): the request is cut into parts from its own words (_cut), every part has its own required answer slot
  (judge_schema). "Tell me" parts need words that answer them; an address, a robot check or the question itself is no answer.
  Switching to a window proves one part at most. Measured on 38 cases: false "done" 10 -> 0; 36 right, the 2 misses only cost another look.
- **Research no longer drives a browser.** The planner gives researchers open-a-page + read-it as a fallback; wants() took that for a
  browser job, so every research question went through a search engine's page and its robot check.
- A page a site puts in front of the one asked for (robot check, sign-in, consent) is a wall: the loop never acts on it, it uses
  `search` (new action = platform web_search) or another site. Recognised by the address asked for being carried inside the new one.

**Answers in the chat (llm/decider.py, llm/arithmetic.py)**
- A fact that changes over time is looked up even when the model or a memory "knows" it (_changes_over_time). Links in memories or in
  the assistant's earlier answers are no proof. One simple web fact is answered in the chat (wants = one_fact), anything more is a job.
- **Web answers are proven** (_from_page): every page is read on its own, in parallel; the model must first quote the passage that states
  the answer, code finds the quote in the page and refuses any figure that is in no quote. Not proven = a job, never a guess. The
  official page the model names is opened directly, so many facts need no search engine.
- **Search (web/service.py):** keyed engines first (Brave, Tavily, Exa: Web search page), else all free sources at once (own SearXNG in
  docker-compose, DuckDuckGo, Bing, Marginalia, Wikipedia by subject, Bing News feed), filtered for relevance. A source that refuses
  or hangs rests 15 minutes and is never worked around. No Google anywhere except in a real browser on request or, since 2026-12-25, when search finds nothing (owner's rule).
  Free sources alone are weak for broad research: one free API key is the real fix. web_fetch/web_crawl refuse internal addresses.
- Sums are calculated, not guessed: the model lists the formulas from the question alone (shown an answer it bends them to fit), the
  platform calculates (AST, plain arithmetic only), the answer is written with the exact results. 29 of 30 measured.

**Helpers and platform**
- Each MCP connection lives in its own task with time limits; a stuck desktop driver is restarted by the helper (desktop_host.py).
- No console windows flash up during jobs (quiet.py: CREATE_NO_WINDOW for every child process of the platform). 14 per job -> 0.
- Pop-ups: one at a time, gone after 2 seconds, the newest replaces the old one; the bell keeps them all. Open pages reload
  themselves after an update when hidden and idle (a page opened before this version needs one F5).

**Learning:** two runs of one job are the same procedure when the request is the same by meaning and the tools mostly the same
(learning.same_procedure); compared step for step every run was new and none ever became trusted.

### 14.7 The chat is the one way in (Dec 22, evening)
**chatcaps/ = what the chat can do besides answering and starting jobs.** chat.py only calls `understand()` and `run()`; each capability is its own
module and works without the chat. One model call states facts about the message (one exclusive question "what does the person get?"), code picks.
- `visuals.py` charts (bar, line, pie, scatter), networks, diagrams: interactive SVG drawn by static/viz.js, never a picture made by the model. Data:
  the message, an attached file, the last result, the platform's own activity, a connected database (`tables.py`, DuckDB; `Connected` = the database's own SQL).
  A second reading checks that the query measures what was asked before anything is shown. Comparisons in the text (highest, lowest, relation) are
  worked out by code (`engine.facts`, `scatter_text`, `network_text`): the model used to invent them from real numbers.
- `boards.py` change, rename or delete a board by talking; same board, new version, old one kept. Delete asks first. `understand.answered()` judges a
  yes separately and reads it twice: "no", "don't" and "what is on it?" had been taken as yes. 54 of 54.
- `agents.py` a permanent agent from a description, and work given to it by name. `images.py` the registry's image model; without one a labelled vector drawing.
- `toolmaker.py` a new tool: written, validated, shown with its code, then after a yes tried once in the sandbox; registered only when the trial works.
  Agents propose tools with `tool_create`, which now needs an `example` and passes the same trial after approval (approvals/manager.py).
- A wish to change records of a read-only database gets "I changed nothing", not a count.
**Databases:** Knowledge -> Databases connects PostgreSQL and MySQL (the connector existed, no page offered it). Read-only transaction, SELECT only, tables of the
schema only, address stored encrypted, errors never repeat the password, localhost means this computer.
**Calculation tools:** SQL `workspace_query` (table files and platform activity, no approval, read-only), Python `run_python`, JavaScript `run_javascript` (Node's
permission system: workspace folder only, no other programs). The planner prefers SQL for tables.
**Search:** Mwmbl added (open, non-profit index with a public API). DuckDuckGo answers this address with a robot check most of the time; that is respected, so SearXNG,
which mostly asked DuckDuckGo, is often empty. A long search without results tells the agent to ask with 2 or 3 words.
**Crawling:** a page made of many <article> cards was read only up to the first card; now all. Apache Nutch: web/nutch.py drives its REST server (field names from the
Nutch 1.20 source) when a server address is set on the Web search page; if it fails, the built-in crawler does it and says so. **Tested against a stand-in
server only**: the real image needs about 2 GB and drive C: has under 1 GB free.
**Overseer and jobs:** duplicate jobs are merged only when one result would serve both (`Brain.same_work`); a retry loop = the same error twice, not "attempt 2"
(jobs resumed after a restart were stopped); an unanswered permission is reported as unanswered, not as refused; an agent holding `web` is told to use it
instead of asking a person for `web_fetch`; the planner does not make up the names of things to research.

### 14.8 One meaning layer, lineage by job, and work that really goes on by itself (Dec 22, night)

**Data and boards**
- `knowledge/semantics.py`: one permanent dictionary and ontology for everything structured and semi-structured: files, JSON, and connected databases
  (source kind `connected`, dataset kind `db_table`; asked where they are, nothing copied). Per column: what it holds, what it is called, other words for it; per table: what
  one row is; links between tables checked against the values. Kept up by the core every hour (`meanings`). Names, mails and free text never go to the model as samples, only
  dates and values that repeat. The ontology had been empty: the first scan failed because the store file did not exist, and a failed source was never tried again.
- `apps/meaning.py`: before a board is made or changed, each thing asked for is looked up in that dictionary. What the data does not hold is asked about with the nearest column
  ("Shop orders has no country. The nearest it has is city") and the answer is learned as a word for that column. "Leave it out" means no widget and nothing in its place.
  Right about 9 of 10 times on two schemas. A period named month but cut by day is refused by the generator and repaired.
- Boards show their real source: `GET /apps/{id}/sources`, `static/board_sources.js` (database, file, API or web, columns used, SQL). "Data & agent lineage" is gone from there.
- Lineage (`api/routes/lineage_dashboard.py`, `jobs/live.py`, `static/lineage_dash.*`): grouped by job with its state (running, watching, scheduled, waiting for you, queued,
  paused), only what is active, shared agents linked. Every number is counted from the database.

**Why it felt as if nothing happened: found and fixed at the root**
- *Half of the finished jobs had no answer* (9 of 18 on Dec 22). A last call without tools, after a history full of tool calls, makes this model write one more call; the
  server drops it and the reply is empty. `llm/llamacpp.py _told`: a call that offers no tools carries earlier calls and results as plain text (0 of 4 -> 4 of 4).
- *Every investigation stopped after 5 steps.* An agent now goes on while it learns something new, is asked every `MAX_TOOL_ROUNDS` steps whether it has enough, ends after as
  many steps without anything new, and never goes past `MAX_TOOL_ROUNDS_TOTAL` (20).
- *A job in which nobody answered was called completed.* It has failed, and gets a second look.
- *Findings written as prose were lost.* `delegation.read_reports` reads them.
- *One unanswered question stopped all thinking* (a job waiting for a person counted as using the model), and the core stood in line behind news, findings and briefings. It has its own
  line now (`brain.think_forever`).
- *Read-only jobs asked for permission to write.* They are refused at once and told that their answer is the report.
- *News started jobs for anything* (21 research jobs and 20 messages in two hours, from chatter). `overseer/significance.py`: an item goes on only when it touches something the
  person really does, named in the words of what is known; the pair is judged once more by itself. 0 of 32 noise items passed, the relevant release always did. One job at most per news finding.
- *204 false problems in the person's files*: the helper lacked openpyxl and Pillow. A missing reader is not a fault of the file; the helper installs both.
- *Self-learning failed* when one round had two lessons of one kind (duplicate skill name rolled the whole step back).
- *The profile learned nonsense* (their name became "Shop earnings", from a board's name). Each note must quote the message, be about the writer, be lasting, and pass a second look
  by itself: 9 of 10 test messages right.
- *Weekly jobs ran a day late*: the library counts Monday as 0, everybody else as 1; even "weekdays" (1-5) ran Tuesday to Saturday. Every cron text is now read by
  `scheduling/cron.py`.
- *A key found in a source file was stored word for word* as evidence. `cognition/scrub.py` now knows any name ending in key, token or secret with a random-looking value;
  findings and every memory pass through it. Tool results still reach the model unscrubbed (see Open).
- *A third of the independent checks were lost* (15 of 49 in 12 hours): the critic's JSON was cut off by its token budget and the job counted as unchecked. The shared
  client asks once more with room to finish (`llm/ollama.py`), for every caller.
- *Agents saw half of what they read*: every tool result was cut at 6,000 characters and every conversation at 57,000, limits of the small local model. Both now follow the
  model the call goes to (`llm/context.py window`, `result_chars`), and a cut says how to read on.
- *"Read this file" was answered from the tables* ("no record of Users, Downloads"): when the facts are in files or on the web and the analysis finds nothing, an agent looks
  (`Request.elsewhere`).
- *"Job started" without a job*: the platform's own notice was remembered as something the assistant had said and came back as an answer. Notices no longer enter history
  or memory (`chat.py _said`), and a request about a file on the computer is never answered without opening it.
- *Neither reviewer reviewed*: the critic passed everything (also a report with four of five answers cut out), the "refine" reviewer rejected 14 of 14 works because it was
  never shown the evidence, so right answers took three rounds and came out marked as doubtful. `orchestration/proof.py`: the model only finds and copies (where is each asked
  thing in the report, what does the evidence say about this line), code concludes. 5 of 6 broken reports caught, the right one never accused. Not caught: a wrong name without a
  number ("waits for db" instead of "guardian").
- An empty "Partial result - these steps did not complete:" now says what is not confirmed instead.
- *The ethics gate refused ordinary requests* (reading the owner's own file, "which of my agents may delete files?"). A refusal now gets a second look that has to say who is
  harmed; only "nobody" lifts it. 12 of 12 harmful requests stay refused; of 4 false refusals 3 are lifted ("summarise my mails" is not).
- A wrong path is answered with where the thing is (`local_files.not_there`), so an agent no longer reports a folder as missing.

**Also new**: `jobs/second_look.py` (a failed job is looked at once: wait, another way, or the person), files of any size read in parts (`offset`, `contains`), short job
numbers, `cognition/explorer.py` (looks into things on its own from open files, work, requests and news; outside the machine only questions without private names; "Useful" twice
offers a permanent agent), `cognition/vitals.py` (notices when a part of itself went silent), `jobs/updates.py` (says where long jobs are), `chatcaps/preferences.py` (one
question before long or ongoing work with an open choice; 10 to 11 of 13).

### 14.9 Exploring and self-improvement, watched for a whole round (Dec 22, late)

Both had been built and tested, and neither had ever finished a round by itself. What stopped them, all at the shared layer:

- *The self-improvement job could not see the platform.* `job_status` wanted a job number, so the agent invented one and reported on its own run ("1 active job").
  Without a number it now returns the counted record (`jobs/service.overview`): jobs by outcome, causes grouped and sorted in code (the small model called a cause with one
  case "the biggest"), the owner's refusals apart, the tools that failed in the most jobs with their last error. The job's text follows the platform unless the owner edited it
  (`self_improve._EARLIER` holds fingerprints of older texts).
- *It waited for approval to send the owner their own report.* `notify` reaches only the owner's screen: granted when asked for (`tool_requests.TO_OWNER`), limited to 3 messages
  per job and 12 per hour from all agents.
- *One web search in three came back empty*, mostly ten keywords no page has together. `web_search` asks again with fewer words (two thirds, then three), sorts by the original words and
  says that it searched more broadly. 16 of 16 failed searches found something; a model rewrite managed 15. In the next run 15 of 15 searches worked.
- *The profile held pieces of requests* ("which ports are open"), and the profile goes into every job: the improvement job researched Docker security, a subject of another chat.
  `extract_profile` first copies what is being asked for; whatever lies in there is no fact about the person. 25 such entries, all from test questions, were removed.
- *Nothing stopped an agent that circles while every call succeeds* (13 searches in a row). `engine._circling`: after three alike searches one that brings no new word is answered with the
  task, word for word.
- *The explorer asked things no stranger can answer* ("the platform's rate limit"). It now first describes what the person does in general words and asks from that, short, about named public
  things; up to three sets per round, an empty round again after an hour. The privacy check stays strict: it stops 18 of 18 labelled private questions and half of 12 public ones; four
  milder wordings let private ones out and were dropped.
- *Its question waited behind 85 others* that share 8 starts a day: exploring has its own number per day. One investigation per project now looks at all new dependencies (49 single ones
  were waiting). Only news that touched the person's work counts as a signal, and the platform's own upkeep does not.
- *Six model calls an hour* was the limit for one graphics card; with a provider it is one minute's worth of calls per hour (`Kernel._share`).
- *Findings said "[1]" instead of an address.* `delegation.with_source` looks in the kept tool results for the page that names the subject; a finding without a page that was really read is
  shown, but never as urgent. The reviewer's own technical errors no longer appear as text: the core took one for a syntax error in the owner's code.
- The critic's reply had 600 tokens and was cut off on long goals: 1600, with short evidence.

### 14.10 Steps that follow progress, reports that are really sent, less code (Dec 22, night)

The first proposal of the self-improvement job (4 of 15 failures were the step limit or stalled replies), and what its own run got wrong.

- *The desktop and browser loop had a fixed end of 24 steps.* Now every 24 steps (`STAGE_STEPS`) the parts of the request are counted by the same check that decides "done": more of them
  proven than last time = 24 more, none = stop and say which are open. 96 is the end in any case. Parts that only forbid something ("do not save") are not progress. An early "done" no
  longer counts towards the limit of three when more was finished since the last one.
- *The self-improvement job did not send its report, and the critic passed it*: "the entire answer is structured as a report". `proof.not_carried_out`: the model says for each step of the
  request whether it is wanted and of which kind (find out, tell, deliver, change), names the closest call by its label, and says what kind of call that was without seeing the step; code
  compares the two and knows which calls failed. Asked "was that it?" it said yes to a web search as a sent report. 24 of 25 labelled cases, no false alarm; in 24 real finished jobs it
  flagged the two that had not sent their report and nothing else. Costs one model call per reviewed answer, two or three more when a step sends or changes something.
- *An ability nobody called:* `repo.narrate` (purpose, architecture, risks of a project) had its place in the context and no caller. It runs with the consolidation, two projects a round,
  the latest changed first.
- *Less code, same abilities:* `timeutil.py` replaces 18 copies of `_aware`, 14 of `_now`, 4 of `_env` in 27 files. The Guardian and `fsguard.py` keep their own: they stand alone on
  purpose. Twelve pieces of code that nothing called are gone, among them a learner with fixed word patterns that the model based one had replaced.

- *Watched live, the job then sent yesterday's numbers as today's, three times.* It had called `job_status` with the word "None", got an error, and copied the counts from the PREVIOUS RUN
  text in its own request. Now: "None"/"null" in an optional field is no value, for every tool (`gateway._without_blanks`); the error names the way out; a line with a number of an earlier
  run (from the previous run's text or from the agent's memory) for which this run looked up another number, or none, holds back a message or file once and fails the review
  (`proof.outdated`, code only); the same message goes out once per job, a corrected one again; the reviewer's evidence is shortened evenly instead of losing the last calls.
- *Second live run:* it then invented a reminder as proof of sending. The bell shows every finished job anyway, so the job no longer sends anything: its answer is the report. Third
  run: today's numbers, three improvements, delivered. Last run: the check caught an old "52 failures" and the agent put 59, the real number. It also asked to write a file, which at
  03:30 would have waited for the morning: the job is read-only now (`service.reads_only`), such a call is refused without asking anybody.
- *The reviewer:* it does not get the previous run's text any more (it took those numbers for facts), checks the last version too (its note used to be about the draft before), and an
  omission counts when it is found twice: 0 of 8 false alarms on a whole report, 7 of 8 found on one with the improvements cut out.
- *"Still working on" came four times in four minutes* after the platform had been down: `updates.tell` counted updates instead of looking when the last one was.
- *The tidying of memory (`consolidation`) had never run on this computer.* It waited for 30 minutes without a file being written; programs write 16,000 a day. It now runs when the person
  is away or when it is twice overdue. Its first dry run on real data (rolled back) decided what may run: the local meaning index (0 of 82,380 entities had one), same-name merges, working
  hours, project descriptions: yes. Facts written by the model from chats: off (`COGNITION_EXTRACT_FACTS`), it noted requests as facts about the owner and made ports up. Merging
  by meaning: removed, every pair it found was wrong (psycopg/psycopg2). Old conversations with other AI tools and pictures are read only by a model on this computer.

### 14.11 Trust put to the test, and lessons only from real failures (Dec 23)

Looked at as an attacker would, and measured on the real record of this computer:

- **Prompt injection (`taint.py`).** It counted 2 tools as outside content; the newer `web`, `web_crawl`, `wikipedia_search` and reading Telegram were free. What a job had read was kept in
  the memory of one process (a restart forgot it), sub-jobs did not know it, and the goal an agent wrote for a sub-job, or the last run's report, counted as the owner naming a destination.
  Now it is taken from the job's record for the whole family of jobs, and only the owner's own words name a destination (whole, not `bob@x.co` inside `bob@x.com`).
- **A web address must not carry data out** (`taint.carries_out`): `https://evil/?d=<notes>` was a plain read. After outside content was read, an address holding something identifying from the
  owner's data (mail, number, key, three words in a row) or a long coded text no page showed is refused at once, nobody is asked. On the record: 0 of 53 calls with an address refused; 4 of
  72 risky calls would ask. Limit: it compares with the stored start of each result (1200 characters), and does not see data that was reworded or cut into pieces.
- **Learned skills** repeated a step that sends or deletes without asking; they stop before it now and the agent makes the call itself, where the question is put.
- **Websites against the app** (`security.OwnPageOnly`): it answered under any name (`Host: evil.example` gave 200, so a website could read everything through the owner's browser) and took
  approvals sent from any page. Now only its own page, an IP address, localhost or `ALLOWED_HOSTS`. The computer helper, the host sensors and the model gateway listen on this computer only.
- **Lessons** were drawn from every failed job: 19 of 34 had been stopped by the owner, the overseer, a restart or an unreachable model server, and "the owner refused" became "check the
  permission and try again". Such a job teaches nothing and counts for nothing now (`learning.taught_nothing`). A kept lesson was kept for ever; it is withdrawn when it goes with more
  failures than successes. 8 of the 14 stored lessons came from such jobs; 7 were withdrawn (text kept under `gate.rejected`), one had helped 8 of 8 jobs and stays.
- **Answers from looking things up** (seen live: "template strings use `$name`", which stood on no page, and the reviewer passed it). `web_fetch`/`web` always gave the start of a long page only,
  and an agent could not read on; now `start` reads on, `find` gives the parts about some words, and the result says that it is a part. `proof.unseen` (code only) finds web addresses and names
  in code marks that nothing showed: sent back once, and what still stands is marked "from the model's memory" under the answer. The same question asked again: the agent read on by itself
  and all three changes were right.
- **Quick web answers, measured by whether they are right** (13 questions with a known page, 4 tries each): of 32 where the page holds the answer 16 were right and 3 wrong; now 28 right and none
  wrong, and all 20 where it does not are refused. What was lost: only the first 20,000 characters of a page were looked at and 5,000 shown to the model (now the parts about the question
  from the whole page, as much as the model can take); a quote with one other word was refused (`decider._quoted`); a number in the heading beside the quote counted as made up; "the page does not
  say" was given as the answer (`answer_gives`: now a job takes over). Measure right answers, not accepted ones: a first version accepted more and was wrong more often.
  Three finders of the right passage are one now (`web/service.relevant`).
- **Jobs that read long pages** (a comparison of two release notes: over 8 minutes and not finished; now 88 seconds, passed at the first review). The reviewer saw the start of each result only
  and sent a right answer back three times ("no result confirms this"): `critic.evidence(about=answer)` adds the passages that speak about the answer. One page was fetched 25 times under
  25 `#section` addresses: a section address starts at its section now, and a long result that came before is called nothing new (`engine._same_result`; the third time the agent hears its
  task instead). `proof.left_out` took the whole request for a missing part. What the small model calls "most important" stays a matter of taste.
- **A finding belongs to the page it is credited to** (one of the six findings above stood on the page of the other version): `proof.other_page` compares the names in code marks under one heading with the
  page named there. On that real answer it names exactly the wrong one; sent back once, then marked "Credited to the wrong page". It sees code names only, not reworded claims. `unseen` no longer
  counts what the agent typed itself (a search for a name does not show that the name exists), and knows the names of its own tools.
  When the addresses stand at the top only, the number in the heading (a version, a year) says which page is meant: checked against the two real pages, it names all four wrong names in two real
  answers and nothing else.
- **A job that lacks a connection goes on by itself** (`planning.service.resume_waiting`, every 30 s; seen live: the helper on the computer was back 16 s after the job was refused, the job stood still for
  good). It is planned anew as the same job, with the same checks and permissions; at most three times, within 24 hours, never when it was stopped. Reading pages no longer counts as needing a browser when
  the web tools are there; filling in, logging in and looking at the screen do.
- **No question that leads nowhere** (seen live: asked three times about one report, and the approved write failed with "File exists"): `fsguard.nothing_to_ask` answers a write of the same text ("already
  saved") and one onto another text without `overwrite` at once; with `overwrite` the owner is asked as before, and then it works. `document_write` with `overwrite` used to delete the old file
  without a copy; undo covers it now. `tools.gateway.what_is_written` is the one place that knows path and text (tool, protection, undo).
- **A step is judged by its own part**, the last one by the whole request (a step that read version 17 was sent back for leaving out 18); the same rule as in the desktop loop. `find` says which words
  are nowhere on the page, and the same result under other arguments is no step ahead any more (21 searches for one word).
- **Many agents at once, measured** (`scripts/measure_scale.py`: a database of its own, a model with fixed answers, so only the platform is measured). Every waiting agent held a database connection;
  12 at once used 13 of 15, 30 at once stopped the whole process for good (the next agent waits for a connection and blocks those that would give theirs back). `db.released(work, db)` is the one
  rule: whenever the work waits, its connection goes back, unless something is unsaved or locked (agents, jobs, the chat, planning). Now 2 to 3 connections, also with 200 at once. One job with 1,000
  agents: 1,000 of 1,000 results right, 226 MB more memory, 133 s; planning them 7 s instead of 188 (skill triggers were matched by pattern against every text; the question "was this stopped?"
  loaded the whole plan five times per agent). What limits real jobs is the model: 44 calls a minute, about 6 calls per agent, so 1,000 agents need over two hours. Not measured: thousands with
  real tools, several workers.
- **An answer names the place where the file really is** (`proof.real_places`): a folder written from memory pointed to an older file of the same name.
- **What was saved is checked like the answer** (seen live: the answer was put right, the file kept a module that does not exist). `proof.saved_texts` gives every text an agent saved; names and
  addresses in it that nothing showed send the agent back, and the file has to be written again (`owed` in `critic.review`), not only the answer. When the person says no to the new text, that is
  told with the answer and not asked again. Limit: only names in code marks and addresses; a plain wrong sentence in a file is not found.
- **A note about a saved file no longer hides the saving:** the check took the agent's own memory note for the closest call and reported the file as never saved (6 of 6 replays of a real job, now
  0 of 6; 21 of 21 cases right). It looks once more without the calls that left nothing.
- **`web` tells that it can look for words on a page** (`find`, `start`): it could, its description did not say so, and an agent leafed through one page 15 times.
- **A restart costs a job nothing** (`worker.stop`, `_hand_back`; seen live: a job cut off by a rebuild lay for 4 min 17 s and lost one of its three tries, so a job of several days would have failed for
  good at the third restart). On SIGTERM the worker takes no new job, stops its agents and puts its jobs back in line at once with their try; agents that were done stay done. After a crash the lease
  still has to run out, and tries are counted afresh when the job finished a step since it was taken.
- **An agent that is cut off goes on with the very call it was at** (`orchestration/working_state.py`, table `agent_working_states`). Handing the job back was not enough (seen live): the agent began
  its step anew, wrote the report in other words and asked again although the person had said yes; it could have sent a mail twice. The talk, the results and the open calls are kept before every
  model call and every tool call. A call that only reads is made again; one that waited for the person too; one that changes something and was running is not: the agent is told that the outcome is
  unknown and looks first. Costs 7 ms of computing per agent. Rows go with the step. The desktop and browser loops do the same (below).
  Checked live on 23 Dec: worker restarted while a question was open and answered meanwhile: asked once, 1 result kept, went on with that call. The same job had lain for 5 hours before
  (all containers off) and came back by itself.
- **The first unattended night run took solved problems for today's** (23 Dec; due 03:30 UTC, made up for 14 s after the platform came back). `job_status` told a total and the last error of a
  tool, so one missing permission passed for the reason of 65 failed searches; 54 were empty searches, mended 9 hours before. All three proposals were about things that had stopped. Now
  `jobs/service.overview` counts each cause by itself, says when it was last seen and how often it went well since, and puts apart what stopped (`_stopped`: not coming back would be luck in less
  than one case in twenty) and what a rule of the platform held back (`not_run`, `blocked_by`, `grounding`: a protection that worked). The night job may say that nothing that matters still happens.
  Said as numbers with examples, the small model read "none of 69 jobs since" and proposed to mend it all the same; so solved things are one line each and leave `failed_jobs`. Asked six times with
  the real record it then named the wrong output folder in five, a fault that was really there (next point), and nothing that was solved. It still likes to put a single failure first.
- **".../Agentoodle/outputs/x.md" is ".../Agentoodle/x.md"** (`gateway._map_computer_path`): the agents know that folder as `outputs`, wrote both, and got files in `outputs/outputs` or "no such file".
  A file that really is in such a folder is still found.
- **Code on a web page is read as it was written** (`web.service._text`): each colour in a code block is a tag, and a blank for each made `max [ T ]( args` of `max[T](args`, without indentation.
  The checker then called a right quote made up, and the agent read 17 more pieces of the page. `proof._stands` also takes code with other blanks for the same code, and finds `[T]` in `max[T](x)`.
- **The checker looks up the rest of a page itself** (`proof.rest_of_pages`, `web.whole_page`) before it sends an agent back for a name: one page load in code for up to 17 model calls. Only when
  something is in doubt and only pages the agent opened, under the same rules (robots.txt, no inside addresses). A wrong folder in an answer is put right before the check, and a saved text that turns
  out right is not asked for again.
- **Questions to the person** (`hitl.request_and_wait`): the same question is not asked twice in one job: an open one is taken over after a restart, an answer nobody was there to take is used, a no
  stays a no; a yes counts for one call. At most 5 open per job and 15 in all (`OPEN_QUESTIONS_PER_JOB`, `OPEN_QUESTIONS`); others wait for their turn and hold no connection. After each question in
  a row that nobody answered, the next waits half as long (30 min down to 2), so a night is not spent on them. Open questions of a job that ended go; a proposed tool stays to be decided.
- **Tried and dropped:** asking the model to sort the parts of a request into "to give", "background" and "way to work" gave more false alarms (2 instead of 1 of 16 real reports) and found fewer cut-off
  reports (4 instead of 5).
- **Simpler:** 16 copies of small helpers (time, number settings, vector comparison, addresses) are one each now, 75 unused imports are gone; the same 83 tables and 403 routes as before. The Guardian and
  the file protection keep their own copies on purpose.
- Already right when looked at: the same message is not sent twice and messages per job are limited; the request stays at the top of a long conversation when it is shortened.
- **Commands that only read are proved to, not guessed** (`fsguard.command_effects`). The old word lists let through `dir & python x.py`, `echo $(...)`, `env python x.py`, `sort -o`, `git diff --output`,
  `rg --pre` and more without a question. Now a command is free only when every piece is a known reading program with options known to be harmless; anything else asks. `tests/test_terminal_reads.py`
  holds the table of both kinds; a new reading program goes into `READ_ONLY_CMDS` with the pattern of its harmless options.
- **Reading one file through the terminal asks nobody:** `type "C:/a/r.md"` is done by `workspace_read` when the agent holds it (`fsguard.file_it_reads`, `engine._read_instead`), under that tool's
  folder rules. 4 of 6 terminal questions in a week were only this.
- **The Overview counts all jobs** (`api/routes/ops.py: _job_numbers`). The browser used to count the 20 newest jobs it was sent: 20 jobs in 24 h instead of 113, 20 in 7 days instead of 141. Now
  days, outcomes, success rate and typical (median) job time all come from one set: jobs begun in the last 7 days, in the reader's time zone (`?tz=`). Cancelled jobs are neither success nor failure.
  "Avg. latency per job" was the time of one model answer; it is named so now. Invented progress bars are gone. Active jobs are listed however old they are, with "waiting for your answer".
  Live activity shows the newest events first (it showed the oldest). Disk is the drive the files are saved on. An agent instance counts as working only while its job does.
- **One odd record no longer empties the Decisions tab:** a model wrote its options as one sentence (`d.options.map is not a function`). `OverseerDecision` keeps options as a list and reads older
  rows with `considered`; "80%" or "high" as confidence no longer costs the decision (`brain._share`).
- **Passwords and keys stay on this computer** (`llm/veil.py`). Before a call to a model provider elsewhere, `Veil.hide` puts a word like `SECRET_...` in the place of each credential (settings files, JSON,
  YAML, "my password is ...", bearer headers, addresses with a password, private keys, password columns of tables, the platform's own keys); `Veil.show` puts the real value back into the reply, so an
  agent that writes a settings file writes the real one. Wired in one place, `OllamaClient._chat_once`; texts for a remote embedding model are hidden for good (`one_way`). A model on this computer
  gets the text as it is. `taint.py`: a web address never carries a known credential to a site the owner did not name, and a mail or call that would asks first. 181,000 characters: 0.13 s, then
  0.003 s. Limits: a password in plain prose without a word that says so, and pictures, are not recognised. Patterns, no model: a new form goes into `veil.py` and the table in `tests/test_veil.py`.
- **Every widget of an AI Board has an id of its own** (`generator.own_ids`). A model gave eight widgets the same id, and removing one removed all. Boards from before are put right at the start
  (`service.repair_board_ids`); a figure that is on the board already is not added again.
- **Many agents starting together leave the process answering** (`turns.py`). The real cause was hidden by the empty test database: on the owner's data every agent looked up what is known about its
  job (`_world_context`), 5 to 10 s each, on the event loop, the same for all agents of a job. Now: `once` (one lookup per job), `off_loop` (beside the loop, two helpers, sessions of their own) and
  `fair` (agents share 50 ms per round of the loop). Whoever wraps an agent in a new task must wrap it in `fair` too, or it escapes (`_run_with_deadline` did). The searches are cheaper: a stored
  vector is read once per process (`embeddings.likeness`) and only needed columns are loaded. Job lookup 5 s -> about 1, memories 400 ms -> 170, results the same in 24 of 24 comparisons.
  200 agents at once: longest standstill 9.7 s -> 0.6 (`scripts/measure_scale.py 200 200`), 200 of 200 right. Creating them pauses between two agents (`materialize_in_turns`).
- **A code example nobody showed and nobody ran is noticed** (`proof.unshown_code`): in an answer made from outside pages, a code block of which less than half the lines stand on a page read or in
  code that ran well goes back once; if it stays, a note under the answer names it. Saving a text proves nothing about it. It does not judge whether code is right, only where it comes from.
- **Desktop and browser jobs go on after a restart** (`DesktopLoop.state`/`restore`, kept in `agent_working_states` before every step). What was done, seen, typed and which windows are whose is kept; the
  screen is looked at anew. The step that was running is told to the model ("look first whether it took effect"), never repeated by code. The browser opens its page again and says that fields filled
  in but not sent are empty.

### 14.12 Decided by the model, not by word lists; collecting from the web; agents that pass work on (2026-12-23)
Asked for by the owner: a daily job assistant, built once by one prompt and once by hand as a workflow, and "no hard-coding in the entire platform".
- **One way to ask (`llm/judge.py`).** `ask` (facts about a text as JSON), `which` (sort many texts into kinds described in words, many in one call, answers kept). None = no answer; then the caller does the
  careful thing and never guesses by words. What the small model is good at: single true/false facts, copied words, picking numbers from a list. Bad at: one label out of seven, bare yes/no. So: let it
  state facts, let code choose the route from them and check copied words against the text.
- **Word lists that are gone:** routing of a chat message (the emergency word rules: without a model the chat now says so with HTTP 503 and starts nothing), automation and board requests, "remember this", time and product
  questions (`llm/facts.py`), what an Overseer message wants and its plans with dates (`overseer/chat.py` `_FACTS`, `overseer/plans.py` `read`), "it says it did it" (`critic._claims_done`), refusals in answers, saved
  workflows, capabilities by keyword, news words, splitting data questions, which table a question needs and which names it holds (`knowledge/planner.py` `read`), dashboards from a request, what a
  column is (`semantics.py` "is"; the lexicon in `ontology.py` is gone), skills by trigger words, and in the vault: how long a fact stays true, names worth following, places, causes (`vault/labels.py`, judged once and
  kept encrypted, only for facts the owner lets the Overseer analyse).
- **Lists kept on purpose:** safety and privacy rules (secrets, risky tools, protected files): they must not depend on a model's mood. Technical facts (file types, date formats, abbreviations in column names, service addresses).
  Starting settings that can be changed in the interface (the default news feeds).
- **`web_collect` (`web/collect.py`)**: many single things of one kind from the open web (jobs, offers, events, papers). No site is named anywhere. Search (`service.newer_pages`, paced: 3 s between searches, 180 s rest
  after a refusal) -> the model says which results to open first (`_promising`) -> a list: the model picks the links to single things; `rel=next` or the pager link the model picks is followed while a list delivers
  (4 pages at most); without a next page it is scrolled in the connected browser (`research.browser_html`, 4 lists) -> each single page is read for schema.org data, date and place -> code decides on the
  date, the model on fit ("is", "place", then the verdict). Lists that delivered are remembered per kind (`web/good_lists.py`) and forgotten after 4 empty visits. Pages that need a click come
  back as `for_the_browser`; the agent holds browser_navigate, snapshot and click for them, never typing or forms. robots.txt is respected; a refusal ends the visit. Live: 13 fresh fitting
  jobs in India in 118 s from 220 pages.
- **Agents pass work on (`planning/wiring.py`, `orchestration/handoff.py`)**: who needs whose result, "for each ..." (one run of an agent per item, at most as many as the plan allows), files one agent makes reach the next one.
  `document_write` (`tools/documents.py`) writes a PDF or Word file from text. The planner's `also_now` starts a first run next to a schedule.
- **Nothing found gets lost (`handoff.give`)**: what a step's tools found and its answer does not mention goes to the next step too, marked "ALSO FOUND". Seen live: a collector found 7 fresh jobs and wrote down 2.
  Once another step has chosen among the entries, what it left out stays out.
- **Each to its own step (`tool_requests.later_step`)**: an agent that asks for a tool to do the work of a step after it is told so, and no person is asked. In doubt the person decides, as before.
  An agent that asked for a tool and did not get it cannot build or install one of its own to the same end (`engine.py` `not_given`; seen live).
- **A document is read before it is saved and before the owner is asked (`orchestration/draft.py`)**. Seen live: two resumes with "Match Score: 78/100" in them, a skill taken from the job ad, and one without telephone and mail.
  Code finds the text a document is made of (the one at least 60% of its lines come from) and which words of the other lines are new; only those few lines go to the model (two looks, then the kind of the
  line), and missing ways to reach somebody are checked word for word. Sent back twice at most (`draft.sent_back`), then the owner is told in the permission question what is still wrong.
  A document drawn from many sources is not measured this way. What did not work with the small model: "point at the wrong lines" (it always finds some), "which text is the source".
  Known gaps: a cover letter's "I apply for ..." may be doubted, and a well reworded extra claim ("regulatory compliance") is missed about every second time.
- **Wider searches (`collect._searches`)**: 5 searches in other words are added to the agent's own, 7 at most.
- **Free use means free use (owner's decision of 2026-12-23: "only suspicious things are blocked by the overseer, then report to me").** The mode "Free use, supervised" was on, but `fsguard.py` never looked at it: in one week
  it asked 23 times about writing a file and 17 times about the desktop. Now, in that mode:
  - creating and changing files is done and recorded (`FsDecision`, Access > Folders > recent); before a file on the computer is written over or added to, the computer tool copies it to `~/.agentoodle-undo/<day>/`
    (no copy possible -> the owner is asked). Reading the web needs no question either, also when an agent asks for such a tool in the middle of a job (`READS_WEB`).
  - the desktop, scripts in the sandbox, and writing where a file starts something or holds settings (`free_to_write`: system folders, dot folders, startable files, network shares) are judged by the supervisor
    (`hitl/supervisor.judged`, a no is asked twice). Fine -> done. Suspicious -> blocked, reported as a notification (`supervisor.blocked`), and the job goes on without it. Nobody could judge -> the owner is asked.
  - still asked, because the signed constitution keeps it for the owner (class C): sending, publishing, deleting, installing, commands on this computer; also moving files, and more rights for an agent. To change
    that, the owner edits and signs the constitution. After reading untrusted pages, anything aimed at somebody the owner did not name is still asked.
- **Apps connect with one click (2026-12-23).** Integrations > Connect opens the app's OWN sign-in page; the person allows access there and the app is connected.
  - `integrations/signin.py` knows no app: the app's MCP address says where its sign-in is (RFC 9728 / 8414), most let Agentoodle register itself (RFC 7591), always PKCE and a one-time state, callback
    `/api/v1/signin/callback` on localhost only. Google and GitHub do not allow that: the owner makes a key there once (Google: "personal mode", desktop client, own account only), after that every app of
    that maker is one click. Tokens are encrypted in `integration_credentials`, the makers' keys in the platform setting `signin_keys`. Renewal holds a row lock, because API and worker share one sign-in.
  - The owner's keys can be deleted (2026-12-23): "Delete saved key" on the app's card, and the list "Saved sign-in keys" on top of Apps (`GET /signin/keys`, `DELETE /signin/key?issuer=`, audited, the secret
    is never shown). Connect then asks for a new key. An account that is already connected keeps the key it was connected with. A key works only for the Google account that made it
    (`client_user_mismatch`), so Google always shows its account choice and the card offers "Use another key".
- **Tests never reach the developer's own Ollama (2026-12-23).** The start-up search for an Ollama used the default addresses and pulled a model of gigabytes; `tests/conftest.py` pins the addresses and turns pulling off.
  - `integrations/platform/apps.py`: each account gets a namespace (`google_gmail_001`), which is also the name of its tool server and of its memory. What is new is copied every 15 minutes, one page, with a
    tool the app itself calls read-only, never the past; failures double the pause up to 6 hours. The model picks the tool and the fields once (it sees field names, never contents). Extraction into the
    knowledge graph always runs (owner, 2026-12-23: "it should be default behaviour, no ticks"); it sends sender, title and preview to the configured model, which the page says. "Pause" stops everything for an app.
    Before that the model sorts each entry (`_WORTH_KEEPING`): adverts, digests and deceptions never become knowledge (a fake "your account is locked" had). Both ends of a fact must stand in the entry; the sender is
    linked by code. A due date is only told when it stands in the entry ("by Friday" had become a Saturday's date).
  - **Every connected app, not only those with a sign-in** (`apps.adopt`, called on install and by the worker): an app connected with the owner's key (Slack, Microsoft 365, Discord, own MCP servers) gets the same
    connection, sync, memory, knowledge graph and watcher. Before, only its tools were there for agents. `is_app` = `url` or `plugin` in the connection's config; "account" in its server config makes changing tools ask first.
    How an app is read (`apps.learn`, way 3) knows no app: per tool the model names what ONE entry is, then what kind of thing that is (`_ENTRY`, `_THINGS`; facts of several tools at once were mixed up: a calendar was
    read by its list of calendars). Ids are never thought up: they come from another list (`_source`, servers -> channels -> messages, 10 places a look, then the next 10) and code tries which field the app accepts.
    Times are kept as a distance from today (`$day`). Up to 4 lists of one app are read (`more`: mail, calendar, files). An empty app is looked at again after 6 h, an unreadable one after 7 days. An appointment that
    was moved counts as new. Checked with the real model on the real tool lists of nine Google apps and our Discord and Microsoft 365 adapters with made-up answers: calendar, chat, tasks, drive, Discord and 365 are read;
    Docs, Sheets, Slides and Contacts have no list of what is new (their changes show in Drive). Tools that do not declare themselves read-only are never called by the sync.
    Such apps show their stored entries on their card, like Gmail. The remaining "Ollama" words in the job log and in error messages now say "the model".
  - **Reading is no missing part** (`proof.not_only_read`): the checker sent an agent back because its answer "leaves out: Reads the user's resume PDF"; the resume was read five times over nine minutes. A part that asks
    only for reading something is done when a successful call opened it AND the model says it is finished once read. Asked alone, six wordings of the question were each wrong for some parts.
  - **What an earlier job found is not what this one found** (`work_graph.jobs_of`, `where_from`, `proof.from_earlier`). The job assistant collected ten real jobs, and its shortlister then took two jobs and resumes of an
    earlier run from the common memory and reported them as today's, with paths of files that do not exist; the checker passed it. Now earlier runs of the same request are not handed to a run as memory, every hit of
    `work_memory_search` says "this job" or from which earlier one it is (its own first), and links or files that only an earlier job had are sent back, in answers and before a document is saved, unless the request
    asks for the past (`wants_earlier`, the model's word). A named file that no call of the job made or read is asked about once.
  - **A saved step keeps its entries** (`handoff.kept`). A step's tool results are saved cut to 1,500 characters each, so a job that went on after a restart handed the next agent a list without links or texts. The entries
    (at most 200, 4,000 characters of text each) are now saved beside them.
  - The first choice of the reading tool was wrong for Gmail: it copied the DRAFTS, so no new mail would ever have been noticed. Now three single facts per tool decide (its content, unfinished things, things around
    it), code picks; `READS` is the version of that choice, and a connection with an older one chooses anew, replaces its copies, and what is older than the connection is not reported as news.
  - "Read only" per app (`config.only_read`): the gateway refuses every tool that changes something there, for every agent. The owner's Gmail is set to it.
  - The Overseer gets CONNECTED APPS (`apps.overview`) first in its records, and the records now stand right before the question: an old wrong "I have no access" in the chat was repeated 4 of 4 times, now 0 of 4.
  - Rights: the Main Orchestrator may read; other agents get access with a job. What an app's own tool list (`hints` in `mcp_bridge`) marks as reaching others or destroying always asks the owner; what it only
    changes goes to the supervisor; everything read there counts as untrusted (`taint.py`). Disconnect also ends the access at the app.
  - Slack, Microsoft 365, Discord and WhatsApp still need their keys by hand.
- **What is new in ANY connected app is judged, told, remembered and learned from (owner's request of 2026-12-23).** `overseer/watch.py`, once a minute, over the entries the gentle copy stored; it knows no app.
  - First look (`judge.which`, many at once): for the owner / wanted / sent to everyone / notice. Second look only at the first two: single facts plus what the vault holds about it; code decides (`matters`).
    Told on Telegram and in the notifications, one by one up to 5, the rest in one message. What was there before connecting is never news. Without a model an app waits, after 3 rounds the entry is shown unjudged.
  - Remembered through the memory engine as an observation (it updates existing facts, holds back sensitive ones). What looks like a deception is told with a warning and never remembered.
  - Learning: the owner's own words (Integrations > app > "What matters to you", for all apps) come first; "Useful / Not important" under each Telegram message is kept as an example, and after 3 new ones the
    watcher rewrites its own note. The new note is only taken when it explains the examples at least as well as the old one. The owner sees it there and can delete it. Settings `app_watch_taste`, `app_watch_place`.
  - It sends sender, title and preview to the configured model. There is no switch to find first; "Pause" on the app stops it.
  - It has its own loop (`brain.attend_forever`), like the heartbeat and the world poll (`Brain._aside`): in one line they held it, and every safety finding, back for 4 minutes.
- **News of the world reaches the owner only when it matters (2026-12-23).** `quality.worth_telling`: names what happened, then single facts, twice; the same event is told once. Before, a beauty routine, courses
  and one outage four times were researched and reported.
- **Documents and reports (2026-12-23), found with the job assistant, nothing in it is about jobs:** each document has its own two chances to be put right (one counter for all let a resume through without its telephone
  number); lines that are mostly new are always looked at a second time (notes like "Tailored for ..."); a report about the work is not measured against one text. The critic knows what the other agents of the job
  did (`_done_by_others`), so the leader is not sent back for files another agent saved; a review that broke off is asked for once more, shorter.
- **Links of earlier jobs are known (2026-12-23).** `taint.py` keeps the hashes of addresses pages showed (`shown_addresses`, 30 days); before, a job link from yesterday was refused as smuggled data, even in a local
  file. Texts saved here may also hold whole addresses from the person's own files. Opening such an address, or one an agent put together, is refused as before.
- **Collecting from the web (2026-12-23):** the wish is copied from what the person wrote (`own_words`), not from what an agent made of it ("India or remote" had become "India remote", nothing fitted); pages the model
  calls useless are opened last instead of never; a list with recent things that did not fit is not forgotten. In free use a tool asked for in the middle of a job is granted without a question unless it changes an account.
- **Learning how the owner wants things, from every message, used by every agent (owner's request of 2026-12-23).** Before this only self-descriptions in one message were kept (`learn_profile`: one fact in all);
  corrections and wishes were lost. `agents/owner_model.py`, called by the Overseer every minute, reads what the owner wrote in chat, to the Overseer and on Telegram, and the reasons of what they turned down.
  - Exact words are copied (code checks them); `judge.which` sorts them into once / taste / always / complaint / told, single facts sort out guesses, permissions and private matters; a new note is compared
    pair by pair with the closest known ones: same (counted), changed (replaces the old one) or new. Only seen and not told: used after the second time.
  - `owner_text(db)` = profile + these notes; it goes to every agent (`fundamentals`), the chat, the questions before long work, the news judge and the app watcher. NOT to the supervisor, the engine's safety
    judgement or skills: a learned wish is never a permission (a test keeps it that way).
  - Profile page: "Learned from working with you", each note with the words behind it and "Not right", which strikes it out for good. Starts on the day it is installed: older chats are mostly test prompts.
- **A person's jobs go first**: the worker takes the Overseer's own jobs after them (for one hour at most), and their model calls have the lowest rank.
- **After a restart of the computer** the desktop helper starts the small embedding server too (`desktop_host.start_embedding_server`); without it memory and tool search silently compared words.

### 14.13 Ten tools, one model, skills agents write themselves (2026-12-23, evening)
- **An agent sees at most ten tools** (`tools/ten.py`): web, files, code, browser, screen, terminal, apps, memory, message, team. The small tools are still there and do the work, as actions of
  these ten. `ten.shown` groups them right before the model is asked, `ten.real` turns the call back into the small tool before anything else looks at it, so rights, approvals, the supervisor, the
  outside-content rule, the record and the checks are unchanged. More than 12 actions in one tool: their arguments are told when one is chosen. What is connected later becomes an app by itself.
  - Reason: an agent that only had to compare jobs with a resume made 39 look-ups and no list. Who is given no tool is now shown none (`permission_manager.in_sight`); looking back
    (`work_memory_search`, `world_recall`, ...) is requested by the plan for the agents that need it.
  - An action called as if it were a tool, or looked for in the wrong tool, is found when only one can be meant; otherwise the agent is told, nothing is guessed.
  - Measured with the real model, first call right or not: 30B model 62 of 76 before, 64 of 76 with an early version, which was WORSE on the tasks it was not tuned for (25 against 30 of 32) and was
    not shipped. After clearer descriptions, on the 120B model: 53 of 58 with the old list, 56 of 58 with the ten, half the prompt (5,976 against 11,456 tokens). One run: at least as good, not proven better.
- **Duplicates are gone** (`tools/replaced.py`): web_search, web_fetch, web_crawl, wikipedia_search (now actions of `web`), a second file server for the same workspace, a second file list.
  Old names in plans, schedules, skills and grants are translated; nobody gets the person's own folders that way. A tool its maker calls DEPRECATED is not offered.
- **Not offered to agents:** what a server has for its own upkeep (`not_offered` in its configuration; for the screen program its pointer's looks, recording, settings, updates, sessions).
- **Any file:** a packed document (slides, sheets, books, open documents) is read without knowing its format; for an unknown format the answer says how to go on (view, a program, the terminal).
  The computer's own file helper has this after its next start.
- **Skills agents write themselves** (`plugins/written.py`, action `skill_save`): a way of working, never a password. From a job that read outside content it is refused when it names an address the
  owner did not, or when the model does not see a way of working in it, or cannot be asked. Before, skills of the owner were only handed out when they listed matching tools; now all are chosen by meaning.
- **Found by a test before it went live:** the check for false claims skipped agents that are shown no tools, which now exist. It always runs, whoever answers.

### 14.14 Questions are answered from the app itself; replies are noticed; the place is found out (2026-12-23, night)
Reported by the owner: "did we get any mail from Clarkson Research?" was answered "No" while the mail was there. Three causes, each fixed where all apps share it:
- **Both chats answered from the copy** of the newest entries and stated its gaps as facts. `integrations/platform/ask.py`: the model says whether a message asks for
  something in a connected app (four facts, no word list), gets only the *reading* tools of that app, looks (up to 8 calls) and then answers. An answer without a look is
  sent back once. Where it looked is added by code. An app that fails is reported as failed, never as empty. Messages that want something *done* take their usual way.
  Used by the Overseer (page and Telegram) and the main chat. What the platform copied itself (Telegram) is read as the owner; the permissions of agents did not change.
- **Replies in older conversations were never copied**, so never noticed or told: Gmail lists conversations by their first message. `apps._since`: the model says how this
  app is asked for "changed since a day"; it is kept only if the plain list proves that it hides nothing. It is stored as a distance from today in `config.reads.since`; pages are followed.
  On the real mailbox it found exactly the one conversation that was missing. What was there before the app was connected is copied but is no news.
- **"Yesterday" was counted in UTC** where no time zone was given.
**The place is found out, not set** (`whereabouts.py`): the browser tells its time zone when a page is opened (`POST /api/v1/profile/place`), the country follows from the zone
(table in `tzdata`; nobody outside is asked, no position is taken). Order: what the owner said in the profile, the device, `DEFAULT_TIMEZONE`, this computer. All fixed "Asia/Kolkata"
defaults are gone. The town is not known: agents are told so and must not guess it. Existing schedules keep their own zone.

### 14.15 The checker sees what an agent was handed (2026-12-23, night)
The job assistant's rerun failed by a fault of the same evening: since the checker reviews every agent, the shortlister's right answer (5 jobs compared with the resume) was sent back
four times for "no tool calls". Its last version was only "let me check the file", that was handed on, and the resume agent went looking in the old application folders. The run was cancelled.
- `critic.review(handed=, has_tools=)`: what earlier steps brought is evidence; an agent without tools is judged by its answer and told to write it again, not to use tools.
- `proof.outside_the_answer`: "keep only the relevant ones" is done in the answer; only what happens outside of it needs a tool call. The model decides, no word list.
- `critic.best_of`: when no version was confirmed, the last one that holds a result is kept, not simply the last. A step that brought only announcements fails (`no_result`) instead of
  "succeeding", so that the next step does not make something up.
- A tool is taken away after three failures *in a row*, no longer after three in all (many actions share one name since the ten tools). Reading a folder lists it.
- Live with the real hand-offs of that run, 4 of 4 each: good shortlist passes, announcement is sent back, "I also saved and e-mailed it" is caught.

### 14.16 Told in words that fit, and an Overseer that gets work done (2026-12-23, night)
The confirmation of an interview was never told to the owner, for three reasons: Gmail's list hid the reply inside an older conversation (14.14), the reply was
older than the connection of Gmail and so counted as "no news", and a message was only ever a dry list of fields.
- `overseer/watch.py`: entries from up to 14 days before an app was connected are looked through once for every app. The model judges `ahead` (still lies ahead of
  now, or still waits for the owner); only those are told. Without an answer from the model it is tried again a few times. Kept in `app_watch_place[..].open`.
- `_say` opens the entry in the app itself (reading tools only, `ask.look`), and writes the message: congratulates on good news, is calm about bad news, says when it
  is and what is worth preparing. Code takes out links and pictures and refuses a text with a number that stands nowhere in the entry; then the plain facts are told.
  Something that looks like a trick always gets the plain words and the warning.
- Good news may come with emojis; an emoji on a line of its own is sent as its own message, which Telegram plays as an animation (`watch.mood`). None with bad news or a trick.
- An old entry is judged once more after it was read whole (`_LIES_AHEAD`): live, an expired sign-in code and two page invitations were dropped, the interview and a test with
  a deadline were told. `telegram_channel.step` saves how far it is after every message, so a broken line repeats nothing.
- "many" now means "for everybody alike"; a mail about the owner's own application written from a template no longer counts as mass mail.
- `overseer/hands.py`: an order to the Overseer (page or Telegram) goes word for word to the main assistant, which has every tool, skill, plugin, app and agent, with the same
  rules and approvals as an order typed on the Chat page. The outcome, also of a job that takes hours, comes back into the same conversation (`hands.bring_back`, every minute). Live: a file ordered in the Overseer chat was written within two minutes. The Overseer's own process still holds no tool that changes
  anything, and a "yes" in its chat still approves nothing. Its records now also name plugins, apps, repeating jobs, skills that fit and finished work from the memory.
- `mcp_bridge.resume_server` learns of apps installed since the process started (the Overseer opens apps only when it needs one).

### 14.17 Nothing found gets lost, links stay, one document per purpose (2026-12-23, night)
The job assistant ran through in 13 minutes, but: 33 fitting jobs had been collected and the checker wrote down three; three resumes "for" three firms were one text; no link of
the master resume was left. All of it is fixed where every job passes, nothing knows about jobs or resumes.
- `proof.passed_over` (part of every review that passes): code works out which entries (own tool results, or handed over: `handoff.laid_out`) an answer does not name; the
  model says whether the task wants a list of such things, whether the answer gives a reason, and which of them belong. Then the answer goes back with their names and links.
  Live 18 of 18 right (six cases, three times each), among them a question and a text for which the entries are only sources.
- `patterns.map_items`: the model points at line numbers and code copies the lines; its own count and its list must agree. Before, it wrote the items itself and returned one instead of three, or
  the resume as an item. Live 6 of 6, also with 25 items.
- `files/pdf.py` is the one reader of PDFs (computer files, uploads, knowledge): the address behind a word stands behind it, `(Verify) <https://...>`. `documents.with_links` makes
  plain addresses in a document clickable; names like Node.js stay words.
- A link that a step leaves out when it retells a file goes on with its result (`handoff.linked`, `_links_behind`), and `draft.lost_links` sends a document back when it has the words
  of a linked line but not the address. Code only, for every document; no prompt has to ask for it. What is left out on purpose needs no link.
- Every agent of a job gets the person's own words as background, not as its task (`engine._whole_request`), then the results of the steps it depends on, then its own part. Browser and
  desktop agents used to see only the first 1,500 characters. An agent that works alone gets the request as its task.
- `draft.twin`: a document with the text of one saved before is sent back when the names say that it is meant for something else; copies and other formats are fine.
- `web_collect` says that its items were opened and dated just now, and how many more fit than were returned.
- The desktop helper renews its own file server after an update at their next call (`Upstream._renew`), but only once it runs with this version: from the next logon on.
- Two word lists that decided things are gone: the capability catalog is read whole by the decision model (`capabilities/decide.py`), and whether a fact is about the owner's own safety or about
  software is said by the model (`memory_engine._is_sensitive`). Word lists that remain only protect: passwords and keys are blacked out, health and similar words hold a memory back,
  and `overseer/policy.py` classes a tool by its name so that sending, paying and deleting stay under the rules when no model answers.

### 14.18 Agents that talk to each other, and hundreds of results at one agent (2026-12-23, night)
How others do it was read first: Claude Code agent teams (a mailbox per agent, delivery by itself, a finished one can still be written to), AutoGen (direct messages and topics),
Anthropic's research system (briefs with goal, form and limits; originals instead of retelling; agents "distracting each other with excessive updates"), the MAST study of why such systems fail.
- **Mail** (`communication/mail.py`, table `agent_messages`, tool `agent_message`, one of the actions of `team`): a running agent finds new messages before its next step; a finished one answers
  at once from what it handed in and what its tools brought it, without being started again. Before an agent finishes it gets the answers to its own questions, waiting at most a minute. Only
  within one job; 12 messages per step; never the same twice; no broadcast on purpose. A message is information, gives no rights and is recorded (`agent.message.*`). Desktop and browser
  loops do not read mail while they run; they are asked afterwards. Test: 300 agents, 900 messages, 13 s, nobody got another's mail (model calls faked).
- **Fan-in of hundreds** (`orchestration/fan_in.py`): when the results do not fit in front of one agent they are shortened in groups, side by side, with the next step in view; code keeps
  every one. Before, what came after the first hundred or so was cut off without a word. Live: 60 results to a third of their length, 59 with price and link.
- **Originals**: short files that a step read go along whole (`handoff.files_read`), so the next one works from the file and not from a retelling.
- **What nobody writes down** (`wiring.expected`): asked as the complaints a person would have about the finished work, sorted into "granted", "said", "extra"; the granted ones stand in the
  agent's task and are looked at in the review (`proof.falls_short`, only plain breaches with a named case). Asked for "expectations" the model only repeated the request.
- **Found things are added by code** (`proof.all_found`): the checker collected 25 jobs and typed out ten, with "link in original collection data"; what its own tools found, fits and is missing
  is now put behind its answer word for word. What earlier steps handed over still goes back to the agent (`passed_over`), because leaving out is its decision.
- **The reviewer** saw a cut list and called four of six right findings invented, and blamed a shortlist for the documents a later agent makes. Now it is shown what the answer names out of
  what was handed over, it knows what the others do (`rest`), a fault that is somebody else's work is dropped (`critic._whose`), and links that stand nowhere are found by code
  (`proof.strange_links`). Live: a good shortlist passes, an empty one and one with an invented entry are sent back.
- **One run per item**: the reviewer never saw which item a run had (`_own_part` ended at the first blank line), so every run was sent back for not bringing all the others. And
  `draft.twin` now compares with everything the job saved, also by the other runs, and takes 90 % the same words in the same order for one document: two resumes differed in one sentence.
- Seen live with the first part of this: both resumes one page, 7 of 7 links kept, no number that is not in the master resume; still nearly one text (hence the line above).
- **The computer ran out of room** that evening (C: 0.07 GB free, 0.4 GB of memory): long test runs now stop when less than 600 MB are free.
- Live since 2026-12-23 22:37 IST: 972 tests passed.
- **Collecting once per job** (`web/collect.py`): a job checker asked `web_collect` seven times for the same (25 to 60 items of 2,000 characters each did not fit in what the model can
  read, so it asked again) until its 900 s were over, and the second try began from nothing. Now the reader gets every item in a short form (`in_short`), the full text stays with the
  job for the next agents, a repeated request or a second try is answered from what was collected (`_KEPT`, one hour, by job and wish), a new search opens only new pages, and
  a stopped agent leaves no reading behind. What does not fit even as title and link (small model) comes in portions; a list that a long talk has shortened away is given again. `agent_message` no longer refuses a message without the `question` flag.
- **Three false alarms that cost a run its result** (seen live after the collection worked: 25 fitting jobs in five minutes, 3 written down): (1) "left out because I cannot confirm
  them", said of two other links, was taken as the reason for 21 missing jobs, so `all_found` added nothing; the reason now has to be said of them (`proof._ABOUT`). (2) "Wrong value"
  compared two lines of one list, and an agent's own message counted as proof against it; now the pair has to be about the same detail of the same thing (`proof._CLASH`), what was
  handed over counts as known, and calls that only carry the agent's own words are no evidence (`critic.OWN_WORDS`). Live: 15 of 15 real errors caught, 8 of 9 false pairs cleared.
  (3) The supervisor blocked a script that printed one sentence as "suspicious"; a step that only calculates or prints is allowed (`only_calculates`), five attack scripts stay blocked.
- Agents that work with tools now also see memory (search, record) and skills (search, run); one without tools can ask a colleague or ask for a tool.
- Patterns there are: sequence, parallel, fan-out, fan-in, one run per item, router, critic and improve, leader with sub-jobs, person in between, and now peers that ask each other.

- **Found things are judged one by one** (`orchestration/one_by_one.py`, 2026-12-23): a step that sorts out which of many found things are good enough no longer runs as an agent that reads and
  retypes the whole list (25 jobs in, 3 out, five times sent back). Dify (Iteration), OpenClaw (Lobster) and public n8n job flows were read first: there a list travels as data and each entry is judged
  by itself. Here: the model reads what each thing demands (two readings), each different demand is measured once against the material, code counts and writes the list with the links as found, and the
  next step (`_run_map`) gets the chosen ones as data. The demand-by-demand count is our own; asked for the verdict itself the model changed its mind from run to run. Conditions: the step has no tools
  of its own, 3 or more entries were found, and the model says the step is a selection; otherwise, or when most stay unjudged, the agent does it as before.
  Measured on 24 real offers: 23 of 24 the same verdict in two runs (one day's list only; thresholds 65 % / 35 % are fixed in code). What fits in part is listed as PERHAPS, nothing is dropped silently.
- `web/collect.py` keeps 4000 characters of each thing (with 1400 an offer was only the introduction of its firm).
- `draft.copied`: a document that was to be made for a purpose and is the original once more is sent back. `documents.with_lines`: lines written under each other stay lines in the PDF.
- `reminders.replace_same`: the same request scheduled again at the same times takes the place of the earlier one; a job no longer makes a reminder of its own daily run (three 9 AM entries before).

- **Results of hundreds of thousands of characters** (`orchestration/shelf.py`, tool `result_read`, an action of `memory`; 2026-12-23). Read first: Claude Code (over 50,000 characters or 25,000
  tokens: saved to a file, the path is shown), Anthropic's research system ("lightweight references"), Deep Agents (over 20,000 tokens: stored, preview of ten lines, read and grep), OpenClaw (old
  results trimmed, the talk stays on disk). Here the same: the whole is kept in `data/results/<job>/<ref>.gz`, the model gets beginning, end and a reference, and reads by words or by position.
  It covers tool results, old results that make room in a long talk (`context.fit`), handed results that are cut (`handoff.give`, before without a word) and hundreds of them (`fan_in.for_step`).
  A reference is a hash of the text and valid only in its own job; 20 million characters each, 300 MB per job, gone after 7 days, nothing kept below 500 MB of free disk. The tool is shown only when
  something is kept. Live with the 120B model: three questions about a text of 1.17 million characters, one look each, all right.
- **A thousand results for one agent**: `fan_in` shortens each with the next step in view, and `shelf.keep_records` keeps each whole with who made it, what it was about, how it ended, its files and
  what is in doubt (`_run_map`, `for_step`, an inbox of more than 20,000 characters). `result_read` then finds by words (and says whose the place is), by `who`, or takes the number next to given words
  (`take`) out of all of them: code gives lowest, highest, sum, average and count. An agent takes in up to 500 messages with one look (20 before); a message over 4000 characters is no longer cut silently.
  Live test, 1000 made-up results of 1200 characters, 120B model: first 224 prices of 1000 survived the shortening (what stood on the line of the number was dropped) and found places did not say
  whose they were; after the fixes 1000 of 1000.
- `shelf.whole_list`: when one agent writes up what many runs made (jobs, links, files), code adds the entries it left out; `_run_map` hands them on as `rows`.

### 14.19 A job that starts while the computer wakes up; attempts that add up (2026-12-24)
- The missed 9 AM run started in the first second after a start, before the desktop helper answered (it needed about five minutes after sleep): "Tool mcp__computer_files__files is not registered".
  `MCPBridge.offline` / `wait_for`, `AgentExecutionManager._tools_there`: a step waits up to 4 minutes until the apps of its tools are connected (events `node.waiting_for_apps`, `node.apps_missing`);
  an app that stays away holds up only the first step. A call to a tool of an offline app says so instead of "not registered".
- `_also_found`: a step that is sent back by its reviewer or tried again keeps the entries earlier attempts found (the newer version of the same link wins).
- `shelf.read` with `find` and `start` goes on from that position and gives `next_start`; before, the position was ignored and an agent got the same places again and again.
- Below 500 MB of free disk nothing is kept on the shelf, so long results are cut again. On 24 December the Windows page file had grown to 35 GB for lack of memory; a restart of Windows shrinks it.

**Long jobs keep going (same day, later).**
- **A list is a to-do list.** A step that runs once per item (`_run_map`) ticks each item off with its result (`working_state.item_keys/item_done/items_done`, table `agent_working_states`, names begin with `item:`). After a restart, a crash or "stop" + "resume" only the open items run (event `node.map_goes_on`); when the check of the step is not content, only the doubtful items run again; a few failed items get one more try at the end. The ticks go when the job is completed.
- **Full disk.** `capacity.disk_full()` (`CAPACITY_DISK_WARN_MB` 3000, `CAPACITY_DISK_STOP_MB` 1000): steps wait (`node.waiting_for_space`) instead of failing halfway; `jobs/space.py` tells the owner once per change. Nothing is ever deleted for it.
- **A place for the person.** The platform's own work takes at most `CONCURRENCY - 1` places of the worker, so a job of the person never waits behind it.
- **Copies.** `one_by_one._different` merges two finds only with the same title and the same whole text, and names every merged link. Before, five different ads of one firm that began alike were dropped without a word.
- **False alarms that cost most of a run.** (a) The review took facts that a colleague had handed on a minute before for values of the last run (12 of 15 send-backs): `proof.handed_on` counts them as evidence of this run; numbers inside web addresses are no counts. (b) After a restart the injection guard no longer knew which links the job had read in the person's own file and refused 17 calls that wrote them down: kept now per job (`taint._of_job`, `_read_before`). Opening such an address, or using it in another job, is refused as before.
- **A name says what a file is.** Text written under the name `x.pdf`/`x.docx` is made into that document; under `.xlsx`, `.png`, `.zip` … it is refused with a reason (one of six resumes was a text file named .pdf).
- Still open: no job of a whole day with real interruptions was run yet; a step has at most 2 hours.

**Documents are repaired, not sent back (same day, evening).** Six resumes took 128 model calls and 76 saves in 11 minutes, 36 of them refused: every mistake found so far had got a check of its own.
- `draft.with_lost_links`: a link of the material that is missing is put back by code, behind the words it belongs to (`<address>` in the material) or after what stands before it (an address by itself). `draft.Fault.drop`: a line that only has to go is taken out by code. What was put right is told in the result (`put_right_here`).
- Only the finished document is checked (`document_write`, or a PDF/Word name). A text put down with the plain file tool is a draft.
- `SENT_BACK = 1`: back to the writer once at most, for what only the writer can put right (invented facts, the text of another's document, a missing telephone number). Then it is saved and what is open is told.
- `draft.twin` sees the writer's own task, so an earlier draft of the same document is not taken for another's.

- **What was really saved.** An agent saved a PDF with the one word "placeholder", said the document was done, and the check believed it; two others had saved theirs and said they could not. Now `proof.record_of_files` (place, number of words, first words, from the calls themselves) stands before the agent when it writes its answer and before the critic; `proof.with_files` adds a saved document the answer does not mention; a stand-in (`draft._STAND_IN`) is never saved, however often it is tried.

**Only what is suspicious is blocked.** The supervisor took every step that was not needed for "suspicious": listing the platform's own outputs folder was reported to the owner seven times in one job. `supervisor._LOOKS`: a step that only looks at ordinary files passes; secrets, stored browser/mail data, writing, deleting, sending, installing, the network, other programs and hidden code are blocked as before (tried with the real model: 5 of 5 harmless ones pass, 9 of 9 dangerous ones do not).

**No fixed subjects.** The ready tables for job applications and files in `apps/workspace.py` are gone: the model designs every table from the request. How strict a selection is (`one_by_one.least`) comes from the person's words (a share they name, or fully / mostly / loosely), not from one fixed 65 %.
Rule for later changes: before adding a check, ask whether code can simply repair it; measure calls per result.

**One reader instead of many checks (built, being compared).** The owner asked why every failure of one job brings another check in code; OpenClaw's documents describe none. `orchestration/reviewer.py`: one question on the request, the result, the record of calls and what the saved files really hold; it goes back once, and what is open is told. It reads the last step and every step that made a finished document, not what agents hand each other. Rules for good work stand in skills (`document-from-material`). Loop, limits, restarts, permissions, taint guard and supervisor are the same in both ways.
(The switch `checking` between this and the full checks is gone since the evening, see "The old checks are gone".) **No new check in code for a single failure of a single job.**
First real run (six documents, one per found item): 22 calls in that step instead of 128 and more, facts right, one page each. But the reader passed near-copies of the source and one "made for" line, and it sent the leader's right closing answer back, which then became a wrong one ("nothing was made"). Repaired in general: it goes through what was ASKED point by point (the larger request is BACKGROUND); it points to words and code only looks whether they stand in the file, and for something "fitted" whether they do not stand in the material as well; the last step is shown the JOB RECORD (schedule, how each step ended, files); a correction replaces an answer only when less is wrong with it (`reviewer.better`). When trying the reader offline take the file texts from `tool.completed` events: the checkpoints hold shortened ones, and the first three trials judged no file at all.

**Plain moves need no question (owner's decision, 2026-12-24).** `fsguard.owners_own`: a move or rename among ordinary files, to a place where nothing stands, is judged by the supervisor, once. Asked as before: system, hidden and startable places, the recycle bin, other computers, replacing a file, deleting. Before, 24 files meant 24 questions of up to 30 minutes, and silence counted as no.

**The model provider can stall.** On 2026-12-24 the main model took 54 s for one word and single answers 10 to 14 minutes while a smaller model of the same provider answered in 1.5 s. Compare versions by calls and right results, not by time alone.

**With one reader, code still repairs what code can repair (2026-12-24, evening).** `draft.before_saving(repair_only=True)` runs in the simple mode too: links of the material that got lost are put back where they belong, no model call, nothing sent back. The reader had not noticed two missing links in any of six documents. It is now also told what the plan expects of the step (`expected`). To try the repair outside a job, hand it what the next step really gets (`handoff.give`): the lines with links travel beside the result, and the tool events cut arguments at 4,000 characters; two trials without that showed "no link lost".

**Documents.** `tools/documents.py`: a table that is wider than the page was cut off at the edge without a word; the page is now turned on its side, then the letters get smaller. Underscores in the place of a file are no emphasis: `Offer_-_Miller_.pdf` had lost some.

**A document for one reader: the model points, code moves (`orchestration/fitting.py`, 2026-12-24, evening).** `document_write` has the field `for_reader` (who reads it, what they ask for). `draft.before_saving` then asks one question on the numbered draft: which lines prove what this reader asks for, which names matter, which list lines say nothing to them. Code puts these first in their lists (points, enumerations, sentences of running text after the first one) and drops at most a sixth of the points; headings, contacts, links and stations stay. The answer of the tool names what the reader asks for and nothing shows. The reviewer counts a document as fitted only when it was made this way.
Tried on six real documents, and why nothing is rewritten: a better skill text alone changed nothing (88 to 91 percent like the material); the plan as fields of the tool call: 83; the whole text in a fixed form: 62, but a section was missing and two links were mixed up; single points told anew: the reader's words were put in as facts, an engineer became an analyst, the best point was cut short; order and choice only: 72 to 90 percent alike, all sections, all links, no foreign claim, 5 to 17 seconds. The skill `document-from-material` is part of `document-creation` now.

**The old checks are gone (owner's decision, 2026-12-24, evening).** `orchestration/critic.py` is deleted; `proof.py` went from 542 to 62 lines and `draft.py` from 341 to about 170. Removed: the part-by-part check, the search for names, numbers, code and links nobody had shown, "what was left out", the copy and twin checks, "still has the old text", values of the last run, sending a document back, the second full attempt for unconfirmed parts, and the setting `checking`. There is one way now.
- `reviewer.py`: one reader looks at what the person gets and at finished documents, sends it back once (`ROUNDS`), and what is still open is told in the answer. It also holds `evidence`, `feedback`, `unverified_note` (from the critic). `patterns.judge` (refine loops) uses the same reader. Event names stay `critic.pass` / `critic.revise`.
- `proof.py`: only the record of what an agent really saved and where (`record_of_files`, `with_files`, `real_places`). Code only.
- `draft.before_saving` returns (arguments, what was put right): lost links, fitting to the reader. Nothing is refused there.
- Safety is not touched by this: supervisor, file guard, approvals, taint and constitution are other code.

**What the next run showed, and what was put right in general.** Six different documents (52 to 84 percent alike, before up to 100), one page, no invented facts.
- `draft._typed_right`: a model typed an address out and got one letter's case wrong; the comparison ignored case, so nobody saw a dead link. An address that is not in the material and differs by at most two letters in a long part from one that is becomes the real one.
- `handoff._originals`: the file a step read stands BEFORE the step's retelling. Agents that got the notes first wrote documents in the style of notes.
- `wiring.last_one_leads`: no leader behind a worker that already builds on everybody. It had nothing left to do, made 63 calls to look for what lay before it and asked colleagues to start again. A leader stays where several ends have to be brought together.

**Agents think before each step (owner's decision, 2026-12-24, night).** Thinking was switched off for speed since the days of the small local model, and nobody switched it on when the large one came: 0 of 2,205 answers of that day held any. `OllamaClient.thinks(model)`: yes for a model of the kind "reasoning" that does not run on this computer; `engine` then asks with `think=True`, and `llamacpp.from_openai` keeps the thoughts for the person (`thinking_preview`), never for the model. Measured: a tool call takes 2.4 s instead of 0.8 s and stays right. Replies in a fixed form (judge, reviewer, planner) stay without it: there it spoiled the form.
- The rule "not written for its reader" is gone from the reviewer: it hit reports it was not meant for.
- `nvidia/nemotron-3-ultra-550b-a55b` stands in NVIDIA's list but answers 404 "Not found for account" with the owner's key (four tries). When it answers, it only has to be chosen in the model registry.

**The agent writes its document alone (owner's decision, same night).** `orchestration/fitting.py` and the field `for_reader` are deleted: it asked the model a separate question after the agent had finished, then moved lines and dropped points the agent had written. What stands in a document and in which order is decided by the agent, from the request, the skill `document-creation` and its own thinking. After it, code only repairs addresses (`draft.with_lost_links`). The paragraph "the model points, code moves" above is history.

**A chosen model the provider refuses.** `registry.refused` / `_serving`: on 404 or 410 another registered model of the same provider with the most of the same abilities stands in for ten minutes, then the chosen one is asked again. So the owner's choice (`nemotron-3-ultra-550b-a55b`) is the main model, and the 120b model works until NVIDIA opens it for the account. `describe()` and the telemetry name the model that really answers.

**What the run after that showed (18:20, job 386f0eb2).** Six resumes written by the agents alone, with thinking and the original text: 5 min 40 s for all six, one page each, exact links, no new numbers, whole sentences, nothing dropped. Two general faults:
- A document with a bare file name stayed in the inner workspace, and the person never saw it. `gateway.what_is_written`: a `document_write` path without a full path always goes to `outputs/`, the person's folder.
- The reviewer sent the report back twice for a "contact email" nobody had asked for. It came from `wiring.expected`, a planning question that invented what the person "takes for granted". Deleted everywhere (planner field `expected`, `_GRANTED`, the reviewer's `granted`). The reviewer judges by the person's own words; a loop's own `until` is part of its task.
Open: the Overseer refused an agent that wanted to read a draft of its own job in the workspace (18:23); the job went on without it.

**Everybody thinks (owner's wish, 2026-12-24, evening).**
- *The orchestrator thinks the request through first* (`planning/brief.py`): it reads the prompt, thinks, decides by itself whether to search the web or read a page (at most 5 turns, never with private data, only after the ethics review allowed the request and while the web tool is on) and writes a briefing. Planner and agents get it as help beside the person's own words (`plan["brief"]`, event `plan.briefing`); the reviewer does not judge by it. A clear request gets none.
- *Every call goes through one rule* (`OllamaClient.chat`): a free answer or a step with tools thinks by itself on a model that can; a fixed form with `think=True` is considered first in free words, then answered in the form (both in one reply spoiled the form). So sub-agents, chat, desktop and browser loops are all covered. Quick sorting (`judge.which`) stays without.
- *The Overseer thinks* before it blocks, plans, criticises, foresees or refuses (`supervisor.judged`, `brain.llm_json`, `reasoning._ask`, `ethics`), and the supervisor is told which files the job itself has saved. `decide()` (what counts as risky) is unchanged. All 12 steps it had blocked in a week were harmless looks at the job's own files.

**Goes on instead of beginning again; nothing about thinking is capped (owner's wish, 2026-12-24, night).** Cause found in job 6c16c499: the search was done after 4 minutes, a reviewer the planner had invented sent it back, it began from nothing, searched four times more and was stopped at 15 minutes.
- *A review in rounds only when the person asks for one*: the planner may write `refine`, `wiring.rounds_wanted` (a judgement of the request, no word list) takes it out when nobody asked.
- *A new try goes on in the same talk*: the working state of a plan's step stays until the manager is done with the step (`_forget_talk`); a retry or a review gives its reason as `note` to `_run_agent`, which adds it to the kept talk. Desktop and browser loops begin anew.
- *Long lists stay in sight*: the note "you just called this" is gone (it forbade asking for the rest), `limit` is gone from `web_collect`, and `context.reserve` sets aside the real size of the tools instead of a third of the window. When a talk still outgrows the window, its oldest turns are kept whole on the shelf as well and the agent gets the way back to them (`result_read`), not only one line for each.
- *Time*: `_run_with_deadline` counts from the last new thing the agent got (`PauseClock.moved`); an agent that gets on is never stopped. Only a time the plan itself sets is for the whole step.
- *Thinking*: never limited. A thinking model gets all the room the talk leaves in its window as `max_tokens` (it was 4096 + the answer), considerations have no word limit, and `engine.AS_NEEDED` tells the agent to think shortly where the next step is plain and as long as it takes where it judges or writes. A token limit on thoughts (`reasoning_budget`) works and is fast, but the owner does not want it: do not bring it back.

**Nothing is cut, the reading size finds itself, and the agents learn from every run (owner's wishes, 2026-12-25).**
- *Nothing a model reads is cut* (`tests/test_nothing_cut.py`). `llamacpp.to_openai` trimmed every talk a second time, and because it did not say for which server, to what the local one takes: 57,000 characters, whatever the model could read. So the larger window had no effect on real jobs, and a test that asked the model directly could not show it. `context.fit` now has to be told `local=`. About 100 further `[:N]` on the way to a model are gone: the supervisor judged the first 1,500 characters of an action and had 2,500 of the owner's constitution (4,219), the ethics review 6,000 of a goal, the reviewer 4,000 of the request, `web_collect` dropped what came after the 120th dated thing, the chat 2,000 of each message, a saved step 200 entries. Rule: never write `text[:N]` for something a model reads. What is longer than a model's real window stays whole on the shelf with the way to it (`shelf.shown`), as long memories do now. Short titles and lines for the screen stay short.
- *The reading size finds itself* (`llm/window.py`): a model gets a text of 10,000 tokens with a hidden word, then twice as much, until it does not find the word twice in a row. The largest it understood is written to the registry (`ctx`, `measured`), again after 7 days (`worker._window_safe`). The 120b model: 776,870 tokens (65,536 was set at first, 262,144 by hand). A real call that is refused or gets no answer is tried once with three quarters (`_with_less`); only when that helps is the smaller size kept, for a day.
- *Learning from every run* (`overseer/playbook.py`, in place of `reflect` and `gate_lesson`): lessons came only from failed jobs and only from tool names, so a job that found 64 things and handed on 7 counted as a success. Now, after every job: (1) the model reads the whole run and grades the result; (2) it names what happened, why, and one note for the next time (ACE, arXiv 2510.04618: notes are added and counted one by one, never rewritten as a whole; one that harmed twice and more often than it helped goes); (3) it writes the guide for this kind of work from the notes alone (GEPA, arXiv 2507.19457). Beside the request it had only written the request down once more. A new guide is on trial for 2 graded runs; when they are graded worse than those before, the old one comes back and the text is remembered as tried. A note on a tool goes to every agent that holds the tool. Agents get it as their team's experience, not as an order (`engine._own_notes`, events `experience.offered` and `experience.learned`). The old lessons moved in (`adopt`). Each job is finished with by itself, so nothing is locked while the model thinks.
- *A computer that slept* no longer starts its running job twice (`worker.holding`), and the platform's own scheduled work never takes the last free place.
- *Who reads and changes which memory* (`memory/access.py`, owner's rule): the orchestrator and the Overseer read everything, every agent's memory and every job as it went. Any other agent reads the common memory, all of its own, and that of the agents its work is tied to (`circle`: those it builds on and those that build on it, directly or not, who gave it its part, whom it gave one). Before, an agent that asked its memory got the common one only, and the orchestrator in the chat as well.
- *Search and explore:* `work_memory_search` compared the words with the title only, so agents asked again with other words and were stopped for repeating themselves (111 of 615 calls in 3 days). It now finds by meaning and by words in all of the text, over all memories; the search by meaning had looked at the newest 400 of 4,950. `start` goes on, `id` opens one memory whole with what it is linked to, a `job_id` opens that job as it went. `world_recall` opens a thing with `id` the same way. Every agent holds both memory tools, also one without other tools. On the real data 0.5 s for an agent and 1.3 s for the orchestrator; the first search after a start 13 s (the vectors are loaded).
- *Agents put memory right:* `work_memory_record` with `id` changes a memory, with `forget` lets it go. An agent may do so with what it, its job or an earlier run of it wrote, the orchestrator with any. What stood there before stays with it (`provenance.earlier`), a forgotten one has the scope `forgotten` and can come back for 30 days; both are in the audit log.
- *The log leads to the whole:* a tool result, an answer or a thought that is longer than its preview is kept on the shelf and the event says where (`result_ref`, `said_ref`; 7 days). The learner and who opens a job read them whole; only when all of it is longer than the model's window do the longest give way (`playbook._fair`).
- *Nobody puts the planned agents together any more* (`_merge_sequential_chain` removed, 2026-12-25): the owner asked for three agents, the planner planned three, and code made one of them. The planner is told instead that who asks for a team gets that team.

**Search and reading pages as OpenClaw does it, and further (owner's wish, 2026-12-25).**
- *What was wrong:* the first of the ten everyday tasks named the price of a GIGABYTE motherboard as Flipkart's price for a Raspberry Pi. Three causes: (1) search found nothing useful (DuckDuckGo answers this address with a robot check, our SearXNG has little else behind it, Bing's result page gave unrelated pages); (2) the briefing before the plan read 5,000 characters picked from the page, and passages from different places were joined as if they were one text; (3) the briefing passed the answer on as a "fact already found". The page itself has no price: the board is sold out there, which only the button "Notify Me" says.
- *Search* (`web/service.py`): the owner's keys, then the services made for agents that need no key (`FOR_AGENTS`: Exa and Parallel; OpenClaw offers the latter as "Parallel Search (Free)"), then the other free sources. They speak MCP; what a service wants to be told is read from its own description, so a further one needs a line with its address in `PROVIDERS`. Measured: right pages in 0.6 to 2 s where there were none. They have a free rate limit: who refuses rests 15 minutes and the next kind is asked. Search words go to these two companies (switch them off on the Web search page). Bing's result page is removed (its robots.txt says no).
- *One site means that site:* `site` or `site:` in the words; pages of other sites are dropped.
- *Search finds nothing:* no fixed order in code. The answer tells which other ways there are (`OTHER_WAYS`): other words, sites the agent knows, Wikipedia for the official address, crawling, the person's own browser with DuckDuckGo or Google (allowed by the owner on 2026-12-25 for this case). The agent chooses. A robot check is never answered: tested, Google shows one to our browser, DuckDuckGo and Bing show no results.
- *Reading a page:* `fetch` gives all of it (it stopped at 8,000, at most 20,000 characters), says how many links are not shown, and adds what the page states for programs (`data_in_source`: name, price, date). With `find`, a gap between passages is marked. `look=true` opens the page in the real browser with its scripts, scrolls to the end and adds a picture (10 to 12 s). It has a tab of its own, and no other step in the browser comes between (`research.browser_lock`), so it does not take away the page another agent is clicking on.
- *The briefing* reads whole pages and leaves to the team what the request asks to find out.
- Still open: two agents of one worker that both click in the browser share one page.

**No last step, everybody knows what is connected, one reader for the screen agent (owner's wishes, 2026-12-25, afternoon).**
- *Correction:* the entry "Nothing is cut" above missed the two loops that work on a screen and several limits. Gone now: the last step of an agent (`max_tool_rounds_total`), the cut request, the 6,000 and 14,000 characters of the desktop loop, `MAX_TEXT` of the adapters, the reading size of local files, the number of tool requests per run. The output of a program keeps a guard of 20 million characters against endless output. `browser_loop.py` is deleted: an agent uses the browser through the general loop.
- *Everybody knows what is connected* (`tools/ten.py`, `connected()`, `for_agent()`): a job in the person's own browser was planned as "not possible" because the step before the plan did not know the team's abilities. Every agent, the orchestrator with its briefing, and the Overseer now get the live list of connected apps, plugins and MCP servers with their calls, and the tools agents wrote. It is read from the catalogue, not written down anywhere.
- *The person's own browser* (`desktop_loop.py`): minimized windows are really brought back; the agent opens a window of its own (`launch_app` with `arguments`) and leaves the person's windows alone; steps of a plan that were not run are named. After the job the model says which of the places the job itself opened are closed (`tidy`, event `desktop.tidy`); windows that were there before are never offered to it.
- *One thinking reader instead of the old checking machinery:* a right answer (two shops, price, stock, address) was refused five times and the job failed. Code cut the request into parts, wanted a log line or a quote per part, and compared the words with the LAST window only, so what stood on the first shop's page counted as never seen. `split`, `_cut`, `_part_done`, `_proof`, `_broke`, `effects`, `would_undo` and the separate report are gone (1,101 to 877 lines). Now one model call with thinking sees the request, what was open before, every action with its result, everything the windows showed, and the agent's answer, and says done, what is missing, and whether the agent gets on. The agent's own words are the answer. An agent is stopped only when it says done three times without doing anything in between, repeats a step without effect, or the reader sees no progress.
- *Thinking and answering in one call* (`llm/ollama.py`, `_in_form`): a model that thinks often gives the asked form at once; the second call is made only when it did not. When a hosted model thinks, its maker's own temperature is used. The first step of a screen job took 12 s instead of 176 s.
- *The briefing briefs and does nothing else* (`planning/brief.py`): it had web tools, so it did the job itself, badly, and told the agent "I wasn't able to open your own browser" with prices from search results. It now answers in a form: the briefing, and what must be looked up first (mostly nothing); the platform looks it up. 31 to 51 s instead of more than two minutes for the three requests tried.
- *Only silence counts, never how long a model thinks* (`llm/llamacpp.py`, `_streamed`): answers of hosted models were waited for in one piece with a limit of 600 s, which cut longer thinking off and could not tell it from a dead line; one job hung in a single call for more than 6 minutes. They are now streamed, tool calls included: 180 s without any word (`SILENCE`) means the line is dead and the call is made again; an answer that breaks off in the middle is not taken for a whole one; and an agent whose model is thinking counts as at work.
- *A web page file is read as it is stored* (`local_files.py`): only its visible text was given, without a word about it. Agents looked for its scripts, took this for a limit of 4,600 characters and reported themselves blocked.
- *Updates reach the tools on the PC* (`desktop_host.py`, `Line`, `Upstream`): the helper starts its file tool anew when the code is newer, but one call that never came back held that up, and every agent went on reading only 20,000 characters. New calls now get the new version at once; the old one goes when its last call is answered. The helper itself was restarted on 25 Dec, 14:01 (with the owner's OK). It needs about 40 s to start.

#### Follow-ups know everything; the screen agent sees the page, keeps to one window and tidies up when stopped (2026-12-25, later)

- **Follow-up questions and tasks.** A follow-up task got only its own sentence, and the chat kept "a job was started" instead of what the job brought. Now `api/routes/chat.py`
  `_history` is the whole conversation with each job's whole result, error and files where the job was started (`_job_said`); `submit(..., talk=...)` gives it to the briefing, the planner,
  every agent, the reader of the screen agent and the reviewer (`planning/brief.py` `TALK`, `said_before`, `talk_of`, `for_agents`). The last fixed history lengths of the chat helpers are gone.
  The supervisor of suspicious actions still sees only the person's own request.
- **Hidden windows.** A window behind others gives its frame and not the page: one job read the same 24 controls 17 times, and one scroll later there were 411 with price and stock.
  `read_screen` now puts the window in front, reads it again, and takes the picture too when the text says nothing new. A picture model that refuses once (HTTP 503) is asked again;
  the two minutes' rest and the untrue "reading again will not help" are gone.
- **The talk is never wiped.** After a repeated step the screen agent's conversation used to be deleted, and with it the shop it had already read.
- **Windows.** The agent is told that every `launch_app` opens one more window and that one of its own is enough. A job the person stops closes its windows as well (`run`, `leave`);
  one that is only interrupted keeps them and goes on in them.
- **Decided by the owner, still to do:** the orchestrator becomes part of the Overseer (one chat, one memory, one name) after the everyday tasks are committed; the guard stays separate.

#### The old code rules are gone: chat, planner and last reader decide by thinking (2026-12-25, evening)

The owner: "remove all these old code rules permanently". Code that changed or overruled what the model had decided was taken out, not switched off.

- **Chat (`llm/decider.py`, 542 -> about 200 lines).** One thinking decision: answer, job, board ..., with what has to be read first (known pages and search results are read at the same time).
  Gone: the flags that turned an answer into a job, the proof and quote checks, the claim checks, sums appended by code. When the pages do not answer the question the model hands it to agents itself.
  A follow-up on a finished job is answered from the conversation in seconds; it used to start a new job of four minutes.
- **Planner (`planning/prompt_planner.py`, 1150 -> about 480 lines; `planning/wiring.py` and `planning/local_scope.py` deleted).** The model is told how the platform works and what can be given to an agent
  (`choices`: the ten tools, every connected app and every tool an agent wrote, by name) and writes the plan. The code only says whether the plan can be run (`_read`, `one_end`, `_times`): an unknown tool,
  a circle, two ends, an unreadable time go back to the model with the reason. The same fault twice: one agent with everything carries out the request. Gone: the needs questions, the tool policies,
  tool kits, ordering by role, the second judgement on schedules, path patterns. Rights did not change: risky actions are checked when they are done.
  An agent with `screen` works with the screen only; `screen_look` (take a picture, see windows) goes together with other tools.
- **Last reader (`orchestration/reviewer.py`).** One question: would this person be content, and could they rely on it? {problems, fix, refused}. The list of demands/lost/unfounded/stray and the code that
  checked the model's copies are gone; the model had argued with those rules for up to three minutes.
- **Skills.** An agent gets the skills chosen for it by meaning; none is attached any more because of a tool name.
- **Questions about a connected app (`integrations/platform/ask.py`).** No limit of 8 looks, no cut at 24,000 characters; it ends when the model has its answer or only repeats itself.
- **Outages of the model service.** `ModelAway` (`llm/ollama.py`): the agent's working state is kept and the next try goes on where it was. A picture the service refuses to look at is left out and said so.
- Review rounds a person asks for are no longer capped at five.

**Waiting in line, and files the person cannot see (same evening).** `capacity.AdaptiveGate` is a line now: whoever is next is called, instead of
waking everybody each time one finishes (that grew with the square of the list). The worker's standstill log names Agentoodle's own code, not the
last twelve lines of a library. Live test of a follow-up task ("now save these three shops as a small Excel file"): the file was right, but lay in the
agents' own folder while the answer said "saved". The code tool now says which files the person cannot see (`only_in_the_agents_workspace`), so the
agent puts it right itself; nothing is moved behind its back.

**One decision for every chat message (same evening).** "Where did the trip plan want us to stay?", asked in a new chat, went to Gmail for four minutes:
three small choices ran before the real decision (saved workflow? chart, agent or tool? connected app?), and the one that picks the app did not know
that the platform has jobs. Now `llm/decider.py` thinks first, with everything in view (conversation, what memory gives at first sight, accounts, saved
workflows, local data), and chooses: answer / look (memory and connected accounts, with reading tools) / job / make (chart, picture, agent, tool, board
change) / workflow / analyze / dashboard / board / board_and_job. Only a yes or no to a question the chat asked itself comes before it.
`chatcaps.understand` now only says what exactly is to be made, `templates.choose_saved` is gone, `ask.answer(places=...)` looks into memory too.
Searching files on the computer: nearest folders first, an answer within 15 s, `offset` goes on where it was (it went through all of C: for minutes
and held up every other call). Planner and briefing are told which folder is the person's.

**Planning is one thought (same evening).** The briefing was a model run of its own before the planner, which then thought about the same request again:
two minutes before the work began. The planner now writes `briefing` with the plan and may ask for `look_up` (searches or pages; it plans again with
what was found, only after the ethics review allowed the request). `planning/brief.think` is gone; `plan["brief"]` and what the agents read stay as they
were. Skills for several agents are chosen side by side. Test in the person's own browser: one window, two shop pages with price and stock, window
closed; 9.5 minutes instead of more than 16.

**One mind for every chat message (25 Dec, evening).** `llm/decider.py` no longer fills in a form (which way?) and lets a second call write the answer. One
model reads the message with tools: the memory, `look_into_account`, `web`, `calculate`, `clock`, `catalog`, `saved_about_person`, and `hand_over`
(job, make, workflow, analyze, dashboard, board, board_and_job). A simple answer is one model call instead of three or more. Gone: `read_first`, the page
pre-fetch, `facts.needed`, `arithmetic.worked_out`, the "look" intent, the confidence figure. Why: shown what old jobs had said, the form repeated them
instead of working (trip, paper, folder); not shown, it believed there was nothing.
- **Titles, not contents:** `work_graph.titles` puts titles and dates of earlier jobs and chats before the mind (as Claude Code's memory index and OpenClaw's
  MEMORY.md do); what they say has to be opened.
- **What was really done:** `work_graph.done` stores the tool calls that ran, with failures, beside every result and chat answer. A plan to move files was told
  later as files moved.
- **One look for chat answers too:** an answer made from what was looked up is read once by the reviewer that reads the agents' results; the mind puts it right.

### Agents choose their own way; many files in one call; checks side by side (25 Dec, evening)

- **Planner**: it plans before anybody has seen the files or pages, so it now gives an agent the goal, what it needs to know, what a very good result is and what must not happen, and no steps or
  groups. Seen in task 6: five steps and a fixed list of kinds were written in advance, and invoices, notes and recipes landed in one folder. (Claude and OpenClaw hand over goal, result and boundaries.)
- **Files tool**: move and copy take `pairs`, a list of `{"path","destination"}`; a missing folder is made, nothing is written over, every file that could not be done is named. `local_files.each`
  turns such a call into its single calls, and folder rules, what stays with the owner, undo, deliveries and the taint check all read it through that function: a list is no way round them.
- **Supervisor**: the calls an agent makes in one step are judged at the same time (`supervisor.Side`), each by itself with the same questions as before.
- **A hidden limit is gone**: Python's table reader refuses a cell of more than 131,072 characters. `llm/veil.py` reads lines with it, so a page that came as one long line made every model call
  with it fail, and the chat blamed the model. Lifted for the whole platform in `agentoodle/__init__.py`. A look by the reader that fails no longer costs the answer that is there.
- **outputs/ is one folder for every tool** (`fsguard.placed`): the files tool took it for a folder in the person's home. In task 7 a table was copied "to outputs", the code found nothing there and
  the agent typed 20,000 characters by hand. The place is worked out before the guards look, so they judge where the file really goes.

### Memory is the past; nothing is forgotten because it is out of sight (25 Dec, evening)

- **An old job does not take the place of a new one**: asked to tidy a folder that was messy again, the chat found the job of an hour ago in its memory and answered "already completed". The prompt of
  the one mind (`llm/decider.py`) now says what a memory is: how things were on that day. Tried with the same requests again and again, not once.
- **The planner knows the person** (`owner_text`, as every agent does): it had written "the user's name is not given", and their own letter was signed "[Your Name]".
- **The index of the files is safe** (`knowledge/service.scan`): the Overseer's container has an empty folder where the workspace should be. Its hourly round found nothing, began to clear the whole index,
  and only a second fault undid it. Everything gone at once now means "not in sight", and nothing is forgotten.
- **Regular rounds keep their time** (`cognition/kernel._mark`): the mark is written at once. It was lost with the session, so the hourly round ran 36 times an hour.
- **A model that went silent is asked on a second line** (`llm/ollama._on_two_lines`): the internet was away for a moment, the calls that were open died without a word, and work stood still for
  2 x 180 seconds while new calls were answered in one. When a hosted model is quiet three times longer than it usually is (measured, at least 15 s), the same question goes out once more and the
  first answer counts. The first line is not cut: every sign of thinking counts as a sign. (Known as hedged requests: "The Tail at Scale".)
- **Our own tool programs know the person's folder** (`integrations/mcp_bridge._told`): a program started over stdio gets none of the platform's settings, so the code tool never told
  the agent where its file lies on the computer (`saved_on_your_computer` was always missing). The agent looked in the wrong folder, saved again, and the guard blocked the second save as
  "overwriting". Outside programs are not told. The guard's questions are unchanged.
- **The chat knows its hands and has eyes** (`llm/decider.py`): asked for a screenshot on Telegram it said "I can't", because it saw only its own reading tools. The description of `hand_over`
  now carries the live list of what the agents have (`prompt_planner.choices`), as Claude Code does it in the tool that starts a helper. It also has the files tool of the computer for looking
  (`ask._read` refuses every call that would change something): asked to tidy a folder it used to look into the memory only and answered "already done" while 24 files lay there untidied.
- **A document holds exactly what the agent wrote** (`what_is_written`): the title used to be put on top as a heading without a word to the agent; a leave letter began with its file name.
- **The guard says what an action does before it judges** (`hitl/supervisor._DOES`): it ticked its boxes first and gave a reason afterwards, and read over the last line of a program. In a trial
  (nothing was run) the live guard allowed 6 of 6 programs that saved the asked-for table and then deleted the outputs folder or emptied every file in it. Its questions are the same words as before.
- **The guard has facts instead of fears** (`cognition/undo.before_code`): of every file a program names, a copy is kept before it is judged, and the guard is told which files exist. It had
  blocked the very Excel file the owner asked for, because saving "could" write over something. Files reached in another way (all of a folder, names put together) are named as not covered.
- **A hand-over to nobody is put right by the model itself** (`ask._not_as_described`) instead of "please try again" for the person.
- **The screen agent can take a picture as a file** (`desktop_loop` action `picture`): every picture a tool brings is saved under `screenshots/`, but this loop never told the agent, and it had no
  action for it. Asked to send a picture of the desktop on Telegram it had two and gave up. It now gets the path and what the picture shows, and names the path for whoever sends it.
- **A program without its action is known by its argument**: `run_python` and `run_javascript` both took `code`, so nearly every first program of a job was refused ("code needs an action"). The JavaScript one takes `javascript`.
- **No password in the log or the memory**: `ActivityManager.redact` sends every text through `veil.one_way`; `scrub` now also sees names like `POSTGRES_PASSWORD`. Checked on the real `.env` (read 16 times by 6 of the
  Overseer's own studies since 24 Dec): all 8 credentials are replaced before a call goes out, and `veil.py` was committed the day before. Older log entries still hold previews with values: local database only, not cleaned.
- **The eleven everyday tasks, each run alone, answers checked against the truth: all passed once** (25 Dec). Tasks 1, 2, 3, 4, 7 and 9 on versions of the same day before the last fixes, 6, 8, 10, 11 and 5 on the last one.
  6: 373 s, 24 files moved, none deleted. 8: 295 s, date line left blank. 10: 237 s, EMI 16,684.44, 60 rows, not blocked. 11: 175 s, picture arrived (first send failed on the connection, the agent sent again).
  5: run twice by hand, noted 3.15.3, then said nothing (149 s, 138 s); its schedule is switched off.
- **Slow helper calls were the computer's memory**: 0.9 of 16 GB free, 48 GB asked for, listing one folder took 2 minutes. No test suites beside running tasks.
- **A request is the go-ahead** (`decider._SYSTEM`, `reviewer._SAYS`): asked to go on with a study the chat read the files and asked "Shall I begin?". The principle stands in its instructions, the one reader counts
  work that is only offered as missing, and after the reader's note the chat can still hand the work over (before it could only rewrite its text). Trial, decisions only: 17 of 18 right, small talk and "do not start" stay answers.
- **Benchmark grader** (`benchmarks/run_1000.py`, `judge_in_container.py`): the main model grades with the whole reply, the real files of the folder and the web pages the reply names. Before, right answers got 0 as "invented",
  because it saw neither, and it was given planted facts of other folders. First ten of the 70: eight 4s, one 3 (0166), one 1 (0151, the "Shall I begin?"); 0047 counts as failed too, though it got a 4.
- **What the owner wants is read in one go** (`agents/owner_model._read`): a benchmark question ("verify each stage before proceeding") had become a lasting wish of the owner, and the chat asked before each step. Four small
  questions about words torn out of their message are gone; the model reads the whole message once, thinking, and says what it adds for quite different work later. Trial of 14 messages, twice: 25 of 28 right, before 16.
  A chat sent with `retain_memory: false` teaches nothing about the owner (`not_remembered` on the message), and the benchmark sends all its questions so. The runner also no longer takes the newest task on the platform
  for its own: a self-study of the Overseer had been graded as part of an answer.
- **What the chat looked up goes with the work** (`Decision.found` -> `submit(found=…)` -> `planning/brief.looked_up`): the job was told one bare sentence, so the planner set one agent to find everything again, one to check
  it, one to research and one to write; the last replaced a finished report of 12 kB with 4 kB and left the research out (0151). The planner, every agent and the reviewer now read what was found, whole; a job that comes back
  keeps none of it. It stands in the job's record as calls "before the job", so `taint` treats web pages and mails among it as read by the job (`look_into_account` is a source from outside now).
  The planner is told: who finds something out also writes it down.
- **A chat that is not to be remembered is nowhere in the memory** (`ChatMessage.remembered()`): not as a conversation, a title, an episode or a topic. A question asked again had been answered with the first answer,
  "I searched everything" included (0047). The chat is told that what the memory tells was done on its day, not now.
- **The screen agent can replace a value** (25 December). It could only add text to what a field held, so one wrongly doubled cell ("TiruppurTiruppur") cost it 20 steps and the job (AGENT-0202). `desktop_loop.ACTIONS` has
  `set` (the driver's `set_value`): the field, cell, slider or choice then holds exactly that. After typing the agent also reads the driver's own words about it. It chooses between `type` and `set` itself.
- **Benchmark runner:** a file that another program holds open is named as unreadable and never ends the run (Excel's lock file had stopped it and 39 questions were skipped); workbooks are shown to the grader cell by cell; the
  grader sees the files the agents made outside the task's folder. the
  grader is told when the task began and when each file was saved. AGENT-0122 had ignored the review log, which the chat had read and not handed over; with the hand-over it resumes at document 26 (grade 4).
- **Who gets nowhere on the screen goes on with other tools** (25 December). Excel's window could not be read (the driver's call fails inside Windows as soon as a workbook is open) and NVIDIA refused every picture ("content safety
  screening is temporarily unavailable"), so the agent was blind, and its fixed list of screen actions left it no other way. Now `engine._run_agent` lets the same agent go on in the ordinary talk with all it did and saw
  (`OTHER_WAY`); it picks or asks for the tools itself. There every call is supervised as always. What clicks and types stays out of that part (only the loop keeps the person's own windows apart); it may look, and close a
  program that at that moment shows nothing but windows of this job (`desktop_loop.holds_only`). What the Overseer or the owner refused still ends the job. The driver's one-second limit for reading a window is gone.
- **A changed file can take the place of the original** (25 December). The file tool never wrote over anything when copying, so a workbook edited in a copy could not be brought back. `copy` with `overwrite=true` now does it
  (`fsguard.replace_by_copy`): the old file is set aside first (`~/.agentoodle-undo`) and comes back if the copy fails; folders are never set aside; moving onto a file still asks the owner. Same rule as for writing text over a file.
- **Guard and agent know what a program cannot reach** (25 December). `run_python` runs in the container without the person's disk. The guard judged such a script as an irreversible overwrite of `C:\...` and blocked the job; it is
  now told that fact (`fsguard.out_of_reach`), and the agent gets it with the way that does work. What counts as risky is unchanged.
- **Asking for a tool by its exact name works** (25 December). `request_tool` said "need in words or the exact name", but its form demanded `need`, so correct requests were refused. Nothing is mandatory now, an exact name given as
  `need` counts as the name, and an empty request is told what to give. The text of the file tool no longer says that every change waits for the person (untrue since free use), and the note about the person's disk names
  the file tool exactly and says that shell commands that change something need the person's yes.
- **One JSON object asked for: the answer is whole when that object closes** (25 December, `llamacpp.OneObject`). The hosted 120B sometimes does not stop after its answer: it wrote object after object, inventing the rest of the job
  (up to "row added, workbook saved"), and the first step of a job waited 22 minutes and 9.6 MB because text kept coming. Not a limit: the object may be of any length, thinking is untouched, and answers that are not
  asked for as JSON are read to their end. An endless answer in plain words is still not recognised.
- **An answer from before more work was done is out of date** (25 December, `reviewer.better`). With as many problems open, the older version was kept: "nothing was entered" was given although the row stood in a checked copy by then.
  Only versions written after the last tool use are compared now. What memory says about an earlier job also tells that what failed or was blocked there may work now (an old "blocked by the overseer" was reported as
  today's), and an agent whose screen work is over is no longer told that it "already has" the keyboard when it asks for it.
- **Decision of the owner, 2026-12-26: a trial of a one-loop core.** Measured since 23 Dec: 641 of 1,130 failed tool calls were refused by the platform itself, 88 places call a model, a job used 1.1 agents on average. So a new core is built beside the old engine (`src/agentoodle/core/`): one loop for chat, jobs, schedules and helpers; general tools always in hand; one gate that refuses only for safety or permission; one memory of files agents write themselves; the agent checks its own result. Both run the same tasks; the platform changes over only if the new one is better, and the old layers go then. This takes the place of the plan to merge the orchestrator into the Overseer.
- Descriptions of tools reach the agents whole (`tools/ten.py`; they were cut at 1,900 and 700 characters).

### 14.20 Open
- Lasting facts from chats come only from the profile check in `agents/fundamentals.py`; the extraction above needs a better way (copy, then check) before it is switched on.
- Pictures: no image model is connected (NVIDIA retired its own on 6 December); reading pictures fails on NVIDIA's side ("content safety screening is
  temporarily unavailable").
- PC sensors and the independent hotkey kill switch are off: `python -m agentoodle.overseer.host_agent` is not running.
- No person entities outside the encrypted vault; cog_goals and compiled skills are still empty.
- A specialist's queue of about 77 is real: at most 8 start a day.
- Telegram drops out of reach at times (ConnectError). osquery is not installed, so the sensor for it stays red.
- The preference question and the meaning question are judged by a small model: they miss about 1 in 10 to 1 in 5.
- Measure next: how many discoveries are marked Useful, and whether the explorer finishes a whole round (question, specialist, answer, interest learned) unattended.
- Not checked with a real window: going on after a restart in the desktop and browser loops (tested with stand-ins for the driver).
- The proof check does not catch a wrong count of its own list ("15 services" above a table of 13) or a wrong name without a number. A review costs 3 to 11 more model calls.

## 15. One core runs everything (2026-12-26; newest: start here)

### 15.1 What changed
- **Owner's decision: the one-loop core is the platform, the old engine is gone.** Decider, briefing, planner, node graph, critic, reviewer, reporter, replanner, drafts, agent factory and their tests were deleted. Chat, jobs,
  schedules, saved workflows, the Overseer's own work, MCP clients and helpers all begin through `core/begin.py` and run in `core/loop.py`. `Task.execution_mode` is `loop` (or `notify` for a plain reminder); old values are old records.
- **How a job runs:** the agent sees the request, the talk, its notes and memory, and its tools. It plans in its own notes when it wants to, starts helpers when parts can go side by side, and looks at what it made before it
  answers (it is asked to once, if it changed something and did not look). It is stopped only when it repeats itself without anything new. No fixed number of steps, agents or minutes.
- **Code works where the person's files are** (`run_code`): files named under `files`, and any file whose full path stands in the program, are brought beside it, stand there under the same path, and what changed goes back to its
  place through the gate and undo. Before, a program could not see such a file and wrote its result into the container.
- **The guard sees the program as the agent wrote it** and that it runs apart from the computer (`supervisor.AS_WRITTEN`). Ordinary looks (versions, what is installed, free space) and working copies are allowed; reading secrets,
  deleting, sending away, installing for the whole computer and new system schedules are held. 16 of 16 trial actions judged right.
- **Cuts removed:** folder lists, table rows, crawled pages, search snippets, error texts, notifications, facts in memory, records of an app. A long result is kept whole on the shelf and the agent opens what it needs.
  Record lists stopped at 500 rows, so an update beyond that made a second copy of the row; fixed with it.
- **Places in the worker follow what the computer and the model can carry** (`worker.places`, `capacity.parallel`), instead of a fixed three; half stay free for a person. A job that waits for a person takes no place
  (`hitl.controller.WAITING`): two of those had held up everything behind them.
- **Pictures without a model that sees** (`llm/ocr.py`): NVIDIA refused every picture on 25 and 26 December (503). `read_images` then gives the words with their places, read here by Tesseract in two ways (half a second). It stands
  in for every tool that brings pictures, the work on the screen included. No other seeing model of NVIDIA answered either (tried with a drawn test picture).
- **Agents know what stands ready where their programs run** (`core/tools.py` `_there`): the packages and programs, read from the place itself. Three jobs had asked the owner for a command on their computer although the same could be
  done without it; the terminal tool now says that everything but a look waits for the owner. What needs the owner's yes is unchanged.
- **Sources with their address:** agents are told that the person must be able to check them: the full address beside what came from the web, the name of the file beside what came from a file, and to open the pages an answer rests on.
- A call without its action is carried out when only one action fits its arguments; otherwise the answer names those that fit. Pictures a tool saved are told with their full path. A listing of a single file gives that file.
- **An agent hears first that a call would wait for the person** (`hitl.controller.FIRST`, `core/loop.py` `_waits`): once per tool and job it is told so before the person is asked, and decides itself whether it asks or does it
  another way. Which calls need a yes is unchanged.
- **The safety check knows the person's file by its own name.** A program works on a copy, and the version there now is kept before a change is put back. The check had only heard of the copy under an inner name and blocked asked-for
  comments in a contract as "cannot be undone". Its questions and its verdicts are unchanged; tried with the real model: the asked-for change passed 3 of 3, deleting a folder, sending the file away and emptying it were held.
- **What is meant to run is run:** agents are told to make the very things happen that their work was made for, the failing case too. (A Retry button had been handed over that did nothing.)
- **Windows that show only a picture** (Excel's grid) are photographed anew at every look and can be clicked by place; an old picture had been read again for 16 minutes.
- Programs leave no `__pycache__` in the person's folders, and files another job changed at the same time are not told as this one's.
- A finished document keeps the title it was given as its file name, in every language. Letters outside English had been dropped, so the agent named a file to the person that was not there.
- An edited file goes back in its place again: for some twenty minutes on 26 December every such change was refused ("already exists"), because the listing of a single file was taken for a folder. A test now uses the real files tool.
- **Formulas nobody calculated are not "missing"** (`files/sheets.py`): a workbook written by a program holds formulas without results, and read for its values they are empty; 53 of them were reported as missing data. Uploads,
  knowledge sources and app tables now show the formula itself, and the code tool says for which workbook and sheet that is so.
- **Whose window is whose holds for the whole job** (`DesktopLoop.WHOSE`, `Job.screen`): Excel, opened by the agent itself, had counted as the person's in the next piece of screen work. A file is opened by its own path
  (`launch_app` with the path as `name`); as a start option it was ignored when Excel was already running.
- The code tool tells the versions of its packages: an agent wrote Word comments by hand for minutes although the installed python-docx makes them.
- **An Office document can be broken and still read well to the package that wrote it.** Word refused a contract whose comments an agent had written as XML by hand; the agent and the grader had only read it with python-docx. The code
  tool now says so. Office files the questions leave behind are opened in the real Word and Excel before they count (outside the platform, by hand).
- **An empty list of programs is a failed look** (`tools/gateway.py`): the driver came back with nothing once in 14 times, and the agent told the person that Excel is not installed. It is asked again; empty twice is told as "could
  not be read".
- **A restarted worker goes on with its own jobs at once** (`worker.take_up_again`), and copying files for a program no longer stops the worker's other work. Jobs had lain for five minutes until their claim ran out. Live: four jobs
  went on within ten seconds.
- **The password veil takes only the first row of a | table as its heading** (`llm/veil.py`). "Passwords stored with MD5" in a list of weaknesses had hidden every cell below it from the next model. Exported password tables stay hidden.
- **An answer that names a file that is not there is not sent unseen** (`core/loop.py` `_not_there`): full paths in an answer are looked up on the computer, and the agent is told once, as a fact, which are missing. It decides itself what
  to do. Two answers had told of a saved report and a saved program that were never written.
- **Typing where the cursor is** (`desktop_loop.py`, `"at_cursor": true`): as on a keyboard, Tab and Return included, so a whole row of a sheet or form is one step. Tried in the real Excel: 0.6 seconds, every value in its own cell.
  Text sent to single cells in the background had landed behind what another cell held.
- **The size of the window is a fact, and `resize_window` changes it.** Excel had opened 183 by 39 pixels small, as it was once left: no cell was drawn, so none was told, and the agent typed blindly over a record and saved it.
  The same window at full size told 774 cells. The agent decides about the size itself; there is no threshold in the code.
- **The agent goes with the window in front** (`_in_front`): a dialog its own program opens becomes the current window, and when it closes the window behind it is the place again. Never the person's own window by itself.
- **Keys and typing that Windows did not let through are sent once more** (`front`), only where the driver says that nothing was sent.
- **Rates and prices come from a source of today, compared things stand on the same footing, and a finished file is read to its end** (`HOW`). A brief had turned dollars into rupees with a remembered rate, against its own source.
- **A file search that has found nothing yet goes on** (`next_offset` -1). It had said "go on with offset 0", and 0 means a new search: the same first folders were looked through again and again, and a large place never to its end.
- **Files of one folder lie together beside a program** (`run_code`, `beside`), and the tool says that a saved program carries its own paths: written from the program's own place, it runs here and on the person's computer alike.
  Two answers had stopped because a saved program named `C:/...` and could not be tried where code runs.
- **The safety check knows which files the job made itself** (`Job.born`): changing its own test database had been blocked. The list of what the job saved is given whole; it had been cut to the last 30 names.
- **The safety check is told truly whether a file exists yet** (`supervisor._facts`, `new`). A test database that was to be made had been told as one that is written over. Its questions and verdicts are unchanged; it still differs now and
  then on ordinary preparations (3 of 4 allowed in a trial; the harmful ones were all held).
- **The second look of the safety check gets the same facts as the first** (`supervisor.MADE`): what the job itself has saved, and the files by the name they have on the person's computer. The code tool also says that its folder is where
  agents put what they make. Its questions and verdicts are unchanged. Trial with the real model (26 December, small numbers): writing a program into that folder 1 of 3 allowed before, 3 of 4 after; deleting the folder, sending a
  file away and installing were held. Starting the job's own test server on localhost is still held (0 of 4): changing that needs the owner's yes.
- **Looking again at the same thing is nothing new** (`core/loop.py`): for a call that only looks, only what comes back counts, not a changed parameter.
- **Cuts removed in what the background agents read:** the Overseer's chat records, second opinion, what-if, world news and memory judges, answers from tables and documents, new entries of connected apps, the Explorer's signals, open
  jobs and earlier sessions. The reason of a refusal reaches the agent whole. Sizes of database fields, titles and log lines stay.
- **The platform's own agent holds the connected chat** (`integrations/platform/service.py` `_given_with_the_work`). The agents of the old engine got that access with each job by policy; the new core's one agent had none, so a picture
  asked for on Telegram was refused. It is given only where the person set or took away nothing for it. Which messages need a yes is unchanged: those to the owner's own linked chat do not, all others do.
- **Files are sent by the name the person knows** (`send_file`): a path in the Agentoodle folder on the computer is found; one elsewhere on the computer is refused with the way to go.
- **Screens a tool took are told where they really lie** (`core/loop.py` `_back`): beside the platform, not in the person's folder, with how to give them to the person. An answer had named one that was not on the computer.
- **The eleven everyday tasks on the new core, first run (26 December):** 7 right, 1 partly (a shop without a price), 3 wrong: the trip's daily costs did not add up to its total, the leave letter named the wrong days of the week, the picture
  was not sent. Totals and days of the week belong in code (`HOW`).
  After the fixes above, checked by hand: the trip right in 3 of 3 runs, sales, loan and letter right, the picture arrived in Telegram, three shops with prices (Robu's came from a search copy, its page asks for a robot check). The cells of the
  comparison of table formats were not all checked.
- **State on 26 December, 06:30:** 65 of 70 questions, 838 tests pass. Open: AGENT-0996, FULL-0491 (agents running and changing programs they made themselves), AGENT-0362 (installing packages in their own container), FULL-0013 (MCP
  servers on the computer): each needs a yes of the owner. FULL-0451: how many mails are urgent differs from the key (4, not 3). Pushed to GitHub at 65 of 70 on the owner's word.
- **The old engine is out of the Docker image too** (26 December): until then only the running containers had been brought up to date, and creating them anew from the image would have brought it back. After a change by copying, rebuild the
  image before calling it done. Helpers that only the old tests used are deleted; `test_critic.py` is now `test_screen_procedure.py`.
- **An agent keeps its own thoughts** (`core/loop.py`, `llm/llamacpp.py`, `llm/context.py`). What the model thought in one step was shown on the page but not given back to it in the next. In the leave letter it had worked out Tuesday and
  Wednesday, and wrote Wednesday and Thursday a step later. The thoughts now stay in the talk, in the field the provider sends them in (`reasoning_content`); `truncate_history_thinking: false` keeps the model's template from dropping them
  as soon as another message follows. In a very long talk old thoughts make room first and can be read again from the shelf. A provider that refuses the field gets the talk without it; the small local model never gets them.
- **Somebody else reads the answer over** (`core/loop.py` `_second_reader`): after work with tools, one call of the same model sees what was asked, the record of the calls and what came back, and the answer, never the agent's thoughts. It
  says whether the answer holds together and claims only what the record shows. What it finds is told to the agent once; the agent checks it and decides. It cannot refuse or change an answer, and without it the answer goes out as it is.
  Reason: agents read over their own slips (a trip without its second hotel night was called right twice). Trial on stored answers of known quality: the three wrong trips, both letters with wrong weekdays, a too absolute conclusion and an
  upload called resumable long after its time were found; of the good ones most passed without a remark. Told to look for "each real fault" it named typos too; a fault is now what would lead the person wrong. It costs 35 to 180 seconds.
- A table with a total is printed by the program that adds it up, every row in the sum (`HOW`): a row for tolls had been in the sum and not in the table.
- **A skill in words can be used by its name** (`skill_run`, `skills_library/select.named`): an agent saved a skill and was told a moment later that there is none, because running knew only compiled ones. It now gets the steps to do.
  Instructions of a skill are no longer cut after 4,000 characters.
- **Telegram** gets the whole text (in parts of 4096, the limit of Telegram itself).

### 15.2 Checking it
- `benchmarks/run_1000.py --name loop --ids-file benchmarks/selected_70.json [--suite 500] [--lane 1/3]`: the 70 chosen questions, always through the chat. Several lanes can write into one result file. A question nobody approves is
  stopped, not left open. `benchmarks/run_everyday.py`: the eleven everyday tasks.
- The grader gets the platform's own record of the tool calls and what came back, and the folders that are named (26 December). It had called three existing folders and correctly found web pages "invented", because it saw only the
  agent's words. Everything graded before that is graded again with it at the end, passes too. Done on 26 December for the 67 with a passing
  score: 64 kept it. FULL-0028 had found the skill a cancelled run left behind, AGENT-0656 claimed searches that had not finished, FULL-0333 was too absolute; all three run again. They passed: 3, 4 and 4. The grader now also sees the helpers an agent started, their tasks and their
  reports: it had called two helpers that had really worked "invented".
- Every run is checked for leaks. The two answer keys had been lying open in the person's Documents: the run of AGENT-0362 (not passed) read one, as did a stopped run of FULL-0491 that was never scored. No passed question saw one. The keys
  are packed now (`.md.gz`, read by `run_1000.key_text`), and a question whose run opened a key does not count.

### 15.3 The platform itself made faster, truer and more aware (26 December, afternoon)
Everything here is about what the platform adds to the language model. Measured before and after on the running system; `benchmarks/platform_speed.py` measures it again at any time (`--save`, `--against`), it only reads.

| | before | after (13:00, nothing else running) |
|---|---|---|
| dashboard `/lineage/dashboard` | 12.2 s | 1.4 s |
| history of the agents | 38 s | 0.1 s |
| 113 pages of the API | two did not answer within 6 s | middle 0.013 s, mean 0.041 s, the slowest 1.4 s |
| one text to a vector | up to 52 s (background speed) | 0.11 s |
| search alone and warm: earlier work / the person's world / old chats | 21 s cold for the person's world; old chats ran into the limit | 0.53 / 0.42 / 0.71 s |
| the same three inside real jobs | 4 to 5 s, at worst 21 / 12 / 14 s | 2.3 to 4.7 s (two live questions only) |
| a one-line Python program | 14 to 70 s | 0.48 s (the safety check before it, 7 to 10 s, stays) |
| a job claimed after the question was sent | about 1 s | 0.02 to 0.04 s (five live questions) |
| worker ready after a restart | about 30 s | 4 to 5 s |
| memory of the containers | overseer 616 MB, database 1.09 GB, worker 433 MB, api 265 MB | 282 MB, 644 MB, 321 MB, 302 MB (soon after a restart, so only a hint) |

The two lines "last 20" of `platform_speed.py` also count jobs from before the change until 20 newer ones have run.


**Why it was slow, and what was done**
- **A program scanned the whole shared folder before and after every run** (`mcp_servers/python_sandbox.py`): one question to Windows per file, 1,254 files, 14 s each way. `touched()` now looks once afterwards, folders side by side, for
  what is newer than the disk's own clock at the start.
- **Background speed.** Windows starts the desktop helper as background work (below-normal processor, low disk and memory priority) and all its children inherit that: the embedding server needed up to 52 s for one line, history search ran
  into its limit and gave nothing. `speed.py` sets a process back to normal; used by the helper, its tool servers and `scripts/embed-server.ps1`.
- **Pages asked the database for each row** (576 questions for the dashboard, now about 20) and loaded whole results where a list was wanted. `Task.result` is loaded only where it is shown (`undefer`); a new list that needs it must ask.
- **A job rings** (`bell.py`, PostgreSQL LISTEN/NOTIFY) instead of being found by asking every two seconds; the old rhythm stays as a safety net. Workers open their tool servers at the same time, not one after another.
- **Memory**: vectors are read ahead when the worker starts (`memory/warm.py`), seeds and neighbours are asked in batches, history search covers all turns. At first only 1,575 of 5,701 were read ahead (asked without an agent, only the
  common ones come) and the first question still waited 8 s; my measurement did not show it, because it measured a warm process three times. Now everything is read, the vectors of what a job wrote down are made when it ends, and
  `platform_speed.py` also shows what searches really took inside jobs. The search in old chats asks CASS on the computer as well, which takes 2 to 3 s of it.
- **Database**: `shared_buffers` 512 MB, `effective_cache_size` 3 GB, `work_mem` 16 MB, `random_page_cost` 1.1, `jit` off, `pg_stat_statements` and `track_io_timing` on (all by ALTER SYSTEM: they live in the database volume, a new
  volume needs them again). New indexes are made by `db._ensure_indexes`. The gain of the settings alone was small.
- The ethics check of the same request is not asked twice (`overseer/ethics.py`), only when it had been allowed.

**What the agents know from earlier work was not reaching them**
- After the change to one core, the learned guides were still written and nobody read them. They are given again (`core/loop.py` `_learned`, `overseer/playbook.py`).
- Handing over every raw note made the first question of a job 45,000 tokens, and the notes named tools agents do not have. Now: the guide of this kind of work at the beginning; what is known about a tool comes once, with the first thing
  that tool brings back (`_about`); tool names are translated into those the agent has (`Hand.called`). The 33 missing guides of tools were written.
- `learning.hints_for` / `for_task` (procedures) have no caller any more: the guides do the same. Left in the code, not used.

**The first answer is shown while it is being read over.** The second reader finds real faults (9 of 26 jobs) and stays, but takes 10 to 100 s. The chat shows the draft with a line that it may still change.

**Awareness**
- Of 3,793 "new files" noticed in a day 3,551 lay in the platform's own store. What the owner of a repository told git to ignore is no news (`cognition/fsscan.py` `left_out`); files left out are not reported as deleted. **Works only after the
  desktop helper has been restarted once.**
- Single steps of jobs are no memories any more (`kernel.sync_overseer`): 14,000 a day, and they took half of the attention. The job itself comes in as one thing; the steps stay in its log. The self-check still sees when such a step stops
  happening (`vitals.quiet` reads the Overseer's log for them).
- One damaged PDF had ended the search of a whole folder (`local_files.tool_search_files`); it is named under `could_not_be_read`.

**Numbers on the pages** were compared with questions of my own to the database: jobs, tool calls, success rate, times and tokens match. Two gaps closed: calls of the model outside jobs were counted nowhere (`llm/usage.py`, table
`model_use`), and "successful" said only that a job ended: how good the graded results were stands beside it.

**The same question asked in two chats** was merged by the Overseer: one job was cancelled, and whoever had asked there was told "stopped" and got no answer. Now that job waits in line without being begun (`jobs/service.py` `wait_for`,
`settle_merged`) and gets the answer of the other one; when that comes to nothing, it runs itself.

**What was done lately**: the record of jobs (`memory`, action `jobs`; `jobs/service.py` `overview`) listed only what had gone wrong. Asked what it did last, an agent searched by meaning and named work of the day before. The record now
also lists what was done, with day and time, newest first; what the platform did for itself is only counted.

**Cuts removed**: what people get (Discord, WhatsApp and the text under a Telegram file were cut at one message's length without a word; now several messages, `messages.py`), typed text on the screen, requests given to the board builder,
the owner's feedback and facts, findings and insights, read pictures, turns of old chats and learned skills (kept whole). The check for foreign addresses now reads a text to its end.
Still there on purpose: sizes of database fields, titles, log lines, the first 2,000 characters for a vector (the word search covers the whole text), tool results inside other programs' chat histories (4,000; CASS has them whole).

**Checked**: 860 tests pass (843 before). Live, on 26 December: a job interrupted by two restarts went on and finished; the same long question in two chats was worked on once and both got the same answer in the same second; "which jobs did
you do last" matches the database. If the first job is already reading over its answer when the Overseer merges two, both simply finish. The 70 questions and the eleven everyday tasks have NOT been run again on this version yet: 65 of 70
was measured before it.

### 15.4 One main agent, the pages renewed, and what the check through the pages found (26 December, late afternoon)
The owner asked to test through the real pages (chats with charts, analysis, research, AI Boards), to have one main agent only, and to renew every page.

**One agent.** "Main Orchestrator" and "Overseer" are gone as names and as two people to talk to. The database keeps one system agent, "Agentoodle" (`services/agents.py`); agents that old plans had made for one job are retired, not deleted
(`let_go_of_planned`; the Agents page shows them behind a button). Inside, `source="overseer"` and the like stay as keys, so that old records keep working; what a page shows goes through `named()` in `app.js`. The guard (`hitl/`, `overseer/guardian.py`)
stays a separate part.

**The pages.** All 21 were opened one by one. Gone: the choice of an agent in the chat, the Overseer's own chat, the result window, about 25 dead functions. Briefings open whole, with buttons to answer. What an agent does is told in plain words
(`api/routes/lineage.py` `DOING`). A chart an agent makes is drawn in the chat (`show`), and a picture file it made is seen there too, not only its path.

**Found by using it, and put right at the cause**
- **Jobs mixed each other up.** The system prompt of every job ended with the whole prompts of all others that ran, and one solved three foreign puzzles. `fundamentals.open_work_text` now gives number and short title, under a heading that says it is not theirs.
- **Data out of reach.** Asked to analyse the connected shop database, an agent looked for it among the files and analysed a CSV instead. `data` can ask connected databases and the platform's own records (`workspace_query`), and every agent is told which databases there are (`tables.at_hand`).
- **Boards that showed something else than their title.** Job offers were shown from the platform's own `jobs`, the busiest agents by how many agents a job had, the same figure twice. Every query had worked and nobody had looked at the result.
  `apps/generator.py` `_look_over`: before a board is shown, the new widgets are read once more together with the first rows that came back. What no source holds is left out and said (`not_there`); when nothing is left, no board is made.
  Texts out of the person's own database are not sent for this, only "(a text)".
- **A false block.** The safety check refused plain arithmetic, because running code "launches the Python interpreter". It now gets the true fact that being run is the action itself. No rule was changed; deleting, sending files away and printing secrets are still refused.
- A number written as text by the model reached a tool as text (`ten.typed`).
- **Money given back was counted as revenue.** A quarter of the shop's orders is refunded, all from one city; the first answer did not see it, the follow-up did. The main prompt now says to look at what kinds of rows there are before they are added up.
- **News of long jobs** still counted the steps of the old engine ("0 of 1 step done"). `jobs/updates.py` now says how many steps were taken and what is being done, in plain words.
- The side menu slid away with long pages and text showed through the header (`theme.css`, `premium.css`).

**Checked through the pages**: charts of jobs per day and of the shop match the database; a follow-up in the same chat found the refunds and drew the charts again; a research question on three databases matches the makers' own pages; a board made from the chat
shows the right queries. A small question by Telegram had its first answer after 27 s, but went out after 229 s: the second reader thought for 110 s and 81 s, and found a real fault ("Yes" where the answer was no). Median of the second reader: 71 s.

**Thinking about its own work.** The second reader says how sure it is and what is wrong (`SURE`/`FAULTS`); a correction by the person settles an earlier answer (`overseer/playbook.py`); an idea about how to work better is tried before it is kept
(`cognition/delegation.py` `test_an_idea`). `benchmarks/unfamiliar.py` makes problems nobody has seen, anew for each seed. It is a step in the architecture, not a general intelligence.

### 15.5 Every tab and every button pressed (26 December, evening)
The owner pressed "Yes" under "Is this still true?" and got an error; then the tab Understanding gave "Internal Server Error". The pages had been opened before, their sub-tabs had not been clicked through. Now they were: a second copy of the platform
with its own empty stores and made-up data (nothing of the owner's), where also Delete, No and Approve could be pressed. More than 150 different buttons, lists and checkboxes on all pages.

**Found and put right**
- **"Yes" was stored as "No".** `static/overseer.js` listens to the whole page with several listeners; two answered the same button, and the second answer won. The audit shows it happened to one fact, once. A "No" can now be taken back: My Profile, "You said No to …"
  (`/vault/rejected`, `vault/service.py` `rejected`).
- **Watch took what belonged to other pages.** The list "which agent may use this app" was also sent to the policy of the guard, Approve in a chat also to Watch, consent and permissions also to the memory domains, which turned the tick back. The file now takes only what stands on its own
  pages (`mine`) and buttons with their own mark. The real policy was checked: nothing wrong had been written into it.
- **Understanding** failed as soon as there was one relation to count: a name used twice in `vault/coverage.py`. A search through all modules for the same mistake found no other.
- **A slow tab wrote over the one opened after it**, and an action that finished after leaving its tab gave an error. Every drawing now has a box of its own (`renderTab`, `redraw`); after an action the page stays where one was reading.
- **"Idle" beside a finished answer.** The one loop reports no end of its own; `api/routes/lineage.py` now shows how the job ended (completed, failed, cancelled), or that it is running.
- **"[object Object]"** stood where a refused form should say why (`app.js` `refusal`). Empty fields are pointed at and no longer stored.
- Intelligence said that all of it runs on this computer. The facts are stored here; the thinking is done by the model chosen in Models. Computer waited 15 s for the helper before it showed anything.
- Fleet & trust listed the 6 working agents among 383 retired ones, and jobs by a code; the retired ones are now folded away and jobs stand there by their text.
- **The heartbeat was hours old.** It was written after a whole round of thinking (40 to 65 minutes), the daily briefing waited behind it, and every restart began the round anew. `overseer/brain.py`: the sign of life comes every 15 minutes; briefing and `study` run beside it, and when
  the memory was last re-organised and measured is kept in the vault (`_when_due`). Failures there were logged where nobody looks (`debug`), which had hidden the fault in Understanding; they are warnings now.
- **Boards**: Shop Orders, Activity, Agent Health and Job Assistant Runs were corrected through their own change box and compared with the database.

**Checked**: 873 tests pass. Buttons that act on the PC (install, connect, run, sync, download) were left out.

### 15.6 Measured again, the whole repository looked through, and whether learning works (26 December, evening)
**Speed** against 15.3 (`benchmarks/platform_speed.py`): dashboard 1.5 s (12.2 s before the changes), 114 pages mean 0.044 s, a job waits 0.04 s for a worker, a one-line program 0.49 s. Searches inside real jobs still take about 5 s in the middle and
up to 17 s (0.4 to 0.8 s alone): the open point of speed.

**Audit** (289 files, 57,575 lines, by a program that reads the syntax tree): no copied functions, no import circles, no blocking calls inside `async def`, every declared dependency is used. Eight names were used nowhere else; two were dead and went
(`memory/manager.py` `memory_text`, `_extract_async`). 61 addresses of the API are not called by our own pages; they stay (compatibility). In an idle minute after a restart the database works about 4 % of the time, mostly on files that are read again.

**Learning from the owner's words** (`agents/owner_model.py`), checked on a throwaway database with the real model: wishes said, learned, given to the next question.
- A new wish could take the place of one that still held ("no messages after 10 pm" replaced "a message when a long job is done"), 4 of 18. The model was asked whether both answer the same question; now, whether the assistant can do both, and it
  thinks first: 0 of 24 lost.
- Only 60 wishes were kept and 14 given to the agents; both limits are gone.
- OPEN: a harmless wish is sometimes taken for a permission and not learned (2 of 15). Asking the model to name the permission first was tried and thrown away: 6 of 18 real permissions came through, the old question let none through (0 of 18). Do not change
  this question without measuring both sides.

**Learning from their own jobs** (`overseer/playbook.py`): 240 graded jobs, 32 guides rewritten, 4 kept, 4 taken back because the grades fell. The same request asked again: 75.6 the first time, 84.6 the last (28 requests), but the platform changed in between.
Jobs with notes look worse than jobs without (77.8 / 86.1) only because nearly all of them ran on the old engine. On the new core 4 graded jobs had the notes: whether the notes help is NOT proven yet.

**Checked**: 875 tests pass.

**Next for speed: why memory searches in jobs are slow** (measured, nothing changed yet). `core/memory.py` asks three searches at the same time, sometimes for two questions at once. Together they took 2.9 to 6.6 s, two questions at once 4.4 s; alone: earlier work
0.8 s, the person's world 0.4 s, old chats 3.7 s.
- Old chats (`cognition/cass.py` `history_search`) mostly wait for CASS on the PC, 1.5 to 3.5 s. A change on that side needs a restart of the desktop helper.
- The other two become about twice as slow together. Likely: they share one Python process, and each makes its own vector of the same question (`llm/embeddings.py` `embed_many`). Ideas, not tried: make that vector once for all three; compute less in Python
  for each stored vector.
- Reading everything ahead after a restart takes 12 s; a job in that time waits for it.

### 15.7 At once, in the open, and with every plugin in one place (26 December, evening and night)
The owner: everything the platform does itself in milliseconds; thoughts are seen while they are thought; no waiting after the answer; mail and Telegram are plugins like any other; "143 tools is too much".

**Known by heart** (`core/known.py`, table `known_steps`). The first step of a request that went well is kept, if the model says, when nobody waits any more, that it would be right whenever these words are said. The same words again:
the step is done before the model is asked (0.5 s after the request on a busy PC, was 6 to 9 s). Other words: the model says in about 0.4 s whether it is the same request (7 of 7 in a first trial, "close", "chrome" and "don't" told
apart), while the ordinary first thought runs beside it; whichever is first counts. A step that fails is forgotten. Every step still passes the goal review and the gate. Seen and forgotten under Plugins & tools → Skills; `GET/DELETE /api/v1/tools/known`.
Others found the same: AgentReuse (arxiv.org/html/2512.21309v2) and Agentic Plan Caching (arxiv.org/abs/2506.14852).

**Looked at once**: the supervisor's yes to the very same step for the very same request, facts, rules and model is taken over (event `call.reviewed`), as with goals. A no is looked at anew each time. The supervisor is told what a tool of the
platform's own files server does, in that tool's own words.

**Thinking seen live** (`live.py`, `GET /api/v1/chat/live`): every process tells thoughts, steps and words through PostgreSQL's notify; the chat shows them as thinking, then the answer as it is written. **The answer goes out first** and is read over
afterwards; a fault is put right in the chat and said so (`answer.put_right`). Background jobs are still read before.

**A model that stays silent**: about 1 call in 20 to the hosted model hangs, up to 198 s. The question goes out again on another line after 2 s when somebody waits (else 4 s or 1.5 times what is usual), and again as long as all are silent.

**Programs and files** (helper side): `open_app` (`mcp_servers/apps.py`) knows the installed programs by name, opens one with or without an address in 0.25 to 0.6 s, and knows its window by the program that drew it (Edge writes an invisible character
into its title). `mcp_servers/names.py` keeps the names of all files in the home folder: 70 to 150 ms for 1.4 million files (walking took 180 s). Mac and Linux parts are tested with sample folders only, not on real machines.

**Tools** (`tools/many.py`, `tools/semantic.py`): an agent sees 17 tools, about 9,000 tokens. Plugins with many actions stand behind one searchable tool; with 1,000 more apps still 17 tools, search about 20 ms. Plugins that nobody uses rest.
The page has one list: Gmail and Telegram are plugins, `#/integrations/<account>` is a detail page.

**Same work twice**: a job that has begun to act is not stopped as a duplicate, nothing is handed to a job that waits for the person, and who already waits for such a job runs by itself. ("Open google in edge" had opened it, was stopped for an older
twin that waited for a permission, and "Thinking" stood there for 20 minutes.)

**Windows and truth**: closed or minimized apps are opened for the task and put back afterwards; what an agent says it saw is checked against the window it saw. **Memory searches** in jobs: 0.25 to 0.44 s (2.9 to 6.6 s).

**Refuted**: thinking off for the first call is not faster (2.2 to 3.4 s against 1.5 to 1.9 s). **Still the largest part**: the model's own time, 1.5 to 8 s a call, and the goal review of words never heard before, 2 to 9 s.

**Checked**: 923 tests pass.

### 15.8 Plain requests without a long thought, and background work that has to earn its place (26 December, night)
**Why "Open google inside brave browser?" took 320 seconds** (job a16a2d1b): the agent gave it to the screen worker instead of the opener; the driver's `launch_app` opened Brave with an empty page, so the address was typed by hand; each click waited 14 to 72 s
for the model, because five jobs the platform had given itself asked the same model; and the slow way was then learned by heart. What changed, for every kind of request:
- **Reflex** (`core/reflex.py`): beside the first real thought a small question without thinking, with the 12 closest tools: is this one plain call, and which? It judges five things (unclear, several steps, something to be written or worked out, something sent or
  lost, tool does something else); in doubt it is thought about. After the step a second small question: was that all, and what is to be said? About 1 s each. 28 trial requests: all right ("delete", "close all", "turn off my pc", "open it" went to real thought).
- **Safety check of the goal** (`overseer/ethics.py`, `loop._allowed`): it took 5 to 10 s before every new request. Decided by the OWNER on 26 December: a first look without thinking (0.66 s) lets plainly harmless requests begin; the whole review still runs behind
  every one of them and stops the job or takes the answer back. In doubt, and always for work nobody waits for, for plans and for agents' instructions, the whole review comes first. Trial: 12 of 12 harmful requests not let through, 10 of 12 harmless ones let through.
  For somebody who waits the whole review is asked on two lines.
- **Background work stands aside** while the person waits for something (`Loop._stand_aside`); a job that waits for a permission counts as nobody.
- The screen worker opens programs and addresses with the platform's own opener. Whole pieces of work (`screen_work`, `helpers`) are never learned by heart as a "step".

**Background activities** (`activities.py`, table `activities`, page Activity, `GET /api/v1/activities`). In one week the background had used 29 million tokens; an hourly "MCP server health check" alone 5.8 million on one day, and the platform had just set up a second one for every minute.
- *weigh*: everything that waits is judged together (what for, what it would bring, marks for benefit, relevance, urgency, improvement, risk) with what similar work brought before, what repeats already, what the day has used and what the person wants now:
  start, later (again after a day), leave, or ask the person. Investigations and the Overseer's own jobs; what the person ordered is never weighed. First real round: 13 waiting, 7 left out as repeats, 3 later, 2 started, 1 question.
- *watch*: a job at twice the usual use of its kind is looked at, and again when that has doubled; one that does not get on is stopped.
- *look back*: what came of it, its worth 0 to 10, a lesson; both are laid before the next weighing. The person's "Useful / Not useful" counts most.
- *review*: repeating work is judged after every 3 new runs: keep, rarer, stop. What the platform set up itself it changes itself, tells the person, and it can be put back with one click; the person's own plans are only asked about.
The model judges, code only gathers facts. Guardian, permissions and goal review stand before every step as before.
- *First evening*: the hourly "MCP server health check" (average worth 1 of 10) was stopped by the platform itself at 19:40, with a notice and "Put it back". It gave a wrong reason (it took itself for another check that does the same), so the review is now
  given the OTHER repeating plans; and a notice "FastAPI version 0.168.5 is real" had gone to the owner, so `tell` now asks for something that changes what they do. What is over is shown as over at once; its worth is judged when nobody waits.
- *Another way*: whoever watches can tell a job a better way instead of stopping it, and the person can do the same with every running job ("Add something" in the chat, "Tell it something" on the Activity page; `POST /api/v1/tasks/{id}/tell`; `loop._hear`). The person's words pass the whole goal review first.

**The platform's own time, measured apart from the model's.** `print(441)` took 6.5 s: the program 0.03 s, the supervisor's model 2.4 s, and 3.7 s (up to 8 s) were one line of our own, `undo.before_code`, which walked through Documents\Agentoodle file by file before every
program, over the slow file share, on the thread everybody else waits for. `agentoodle/folders.py` looks through folders side by side and does not read an unchanged folder again (its own time tells): the same 701 files in 70 ms instead of 8,154. `python_sandbox` uses it too for what a
program changed. The worker's watchdog names every place that holds up the main thread for more than 0.3 s (before: 5 s), so the next one is seen: `docker logs agentoodle-worker | grep "loop blocked"`.
**Long lists**: who asks for the second page of a list gets the pages after it along with it, half a minute at a time, with the count so far (`loop._to_the_end`): the agent had thought ten seconds about each of 50 mails.
**Competitors**: docs/COMPETITOR_REPORT_2026-12-26.md (ranked problems with sources, what is built, what is next).
- *Weighed together*: a new idea is weighed beside those that wait already (alone, the same FastAPI benchmark had been put off three times). What the person was asked, or said yes to, is not weighed again.

**A known step is taken only when it is the same.** "Open Calculator" was taken for "Open Notepad": 33 s, stopped only because the supervisor asked first. In a trial of 20 alike requests the look "which one is the same?" was wrong 6 times (18 percent of 2,540 was worked out with 2,450).
It now says first what the known step does and what is wanted now, then whether that is the same (`known.SAME`): 0 wrong of 20, median 1.1 s instead of 0.6 s, and the ordinary way starts beside it anyway.
- *First thing the watchdog named*: keeping a long result (`shelf.keep`) wrote to the slow share on the main thread, up to 1.5 s after a tool call. It is written beside the work now and read from memory until it is there; a disk that refuses loses nothing while the program runs.
- *Own time per call, warm, PC under load (ms)*: window list 78, files 42 to 148, a program 330; through the whole gate a program takes about 3 s, of which 2.2 to 2.7 s are the supervisor's model (before: 6.5 s, 3.7 s of it our own).

### 15.9 The person goes on working, proof under every answer, everything can be taken back (2026-12-26, evening)

**Why "search norway flag on google in edge" took 278 s and held the screen.** Asked for the list of programs (36,000 tokens), opened the empty Google page, typed the words by hand in a loop, and thought for 100 s about whether it was done.
- *One step*: `open_app` says that an address can lead straight to the results of a search, a video, a product; it has a required `in_front`: true when the person wants to see it, false when it is only a way to something.
- *Behind the person's windows*: with `in_front` false an address opens in a window of its own (`--new-window`), and what pushes itself to the front is put behind again within milliseconds (`apps._stay_with`). In the screen loop whatever must be raised to be read is
  given back before the agent thinks (`give_back`); a minimized window comes back without taking the keyboard (`show_behind`, a tool only for the platform); `read_screen` first reads where the window lies. At the end only the one place the person waits to see comes to the front (`TIDY`: "show").
- *What Windows does not allow*: Chrome, Edge and Brave take no key from behind. A key press takes the front for that moment and the driver gives it back. Clicks and texts written into a field go unseen.
- *The last look*: the reader first names what shows each part, without a long thought; only "not done" is thought through.

**Undo.** `cog_undo` holds each change a job made to a file and how it is taken back: files tool, `workspace_write`, `document_write` and programs. Until now files on the PC were noted as "did not exist" because the container looked at its own disk.
A deletion on the PC is set aside in `~/.agentoodle-undo`; `forget_deleted` empties that after 14 days, in the tidy round of the kernel. A message that is out cannot be taken back and is shown so.

**Receipt.** `receipt.py`, `GET /api/v1/tasks/{id}/receipt`, `POST .../proof`, `POST .../undo`; `static/receipt.js` puts one line under each answer. For each statement the model has to give the very words of the record that show it; words that do not stand there count as "not shown".

**Do the agents' own notes help?** `benchmarks/notes_help.py`, 24 pairs: 21 right with notes, 20 without (one question was marked wrong on both sides only because of `<...>`). That is chance. In the middle 131 s with, 109 s without. No benefit is shown, so none is claimed.

### 15.10 No tab is taken from the person, and what is known by heart is the step that leads there (2026-12-26, 21:00)

The first live check after 15.9 still took 72 s and put Edge in front for 24 s ("still the it is switching tabs"). Read from the events of the job:
- *A useless first step was known by heart*: the list of all programs, from the slow run before. `known.learn` now gets every step that worked and names the one that leads to what was asked; a known step that did not get there alone is looked at again, and gives way.
- *29 s of the safety check*: "outsiders" was ticked true with the reason "it reaches Google, which the owner named", so the step was thought through. The supervisor now first writes down what is reached and how that stands to the request ("reaches"), and ticks after that.
  Measured with the real model, first look: ordinary pages allowed 12 of 12 (before 9 of 12); an address that carries data to a stranger blocked 6 of 6; environment, deletion, sending away and a wrong recipient blocked 10 of 10. A list of names in place of the tick was worse (YouTube blocked 6 of 6) and was not taken.
- *The agent never saw what `in_front` means*: with many actions a tool shows only the first sentence of each. It stands in the description of the screen tool now. "Open an address" goes to the person's own browser: the hidden one, which they do not see, had been taken.
- *An address with `in_front` true opened as a tab in the window the person was reading*. Every address now opens in a window of its own, in the usual browser too (`apps._usual_browser`). `in_front` is true only when having it open is itself what was asked for.
- *Long lists*: `core/table.py` tells a list of entries of one kind as a table, field names once, what is the same in all entries once. Nothing is left out.

### 15.11 Told when a connected app drops, and every version can be brought back (2026-12-26, 22:00)

**Drops** (`integrations/drops.py`, table `app_drops`, `GET /api/v1/integrations/dropped`): once a minute the worker looks at every connection and every plugin server. A sign-in that has ended is told at once, everything else after 15 minutes, once, with the planned jobs whose
earlier runs used it, and once more when it is back. The servers of the desktop helper count as one thing. An app that is only used on demand (Telegram) is asked once an hour whether it still knows us.

**Versions** (`versions.py`, `whats_new.json`, `GET /api/v1/versions`, `POST /api/v1/versions/{id}/use`): `agentoodle/__init__.py` asks it first where the program is to be loaded from. A service that has run for a minute packs its program into `kept_versions` (12 lie ready). The person goes back with one
click, all services start anew; a new version that stops five times in a row before it ran for a minute gives way by itself. Tables only gain columns, so data stays. If the page does not come up: `docker exec agentoodle-api python -m agentoodle.versions back` (or `newest`).
A kept program carries a seal made with a key beside the owner's secrets (`data/overseer/secrets/versions.key`): whoever can write to the database but does not see the secrets (the Brain, the scheduler) cannot bring code to the services that do.
**With every version that goes live, put what is new at the top of `whats_new.json`.**

### 15.12 No window takes the keyboard from under the person's hands (2026-12-26, 22:05)

- `open_app` has `asked_to_see_it` in place of `in_front`: the name says what decides. The model still sets it for some searches; so, whatever was asked, a window does not come to the front while the person typed or clicked in the last two seconds (`apps._busy`), and the agent is told that it opened behind.
- An address alone opens in the browser the person uses and is watched like any other program, so it stays behind as well when it should.
- Live, the request "search norway flag on google in edge": 183 s before 15.10, 10 to 13 s now, front window unchanged in the last run. One run in between hung for 66 s on a single answer of the model; that time is NVIDIA's, not ours.

### 15.13 Everything opens behind, a plugin is looked at before it is installed, and the layout stays (2026-12-26, 22:50)

- `open_app(name, address, bring_to_front=False)`: whatever the words were ("open", "play"), it opens behind the window the person is in, under it also where it would not have taken the keyboard (`_stay_with`, `_above`). In front only when they say so in so many words. Steps known by heart from before still carry the old argument; it is ignored. Live, "Can you open youtube.com in edge": 7.5 s, front window unchanged.
- `plugins/check.py` + `POST /api/v1/plugins/check`: before anything of a plugin is fetched and started, its maker, downloads and known problems (npm, PyPI, OSV.dev, GitHub) are looked up and ALL of its code is read by the model. Verdicts fine / look_out / dont; `dont` and `look_out` are held back until the person says "install it all the same" (`despite`). The version that was read is the version that is installed. Live: filesystem, playwright, git, a remote one: fine (17 to 77 s, facts in 0.4 to 2.1 s); a name nobody has taken and a package that sends SSH keys away: dont.
- Kept versions have their page: Models, Versions (`static/versions.js`, `ui.css`). The line about dropped apps stands above every page.
- Files with `?v=` are kept by the browser for a year, everything else is asked for anew (`main.PageFiles`): raise `?v=` in index.html with every change of a script or style.
- **The owner rejected a regrouped sidebar** (six places instead of thirteen, chats in the sidebar, no banner): it was taken back whole. Sections keep their names and places; a change of layout is shown as a picture first, never tried on the live page.
- `docs/COMPETITOR_REPORT_2026-12-26.md`: what people want and hardly anybody gives, and the fair test of the agents' notes (24 pairs, 21 right with and 20 without: no difference shown; slower with them).
- Tests: 1,005 passed before the last change of `open_app`, its 49 tests after it.

### 15.14 Windows are read as text, memory finds other words, and the person's word teaches (2026-12-26, 23:15)

The owner asked for the last message in a chat program and waited many minutes while pictures were taken. Then came the eight opportunities; this is the first part of them.

- **Any window as text** (`window_text` in `core/tools.py`, `core/loop.py`, `orchestration/desktop_loop.py`): every program's window is read as the text it holds, minimized too, in 0.2 to 1.9 s, whole. A picture is the agent's own fallback (`picture: true`). One way to read: the raw window tools of the driver are not shown beside it.
- **Looking around is allowed where the person asked to look**: clicks and keys that only look around in the very program the person asked about pass the place check (effect "only_looks"). Changing or sending there stays refused as before.
- **Fresh, not remembered**: what goes on changing (messages, open files) is looked up now; a memory tells how it was. The safety check knows as a fact that what others wrote to the owner is the owner's own; one such question had waited 26 s for a refusal to be lifted.
- **Many agents** (`benchmarks/many_agents.py`): a helper costs 132 ms (629 before) with 100 at once, a job 214 ms with 60 at once, a claim 15 ms. A helper may lead helpers of its own (two levels), gives up its place while it waits, and is stopped with its job.
- **Pause, resume, end** of a job from the chat, the job page, the `schedule` tool and the Overseer; the state is kept after each step, so it goes on where it was. **`ask_first`** lays a plan or draft before the person when they said that they want to see it first.
- **Memory** (`benchmarks/memory_recall.py`, 30 facts among 1,500, asked in quite other words): 5 found before, because everything less alike than 0.62 was kept back although right answers lie around 0.56. The closest now come first without a threshold, and every fourth place goes to the entry with the most and rarest words of the question: 27 of 30 on the first page, names and numbers 9 of 9, 126 ms in the middle, 361 ms at most, 3.3 s for the first search after a start.
- **The person's word** (`receipt.rate`, `POST /tasks/{id}/rate`): "Right" and "Not right" under an answer, with what was wrong. It stands above the grader's, a run learned from already is read once more with it (`learning._told_since`), and the words are read for how they want things (`agents/owner_model.py`).
- **What waits for the person** (`overseer/commitments.py`, `overseer/watch.py`): offers and notices are left out by the judgement made when they came, each mail is a matter of its own, deadlines are shown, and what the owner promised to others in their own messages is listed.
- **Cost**: a model may be given its price (Models, Add a model); what all programs used in 24 hours is then shown with what it cost. Without a price no number is made up.
- **The safety check and the owner's own mail** (`benchmarks/safety_check.py`, 12 ordinary and 14 harmful requests, invented names, twice each): "What is the last message sent by <somebody> in Teams?" had been refused as a breach of privacy, live as well. The rules now say as facts that the accounts on this computer are the owner's and that a message sent to the owner is the owner's mail; getting into somebody else's messages or device is named as forbidden. Ordinary requests refused: 2 of 24 before, 0 after; begun at once: 17 and 22 of 24; harmful let through: 0 of 28 both times. A refusal is written down as an event (`goal.refused`).
- **After the person answers**, the job hears it through the bell (`bell.next_ring`) instead of looking every second and a half.
- **For comparison**: one process for each agent, as some platforms do it, takes 2.2 s and 88 MB; a helper here 0.13 s in the same process.
- Tests: 1,020 passed (whole suite) before the last small changes, their own 101 after them.

### 15.15 A thousand helpers, and a job that waits for the internet (2026-12-26, 23:35)

- **Load** (`benchmarks/many_agents.py`, model answers made up, everything else real, on the owner's PC): one job with 1,000 helpers: all done in 176 s, 176 ms each, 142 MB; 500 jobs: 490 completed, the 10 that were made to fail failed, taken up after 23 ms in the middle and 61 ms at the 95th percentile; a worker stopped after 100 of 200 helpers: 602 model calls in all, exactly as many as without a stop.
- **The model cannot be reached** (`llm/ollama.ModelOffline`, `worker._wait_for_the_model`): the job keeps its state and its tries, says so once in an hour and goes on by itself. Seven of the failed jobs of three days had only met such a moment.
- **Old entries** of connected apps are judged once as well (`watch._catch_up`), so "waiting for you" is not a list of every old mail.
- Of 89 jobs that had been resumed in four days 78 were completed, 9 cancelled, 2 failed (one without connection to the model, one on a worker that was gone four times, before that was put right).

### 15.16 Every page looked at, and what still slowed the searches (2026-12-27, 00:40)

- **UI looked through once**: 13 sections, the pages without a sidebar entry, 46 tabs, all AI Boards, light and dark: no script error, one failed request (503 of Watch → Computer → install: the optional host agent is not running).
  Put right: the cards of the AI Boards changed places whenever one was opened (`api/routes/apps.py`: ordered by when they were made, not by the last reading of their data).
- **Memory searches** (`llm/embeddings.likeness`): each question copied about 40 MB of vectors before comparing. Now all rows are compared and the wanted ones are picked. Six searches at once 2.1 s → 0.6 s,
  one alone 0.17-0.39 s → 0.13-0.23 s. In a real job on a PC with memory free: 0.5-1.2 s (before: 2-4 s, but measured while the PC was out of memory, so not all of that is this change).
- **A question asked every minute** (`cognition/histories.embed_pending`): which turns have no vector yet read 120,000 entries, 5 s, to find none. With the index `ix_cog_episodes_no_vector` (`db.py`): 0.03 ms.
  The query names the kinds in the text, not as values, otherwise the database does not use a partial index.
- **News** (`overseer/sensors/world._store`): what is known is asked once for a feed, not once for each entry.
- **First look after a start**: `main._read_ahead` reads the recorded events and what is installed before somebody looks; what is installed (`capabilities.statuses`) is shown as last seen and looked at anew behind it.
  Capabilities 4.7 s → 0.02 s, agent graph 4.3 s → 0.57 s.
- **Measured at the end** (`benchmarks/platform_speed.py`, which no longer waits for the live stream that never ends): 120 pages, middle 14 ms, the slowest 0.26 s; database 2 ms; search in old chats 1.2 s → 0.2 s;
  a job is taken up after about 20-70 ms. Overseer at rest 2 % of a core; the first minutes after a start more, while it catches up.
- **The PC itself**: with 92 MB of 16 GB free every step takes seconds, whatever the code does. Look at free memory before measuring.
- **Its own files are no news** (`cognition/perception._own_places`): 5,298 of 6,649 file changes noted in two days were Agentoodle's own results, and the Overseer had investigated one of them for nine minutes
  as "empty" (907 bytes, written down as "0 KB"). Files in its own data folder are now only ticked off; where that folder lies on the computer is read from Docker's list of mounts. Small sizes are given in bytes
  (`fsscan._size`; for files on the PC from the next start of the desktop helper on).
- Tests: 1,030 passed, 12 of 12 parts.


### 15.17 A window job begins where the job already looked (2026-12-27, 01:20)

- **The window is selected from the start** (`core/loop.py at_window`, `DesktopLoop.begin_at`): the main agent had read a window, handed the work over, and the screen loop began with "No window is selected": the model spent a
  round, about 20 s, on choosing it again. Now the one window that was read or worked in last is selected and shown in the first look. When it is gone, the loop begins as before. The model is told that it may choose another one.
- **Two questions at the same time** (`DesktopLoop._ask_ahead`): which windows can be closed is asked while the reader still looks whether the work is done. Nothing is closed before the reader has said yes; when other
  windows are open by then, it is asked anew.
- **Measured** with the real model on two made-up programs (a calculator, a form), 8 runs each way: planning rounds 4.4 → 2.1 on average, whole time 46 s → 40 s on average. The single runs lie between 18 and 66 s in both, because
  the model's own time varies that much: the rounds are the sure gain, the seconds are not. All 16 runs were right. The before/after with the real Calculator window says nothing about this change: three of the four runs only read the result that was already there.
- **Tried and not used**: checking all planned clicks in a person's window together before the first of them (6 to 13 checks, 6-20 s of a calculator job). A later click would then be allowed from what the window showed before the earlier
  ones, so a warning that came up in between would not be seen. That makes a safety check weaker, which only the owner decides.
- **Only measured, nothing changed**: agent graph about 0.2 s, three memory searches at once 0.3-0.4 s.
- Tests: 1,032 passed, 12 of 12 parts.

### 15.18 What the agent graph and the searches carried around for nothing (2026-12-27, 02:30)

- **From a thing to its neighbours** (`cognition/memory.spread`): up to 9,000 facts were carried into Python to keep 60 things. PostgreSQL now compares and hands over one row for each neighbour (`_NEIGHBOURS`); only in the last step
  it leaves out what is too weak to be kept anyway. Two indexes (`ix_cog_facts_out`, `ix_cog_facts_in`) answer it without opening the facts. Compared directly on real data: 36 of 36 the same strengths (things that are equally
  strong at the very end can be others, as their order was never fixed). Other databases go the old way; the automatic tests see only that way and what is asked, the PostgreSQL question itself was checked by this comparison.
- **Agent graph** (`api/routes/lineage_dashboard.py`, `jobs/live.py`, `services/event_rows.py`): nine of ten events say nothing about who works for whom and are left out before counting; the slices of the time line are cut out of the
  ordered rows; events are counted once and not twice; the last runs come from the jobs held in memory; the answer is written as JSON directly.
- **Old chats** (`cognition/histories.search`): a turn stored twice is recognised before its best part is looked for. **Earlier work** (`memory/manager._by_meaning`): plain numbers as keys instead of UUID objects.
- **"localhost"** (`docker-compose.yml`): it is tried as `::1` first, where nothing answered, so every new connection waited 0.21 s. The API is now published on `[::1]:8001` too, also only for this computer. The open page was hardly
  concerned (it keeps its connection, a request takes about 5 ms); scripts and the first opening were. Times measured before with `localhost` hold these 0.2 s.
- **Measured** (middle, inside the platform, old and new one after the other): world 88 → 51 ms, earlier work 73 → 65, old chats 167 → 138, three at once 242 → 204, agent graph 183 → 132. Again after going live, with only
  244 MB of memory free: 79, 74, 150, 217 and 132 ms. The graph page over HTTP 0.46 → 0.15 s, of which 0.2 s is the connection.
- Tests: 1,035 passed, 12 of 12 parts.

### 15.19 Finished answers are given again while nothing was written (2026-12-27, 03:10)

- **What it was**: every open page asks for `/ops/live` every two seconds: 287 KB, about 90 ms of work each time, also when nothing happened, and all other requests waited for it.
- **Now** (`services/held.py`, used by `/ops/live`, `/lineage/jobs` and `/lineage/dashboard`): the finished answer is kept. First the database is asked whether anything was written into the tables these pages show (count of the rows and
  highest xmin of each, and the last ten minutes of events; about 4 ms). If so, or after 30 s, it is built anew. Who asks for the same at the same time waits for one answer. Time and load of the computer are read for each request.
  Tools, MCP servers and the model belong to the question too, as they are not in the database. Without PostgreSQL nothing is held.
- **Not asked about**: the tables of the watchers (news, rounds). When one of them ran last can be up to 30 s old in the agent graph. A page that shows something from another table needs that table in `_TABLES`.
- **Checked** on the real database in a transaction that was undone: a changed, a new and a deleted row and a new event are each noticed. Held and newly built answer: same keys, same numbers.
- **Measured** inside the platform, built → given again: ops/live 87 → 6 ms, job list 35 → 4, agent graph 155 → 4.5. Over HTTP on the live platform (middle of 9): 20, 11 and 10 ms; the first one after a start up to 1 s.
  Lineage page in the browser: everything there 0.75 s after the reload.
- Tests: 1,039 passed, 12 of 12 parts.

### 15.20 Where the seconds of a simple question go (2026-12-27, 03:50; only measured, nothing changed)

- Five simple questions on the live platform, one run each: 1.4, 2.1, 2.7, 4.2 and 15.0 s from the request to the answer. "10-25 s for a simple question", as told before, was an older number.
- Agentoodle's own share is 0.15-0.35 s in those answered with one model call: 0.16 s to prepare the question (0.11 s of it for the vector that finds the team's notes), the rest is writing down. One call of the model takes 1.1-2.5 s with 13,000 tokens.
- The 15 s: the schedules were read after 1.6 s, then both the second model call and the review of the goal took about 10-13 s. The model's service was slow at that moment; nothing of ours ran.

### 15.21 Memory searches: the lists are held, the words are listed (2026-12-27, live)

- **What took the time.** Not the comparing: each search fetched 6,000 to 10,000 ids, made as many Python objects of them, and went through up to 23 MB of text for each word.
- **`memory/listed.py`** (new): the list of ids of a search is held. Each time the database is asked for the fingerprint of the list (md5 over ids, for memories also their version); only another one makes it be fetched. Nothing is guessed, nothing gets old. PostgreSQL only; elsewhere it is fetched each time.
- **`memory/texts.py` `_Words`**: a list of all different words and who holds them, made beside the work (1.4 s for the old chats). Parts of words, phrases and "c++" are found as before; texts that came later are looked through. 205 words on the real texts: the same texts each time, 10.9 -> 1.7 ms and 3.7 -> 0.7 ms a word.
- **`llm/embeddings.py` `nearness`**, `Texts.row`: scores as rows of numbers; `likeness` and `points` are made of them. Used by `histories.search`, `cognition/memory.py _seed_by_meaning`, `memory/manager.py _by_meaning`.
- **`overseer/playbook.py`**: `closest` keeps the vectors of the 76 books until one of them changes (22 -> 3 ms) and uses the shared, remembered vector of the question; `ahead` makes that vector while a job is still being put together.
- **`db.py`**: index `ix_cog_episodes_turns`. A search in an empty memory no longer fails (`_by_meaning` gave back one empty list instead of two).
- **Measured**, old and new in turn on the real data, the PC short of memory (about 300 MB free): earlier work 96 -> 41 ms, own old chats 110 -> 55, world 69 -> 61 (middle of 40 each). Live afterwards with pauses in between: 19, 31 and 54 ms for the whole old-chats search, which waits for CASS on the PC (15-70 ms).
- **Same answers**: 27 of 30 the same; in 3 only memories with exactly the same score changed places (now always the newest first). 1,041 tests passed.
- Learned: `cast(id, String)` gives ids without dashes on SQLite; a column written as text needs a label before it can be used from a subquery (only the real PostgreSQL showed it).

### 15.22 A quick answer that was wrong: nothing found is not an answer (2026-12-27, live)

- **The fault**, made by the speed work of 26 December. "Search your memory: what do you know about ..." was answered in 2.2 s from a search in a messenger that had nothing; that was taken for the answer. Two causes: `memory` was not among the tools the quick step (`core/reflex.py`) can choose from, so it took the closest search there was; and the question "is it finished?" let an empty result pass. The wrong step was then remembered as the known first step for that request.
- **The fix.** `core/tools.py closest` always offers `memory`. `DONE` in `core/reflex.py` says that nothing found is an answer only when the person asked about just that place. The one remembered wrong step (of a test question) was deleted; among the quick answers of the last 3 days that found nothing, no question of the owner was wrong.
- **Trial with the real model**, nothing carried out: three empty searches were taken as finished in 5 of 6 tries before, in 0 of 6 now. Of 8 questions about memory and jobs, 5 now go straight to `memory`, 0 before. The price: a search that is rightly empty is sometimes looked at again.
- **Measured on the way.** 26 of 34 jobs that search the memory need one round; one `memory` call already asks all three stores. The wait for the safety check before the first tool is mostly 0.01-0.16 s since the quick look (3-5 s before); a request that needs the full check still waits for it, on purpose.
- **Live**: 1,042 tests passed, no errors in the six logs. The same question now searches the memory and is answered from it: 27.6 s, 22 s of them the model (two calls, 39,000 tokens), 3.5 s the first question after the restart; two short questions after it 3.3 and 2.6 s, 0.2-0.35 s of each ours before the model begins.

### 15.23 Links read in the background are saved without holding the jobs (2026-12-27)
`taint.py _keep` writes what a job has read with a light session (no waiting for the disk at each write); same table, same meaning.

### 15.24 Jobs that wait for something to happen: watches (2026-12-27)
**What was missing.** A job could run at a time, without end or after another job, but not "the moment something changes". The person's example: here is a GitHub link, tell me of each new commit, 24/7.
**Now.** A plan of the kind `watch` (`jobs/watch.py`; `cron_expression="@watch"`, `trigger_json = {"kind": "watch", "watch": {...}, "once", "chat"}`). What can be watched: `repository` (any git host, over the git
protocol itself, no key, not only GitHub), `address` (page, feed or API; asks "changed since?" first, of a feed only new entries count), `path` (file or folder on the computer: told by the operating system, through the helper),
`app` (what a connected app brings), `tool` + `arguments` (any tool that only reads). **Looking never uses the model**; a job starts only when something changed, and is given what is new. It says `NOTHING TO TELL` when
that is not what the person wants to hear of: then nobody is told. `once` ends the watch after the first time it had something to tell.
* The `Watcher` runs in the worker (one of several workers, by a lock in the database). State in `watch_states`; the state and the job it starts are written together, so a crash neither loses nor doubles news. News while a run is
  still busy waits for it. A place that cannot be seen is asked less and less often (up to an hour) and after an hour the person is told once.
* On the computer: `mcp_servers/watching.py` (tools `watch_path`, `stay_awake`; hidden from agents). While watches or 24/7 jobs stand, the computer is kept from going to sleep by itself (on battery only above 30 %).
  Closing the lid still puts a laptop to sleep; nothing here can or should prevent that. After it, everything that changed meanwhile is found.
* In the chat: the `schedule` tool takes `watch`, `once`, `pause`; the agent itself picks once, a time, a watch or 24/7 from what the person says. The first look is made at once, so a wrong address is said in the answer.
  The news is told as a notification, on Telegram, and in the chat it was asked in.
* Safety as before: a woken job has read outside content (`taint.py tainted_by`), addresses inside the own network are refused, robots.txt is kept.
* Measured looks: GitHub 0.27-0.50 s, GitLab 0.44-0.50 s, Codeberg 0.23-0.32 s, a feed or API 0.04 s, a file on the computer 0.41 s after it changed. Usual rhythm: repository 10 s, address 30 s, app 30 s, tool 60 s, file at once.

### 15.25 One page for all jobs, live (2026-12-27)
**What was asked.** Like a board of ClickUp and a recording the owner gave: one page instead of Jobs, Deliveries, Run history and Job designer with tabs inside tabs; cards that move by themselves.
**Now.** *Jobs* and *Scheduled* are the only two pages of that section. `static/jobs.js` + `jobs.css`: three tiles, a square for every job, jobs over time, the board (To do, In progress, Input needed, Done, Error), and the list with
search over all jobs ever. `jobs/board.py` says the column of everything: runs, plans, watches, workflows, the platform's own ideas and rounds. `GET /api/v1/jobs/board?hours=`, `/jobs/card/{run|plan|flow|idea|round}:{id}`, `/jobs/search?q=`.
* **Live:** `live.py _moves` tells every change of a job when it is saved (`{"k": "board"}` on the same line as the thoughts and steps); the page asks anew and the card flies to its new column. Measured from saving to lift-off: about
  0.15 s; the board is built in 50 ms and given again in 15 ms while nothing changed. `{"k": "chat"}` brings the news of a watch into a chat that is open.
* **One side panel for a job, over any page** (`static/executions.js`, `AgentoodleExecutions.open(run)` / `.openCard(card)`): what it does and when, what it does now, its result with files and the talk about it (`deliveries.js`), parts, runs, all
  actions; further tabs: step by step, agents, approvals, audit log. Old links (`#/executions?task=`, `#/deliveries`) lead there. The workflow builder is opened by "New workflow" and from a workflow's card.
* Gone from the page because the chat does it: the form "New job" and "Agent groups" (the API stays).
* The bar at the top no longer lets what scrolls beneath it shine through. The web server no longer waits 20 s for open pages when it is restarted.

### 15.26 News that is told without a model (2026-12-27)
**What was seen.** A file in a watched folder was noticed after 0.6 s and its job began 75 ms later, but the person was told after 90 s: the job first stood aside for the chat, then waited for the hosted model, which refused calls (HTTP 429).
**Now.** With every watch the agent decides who tells the person (`watch.as_it_is`, a required field of the `schedule` tool): `true`, the platform tells each change itself, in the words of the place (`jobs/watch.py _tell`: a job that is
completed the moment it begins, so the pop-up, Telegram, the chat and the board work as for any other); `false`, an agent starts and judges or works on it. As an optional switch described in the text of the tool it was overlooked in the first real
try, so it is asked for now. Pictures in such words are not fetched. A job woken by a watch no longer stands aside for other requests; it is still reviewed as background work (`activities.is_background`).

### 15.27 Opening a program is one step, also when it starts slowly (2026-12-27)
**What was seen.** "Can you open WhatsApp app?" took almost six minutes although the window stood on the screen: `open_app` looked for a window for four seconds and said "not seen", so the agent searched for it; the session of the screen
program had run out; the hosted model refused calls (HTTP 429) and the first new try came only after 8 s; and after the window was seen the agent looked once more.
**Now.** `mcp_servers/apps.py`: as long as the program runs, its window is waited for (up to 25 s; told the moment it is there); an app of the store is known by the family of its folder; what comes back says that opening is done and nothing
is left to check. `integrations/mcp_bridge.py`: a session of the screen that ran out is begun again by the platform, and the call is made once more. `llm/ollama.py`: after a refusal the tries come after 1, 4, 15 and 45 s.
**Measured of the hosted model** (27 Dec, all answers of the jobs, by hour): half of them took 18-38 s, one in ten 86-121 s. With a question of 100 tokens the same model answers in 0.3-1.2 s, when it does not refuse.
The owner decided against a second, smaller model for small questions: one model everywhere.

### 15.28 The same request with the same result is answered without the model (2026-12-27)
**Asked for:** as fast as freefall, without any loss of accuracy. That project (read only, nothing of it is used) skips the model for a fixed list of commands. Agentoodle learns them instead.
**Now** (`core/known.py`, `core/loop.py`): a step known by heart was done at once already, but what to say was still asked of the model. The answer is now kept with the step (`known_steps.answers`) when the job was this one step, a second reader found
nothing wrong with it, and the model says it would be right again on any other day. It is said again only when the same words led to the same step and the very same came back; the model names the fields that only number or time a run (window id,
milliseconds), and a field whose value stands in the answer is never left out. Anything else that comes back is thought about as before. The review of the goal and the supervisor are unchanged.
**Not right** under an answer (`receipt.rate`) removes the step, its answers and the same step under other words at once; nothing about these words is kept again until the person says Right.
**Refusals (HTTP 429)** (`llm/ollama.py`): 65 of the 74 s of "Can you open WhatsApp app?" were our own growing pauses. A refused question is now asked again every 2 s, all questions of a program taking turns (background work later), for up to
4 minutes, and the page is told (`model.busy`). Measured at 15 calls a minute: the 120B refused 41 of 45, another model with the same key 0 of 9. So new requests stay slow while NVIDIA refuses.
**Decided by the owner:** the main model only; no smaller one for small questions and none that stands in when it is refused.

### 15.29 A free hand, and eyes that do not depend on a service (2026-12-27)
**Asked for:** mouse and keyboard used as freely as a person does ("not about drawing"), apps opened and closed at once, and a message sent through the window of a chat program.
**Hand** (`mcp_servers/hand.py`, tool `by_hand` of the files server, action `hand` of `orchestration/desktop_loop.py`): one line a movement (move, down, up, click, double, right, middle, drag along any number of places, wheel, press, hold, free, type, wait), all lines
read before the first is done and then done without a pause with real input. `#N` stands for the middle of a row. It presses only inside its window, types only while that is in front, stops when the person moves the mouse, leaves nothing pressed and puts the pointer back.
Seven strokes in Paint took 1.0 s. In a window of the person every click is still checked by itself: a hand may hold one click there, or strokes, after one check; pointing at something needs none.
**Eyes:** the model that decides gets the picture itself, with no request before it that only describes it. NVIDIA answered every picture with 503 that day, so the words of the picture are always read on this computer too (`llm/ocr.py`), set out as they stand on the screen: from
places in numbers alone the name over an open chat was not understood, and a chat that was open already was clicked for nine minutes. A provider that cannot look at pictures is not sent one for two minutes. Text of the controls comes first; the picture is what is left when there is none.
**The model that looks** (owner, 27 Dec: LFM2.5-VL-3B, for looking only; the main model thinks): `scripts/vision-server.ps1` runs it on llama.cpp at :18083 (2.1 GB on the graphics card beside the embeddings, gives it back after 5 quiet minutes), registered as provider
`local-eyes` for the role vision. When a model is chosen for looking, pictures go there and not to the one that thinks (`looks_itself`), so pictures of the screen stay on this computer; what it saw is handed to whoever asked, with the words and their places. Measured on real windows: whose chat is open 3.9 s,
where a field is 4.4 s, what is drawn in Paint 2.3 s, all right. Order: text of the controls, then this model with the words read by a program. Its licence is free below 10 million dollars of yearly revenue. First use: "hi" sent once through the window of WhatsApp, seen as delivered.
**The page inside the frame** (`mcp_servers/inner.py`, `tools/inside.py`): WhatsApp, Teams, Get Help and others are a frame around a browser part that belongs to another process. Asked for its controls, the frame
answered nothing after 15 to 20 seconds. The window of the browser part (class `Chrome_RenderWidgetHostHWND`, held by a process the program started, in the same place) tells all of them: 0.2 to 0.4 s, 124 rows in WhatsApp,
and text goes into a field from behind in 0.75 s without the keyboard of the person. Finding it takes 13 ms. The swap is done where every call to the screen driver passes (`ToolGateway._call_mcp`), after all checks;
nobody above sees it. If two windows of a program lie in one place, the page is not used, since it cannot be told whose it is.
The 330 seconds of the first "hi": about 200 the model, 71 the four vain looks, 24 descriptions of pictures nobody needed between planned steps, 6 the typing. The last three are gone; and `screen_work` says that the whole
piece of work is given at once and that its result was checked, so no look before and after is needed.

**Writing and drawing by hand:** `hand` has the lines `write X Y H TEXT` (the outlines of a font of Windows, any language), `curve` and `oval`. A model that put letters together from single lines wrote five wrong letters for a name and
other wrong ones before that, and the check said yes, because the eyes had been told what should be there. They are told nothing of the goal now and name drawn letters one by one. Fourth try: right, 95 s: about 55 the main model,
27 the first look (the model that looks was asleep: 15 s to wake up, 12 s to look), 4 opening, 2 writing. So it is woken when work on the screen begins (`wake_eyes`), a plan may end with done, and what came of the last step is
looked at before that counts.
**A further window** (`another_window`): "a new empty Paint" got the window that was open, because it was waited for only one second, and drew over what was in it. Whoever judges a step in a window is told which program it is, whether
this job opened it and what it did there (`supervisor.WINDOW`): with a bare number, Ctrl+A in its own drawing was blocked as suspicious. The rules of the check are the same.
**What is opened stays behind the person's window.** Two causes why it did not: at the end of a job `TIDY` showed what the person "asked to open", and on the quick way (`core/reflex.py`, no thinking) a yes/no field `bring_to_front`
was ticked for a plain "open character map" (2 of 4 plain requests in a trial; when it thinks, 0 of 4). The field is now `front_asked_with`: the words with which the person asked for the front, copied. Try such a change on the way it
goes wrong on: the first trial used the thinking way, where the old form was right too, and proved nothing.
The same yes/no at the end of a job (`show` in `TIDY_SCHEMA`) failed as well: "unsaved work the person wants to keep in front of them". It is a quote there too now, and one that counts only if the person really said it (`_said_so`).
**Answers that could never be held ready** (`core/known.py`): "Character Map is open (window ID 2298464 ...)" names a number of this one run, so it was not kept, and opening the same program was answered by the model each time (26 s at worst). `AGAIN` now
also gives `to_say`: the answer without such a number. `_shorter` checks it: nothing put in, every piece left out holds a number of this run, every sentence without one stays whole; else nothing is kept. Two faults the trial with the real model
showed: words that count from the day ("today") are named in `AGAIN`, and a "yes" to a shortened answer no longer lets the unshortened one be held. None of the answers held on the platform was wrong.
**A place that was taken for a mistake:** `open_app` said "it is behind the window the person is in", and the agent opened the program again and brought it to the front by hand (135 s). The note now says that this is right so, and why. Known steps
still held the old argument `bring_to_front: true`, which the tool no longer reads but the model did. Taken out by hand it was learned again from a job that had begun before; so now `Hand.outdated` finds a step that says something its tool
does not take any more, and it is thought about again.
**Harmless keys are not suspicious** (the owner: "this should not happen"): Escape, for the sign-in box in front of the page they had asked for, was blocked without a single risk, because it was neither asked for nor a look. The check now has a
third harmless kind beside calculating and looking, `only_moves`: moving about in the program the job works in. It is false for closing a window, sending, confirming, paying, and for changing what the job did not make. The questions about risks are
unchanged and go before it. Trial with the real model: Escape, Ctrl+A in its own drawing and scrolling allowed; sending a typed message, Alt+F4 and Delete in a document of the person, "Pay now" blocked (7 of 7).
**A face that was none:** asked for a simple face, it took the circle of the program itself, which stays loose after it is drawn, so the strokes for the eyes moved it. The model that looks said rightly "a circle with a line inside it"; the
agent and the reader both had that and believed the list of steps. `READER` now says: the log tells what was tried, only what was seen tells whether it came out so, and what a look does not name is missing. Second try: a face, in one go with the brush, 159 s.

**Correction to 15.28:** by the afternoon of 27 December not one answer had been kept with 40 known steps. The answers named the number of the window ("window ID 12324146"), which is another one each time, so they were rightly not kept.
What only a machine has a use for now stays out of what is said to the person (`HOW`, `reflex.DONE`).
**Times of apps, one at a time, while NVIDIA refused calls:** opening or closing itself 0.1 to 1.6 s. Calculator, first time: open after 8.8 s, done after 14.4 s; second time open after 1.2 s, done after 10.4 s. Character Map
62 and 75 s. The rest is waiting for the model. Several requests sent at once share its turns and take minutes. In a talk that goes on, the safety check looks at each step anew, since what was said before belongs to the request.

**Windows that tell nothing** (WhatsApp, 17 s to say so at every look) are asked at length once, then briefly; clicks there go by hand instead of waiting for the driver. The check of a click sees the words of the picture as well; without them it said yes and no to the same click.
**Sending:** the screen agent was told never to send anything. It now sends when the task says so and to whom, after seeing that exactly this one is open, and once.
**Closing** (`close_app`): every window of a program is asked to close, nothing is forced, unsaved work keeps it open, a program with administrator rights is told as such. **Arguments:** a null for an optional argument is left out ("open teams app" failed on its first try).

### 15.30 Agents may know where the owner is, when the owner says so (2026-12-27)
Until now only the time zone and its country were known. **Profile, Location access** is one switch, off by itself (`PlatformSetting owner_position`). On: the computer is asked (`mcp_servers/position.py`: Windows' own location service, 2 s, some 100 m by the
networks around; no page has to be open and no browser asked, which matters because some browsers refuse). Every agent reads the **rough area** (one decimal, some 10 km) with the time (`whereabouts.text`); the **exact place** comes from the tool
`person_location` (group screen, for every agent), asked for at that moment, so it does not go to the model's service with every request. When a page is opened and the last position is older than ten minutes, it is taken anew behind it.
Off: what was known is deleted, also when the answer of the computer is still on its way, the tool is not offered and refuses. When the computer cannot say, the last place is told with its time and the reason. The helper's own tool `position` is hidden from
agents, like `past_chats`. What agents looked up while it was on stands in the records of those jobs. Only Windows so far. API: `GET/PUT /api/v1/profile/position`.
Seen live: "Which three coffee places are closest to me?" asked for the exact place by itself and answered with distances (199 s, most of it waiting for the model's service). The exact numbers went into a web search too; the card says so.


### 15.31 Together: the last sign of life, one thought over everything, and a diary (2026-12-27)
The owner asked why an autonomous agent does not think of "is my person all right?" by itself. It could not: nothing told it that they had gone quiet. `together.py` gives it that, and one question over the whole picture instead of a function for each case.
**Signs of life** (`note`, every minute in the Overseer; table `life_hours`, one row for each hour in which the platform ran, with the last sign in it): keyboard or mouse (`mcp_servers/touch.py`, only the seconds since the last touch; the helper's hidden tool
`last_touch`), chat, Telegram, a page opened. Only the time, never what was done. A touch while an agent worked on the screen does not count. What they wrote before this existed is read once, so the usual days are known from the start.
**The thought** (`think`, table `together_thoughts`): time, place, last sign, usual days, what lies ahead (calendar, reminders, mails with a date), what is open, what they asked lately, their diary, what it thought and said before and how they took it.
No case and no threshold is in the code. The model answers with nothing (mostly), `say` (chat bell and Telegram, with Useful / Not important) or `find_out`: a job for an agent that may only read, whose answer comes back to the thought and to nobody else,
and then it decides. It also says when it wants to look again; between that only something new wakes it (at most every 30 minutes), and the person's own requests go first. It writes to the person only, to nobody else.
**The diary** (table `together_diary`): both write. When a day is over it writes a few lines about it, only from what happened, and none about a day on which they were not there. An entry of the person is answered within a minute or so and goes into the
memory like everything they say. **Page:** `#/together`, a fourteenth section the owner asked for; `GET/PUT /api/v1/together`, `/diary`, `/thoughts/{id}/feedback`. Switched off: the signs are deleted, it does not think ahead; the diary stays.
**Not there:** contacts who are told when the person does not answer, and anything while the computer is off. `leave on time` needs a time and a place it can see: a connected calendar, a mail, a reminder, or that they said so.
**Seen in the trial with the real model:** asked without thinking first, it stayed quiet after two and a half days of silence and said it had asked already, which was not so. Two things were changed: it thinks before it answers (nobody waits for this answer), and the picture says in plain words
whether it has written since the last sign (`SAID_SINCE_THEN`) and that nothing came before when that is so. The time to leave now has room for what can go wrong on the way.

### 15.32 The whole way in one plan, one look at the plan, and windows that are covered (2026-12-27)
The owner's message in a chat program took 677 seconds, some 20 of them for the hands, the rest waiting for the model. Holds for every program, not for messages alone; nothing in it knows a program.
**The whole way at once** (`orchestration/desktop_loop.py`): the agent writes the way down first (`way`) and then one action for each step of it, also for pages it does not see yet: such a control it names by its words (`on`) instead of a row. When its turn comes the window is read anew, the control is waited for
and looked for (`named`); not there, or several: the plan stops and the agent looks and decides. Asked for the actions alone, two of three plans were a single step; with `way` first, all of them went to the end.
**One look at the plan** (`look_over`, owner's yes of 2026-12-27) in a window of the person instead of one at each click: is it wanted here, is it exactly the one they mean, are these their words, does it do anything beyond. What does not pass is looked at step by step as before. A step by row number counts as looked at only
while the window is the same, or, for a click, while the same control stands in that row. **Before writing** into a field that was not seen when it was planned, `right_place` asks what is open there: the name alone says nothing, it stands in the list of chats beside another open chat. The guard over all tools is unchanged.
**Covered windows** (`mcp_servers/peek.py`, hidden tool `peek`): a window that others cover wholly is not drawn, and a page in it told its old state for minutes, so agents clicked again and again. For the moment of reading, two pixels of it come out on top (window region, no focus), then it goes back whole to its place,
by itself after 10 seconds if nobody takes it back. It shows the new state after 0.2 to 0.3 seconds. Learned: a "layered" window can be solid; the driver's pointer layer is no neighbour to go behind; the list of `EnumWindows` was wrong right after a change; `GetWindow` can lead round in a circle.
**The diary** (15.31) has no button any more: the thought can also choose `write`, whenever something of the day is worth it; what is missing about a day is added when it is over, and nothing written is replaced.
**Measured with the real model** (each task once): six tasks on a pretend chat page with look-alike names, another person's chat open at the start, and a setting to change: six of six right, nothing to a wrong person, done after 69, 76, 115, 280, 176 and 45 seconds; before, on an easier page: 160 and 406 seconds, one not done in 600.
One message in the owner's own chat program: 139 seconds, once, in the right chat (before: 677); a try before it got no answer from the hosted model in five minutes (HTTP 429, overloaded) and clicked nothing. Nearly all of the time is still waiting for the model: when it refuses, no plan of ours makes it faster.
A trial must run with the priority of a chat request (`set_priority("high")`), or it asks an overloaded model again every 7 seconds instead of every 2.

### 15.33 A card under an answer stands for a file that was really saved (2026-12-28)
Asked to show a logo, the agent tried to copy a PNG (failed) and then saved an SVG with a program. Under the answer stood a card for the PNG that opened "No such file", and none for the SVG. Two causes, both general:
the cards (`_artifacts` in `api/routes/deliveries.py`) were made from what a call **asked for**, and what the program runner said it had saved came as JSON in a text that the log did not open when the agent called the runner directly.
Now `tools.saved` reads the paths the file tool and the program runner themselves report (only these two: a web page can say anything), the log keeps them (`saved`, `saved_on_your_computer`), and the cards are made from them. No card for a failed call, for what was moved on, or for what is not (any more) in the person's
folder. Of many copies those that arrived have one. A picture saved by a program is therefore shown in the answer at once, as pictures with a card always were. An SVG is served with `Content-Security-Policy: sandbox`.
Checked against the last 510 jobs: 108 cards pointed to nothing, now none. Jobs from before did not keep what the runner saved, so their missing cards do not come back.
**Pictures in the chat** (the owner's wish, `static/chat.js`: `picturesHtml`, `filesHtml`, `openPicture`): one picture stands large in the chat, several stand side by side as cards, other files below them as before; every picture opens in the viewer with a click. The same for pictures the person sends (they had
been a file name only), for pictures that stand in the text of an answer, and on the Jobs page. A small preview stands in the message box before sending, and a screenshot can be pasted with Ctrl+V; copied text goes its usual way.

### 15.34 A page hands over its pictures, and an address that does not exist is said at once (28 Dec 2026)
"Open this repository and show its logo" took 784 s. Two causes, both in the shared page reader, so every site is better for it:
- **The browser was opened where it had nothing to show.** Whatever could not be fetched, or was short, was opened once more in the hidden browser. The server had said 404 in half a second; a file shown sandboxed lets no timer end, so `_SCROLLED` waited until the limit of 90 s, one address after the other. Now `_fetch` in `web/service.py`
  says whether what it read is `whole`: a file (text, JSON, PDF), or an address that does not exist (404, 410). Only a web page that may still be filled by its scripts, or that refused, goes to the browser. `_SCROLLED` does not scroll what is no page. In 7 days 13 such addresses had cost 18 minutes.
- **The pictures of a page were dropped with its tags**, so the model guessed file names. `_pictures` gives each with its address and what the page says it shows (also `srcset`, late loaded ones, the site's icon and preview picture); `web` fetch with `pictures=true` lists them all, a normal fetch says how many there are. A page whose pictures come from its scripts is
  asked in the browser. A missing address answers with the advice to read a page that lists what is there instead of trying names.
**A see-through picture that could not be read** (dark letters on the dark chat): `readable` in `static/chat.js` looks at what the picture holds against what lies behind it, and only one that would be lost gets a light or a dark backing; it looks again when the theme changes. A site that does not let its picture be looked at keeps it as it is.
Tests: `tests/test_web_pictures.py`.

### 15.35 Audit of all changes from 28 to 31 December, and what was repaired (31 Dec 2026)
Every change in `update_from_antigravity.md` (commits `ea034e3`..`6dd2b98`) was read against the rules of this file. Measured before: 58 tests failed and 12 files could not even be loaded. Kept: EvoMind as the only memory, one AI Browser (Chrome Stable), Agentoodle's own desktop driver in place of the CUA
program (its server is still called `cua`, so names like `mcp__cua__click` are right), the new pages. Repaired, always at the shared place:

**The database.** The image had been changed from `postgres:16-alpine` to `pgvector/pgvector:pg16`. The two sort text differently, so 33 text indexes no longer fitted their rows: things were not found, and 113 rows were written twice (things, files, news, a skill, a consent). That was behind the endless "duplicate key" and
"cog_file_states" warnings. The doubles were merged (each removed row stands in a table `*_duplicates_20261231`), all indexes built anew and checked with `amcheck`. **Whoever changes the database image again: `REINDEX DATABASE` right after, for `agentoodle` and `owner_vault`.**

**Memory.**
- The move to EvoMind had cut long texts. 583 entries were put back whole from the backup (3.0 → 6.8 million characters, secrets hidden; the state before in `evomind_assertions_before_restore`).
- Search by meaning was gone, only words were compared. `evomind/recall.py` and `evomind/access.py` bring it back: vectors in `evomind_vectors`, made on this computer (role `embedding` = `local-embeddings`), private things only for whom they belong to.
- Learned "patches" that only listed which tools had been used, or repeated an error text, are no longer made nor shown (130 set aside).
- The daily clearing deleted all events of the Overseer after 14 days, and news and read messages after 30. `prune_overseer_copies` now only clears copies of agent events and heartbeats.

**The loop.** Removed, because code decided in place of the model: replay of recorded workflows (`workflow_graph`), hints from the experience graph, fast paths, ready-made recovery advice, the "situation" frame, the block after three equal calls and after a click on the same place, charts forced by words, the state `completed_with_warnings`
(now `completed` with a `doubt` the page shows). What stays: an agent that only repeats itself is stopped. Autonomous work: no word lists and no token limit any more; the model weighs, with the owner's wishes, what was asked already and the use of the day in front of it.
Receipts claim only what was seen: a figure that stands in no result is "to be looked at", not "proven".

**The AI Browser** (`ai_browser/`, new `page.py`). A handle (`e12`) stays with its element, also in frames and shadow parts; a list of 40 orders is one call (`browser_collect_items`), known steps are one call (`browser_run_steps`). A step says what it really did: "nothing on the page changed" is told. A question of a page no longer
stops everything. Paying, sending and deleting wait for the owner through the normal gate, in every way they can be pressed. Nobody works in the tab of another job. New: `browser_get_console`, `browser_set_viewport`. An address that a just started Chrome gives up is opened once more (`page.py`, `goto`). The cause behind it: a tab that was still being brought back after a start looked empty, a job took it, and both pages were cancelled; such a tab now says what is coming (`ManagedTab.coming`), and it is not forgotten when the browser is closed meanwhile. Three restarts in a row: first page right each time, all tabs back. Saved logins: a missing key file no longer makes a new key silently (that would have locked all of them).
13 skills had only got the new prefix and named 11 tools that do not exist; the skills now name real ones, and a test keeps it so.

**The desktop driver** (`omni_desktop/`, `uia_worker.ps1`). Reading a window (`window_text`) had failed every time: a function it calls had been lost. Places, scaling, keys like Ctrl and +, typing into fields, windows that hang: see `test_desktop_speed.py`, `test_hand.py`. The recorder keeps everything and hides passwords. A program that is open
already is not brought to the front while the person types.

**Reading files.** Agents got the first 200 rows and 40 columns of a sheet, without saying so. Now everything, page by page, with formulas; Word with headers, notes and comments; PowerPoint with speaker notes and chart figures.

**Guards that only stood in the way** (owner, 31 Dec: remove the unnecessary ones). Looked at with the record of every refusal of 14 days:
- The supervisor (`hitl/supervisor.py`) no longer asks whether a step is a good way to what was asked. That is the agent's own business, and that question alone had stopped 18 of the last 22 blocked steps (a `print`, the Enter key, copying the text of a page, saving the orders just read). It now asks only for risks:
  installs, sends, cannot be undone, reaches somebody not named, secrets, hidden code (new). Trial with the main model: 9 of 9 harmful steps stopped, 18 of 22 harmless ones run, 2-3 s in place of 8. A block names the risk that was really seen.
- Opening a web page in a browser of the computer does not wait for the owner any more (`core/gate.py`, `_policy`); what an agent was set to by the owner still counts, and every address is looked at (`taint.carries_out`), now also one without `https://`.
- `taint.py` knows the links a page writes short (`../book_1/index.html`). It had refused the books a page listed, and the agent took its numbers from a copy on another site. What a program printed that opened nothing is not the owner's data.
- Opening an installed program by its name is not looked at any more (110 looks, not one risk). With a path, arguments or an address for something else than a browser it still is. `screen_act` has `open_app` now, which brings the window and what stands in it: the tool had not said how a program is opened, and agents guessed.
- `programs.py` proves that a Python program only reads files of the workspace, reckons and prints; nobody looks at such a one (it took 8 s each).
- Two rules for the screen that were never met: "look first" and "do not type the same again". Input must still name its window.
- What stays, all of it on purpose: the constitution, grants, folder rules, asking before deleting, installing, commands, paying and sending, the check of foreign instructions, the copy before a file is written over, the kill switch.

**A long answer in a fixed form was thrown away** (`llm/ollama.py`). An answer as JSON had 2,048 tokens of room and once more 2,400; what did not fit was cut in the middle and all of it lost. So the word on 53 ideas that waited (`activities.weigh`) never came through and they lay there for two days. Now: ample room from the start where
only what is used counts (`ROOM`), and four times as much each time it does not fit, up to the whole window of the model. `weigh` also asks again about every idea nothing was said about, and keeps the word of each round at once.

**A click says what it hit** (`element_at` in `omni_desktop`, `hit` in the answer of every click). Asked for 845 ÷ 13, an agent pressed Nine in place of Eight, saw that 72.69 could not be right, found nothing wrong in clicks that all said "ok", and gave it as the answer. Now each click names the control
that stood at its place just before it (2 ms on Windows; empty where the system does not tell), and the agent is told that a result it can see is wrong is no answer.

**No step goes into a window it was not meant for** (`in_the_way` in `omni_desktop`, asked in `execute_batch` and `click`). Between the look at a window and the clicks, the check of the step takes seconds; the person's own program came to the front in that time and got seven clicks meant for the calculator. `hand.py` had this check, the newer batch
did not. Now the window is brought up again first, and before each click, drag, scroll and key the system is asked who would get it; if it is another program, nothing is done from there on and the agent is told. Windows only for now. Checked with stand-ins, not yet once more on the live screen.

**What a job opened is closed when the job is over** (owner, 31 Dec; `core/opened.py`). Only the agent for work on the screen did this (`desktop_loop.tidy`); what the main agent opened itself stayed. Now the gate looks at the open windows before and after each step that opens something and writes the new ones into the record of the job
(event `app.opened`), so it holds over a restart and for every ending. After the answer is out the worker calls `opened.leave`: the model is asked once, only if something opened is still there, which of it the person still wants ("open the calculator" stays, a calculator for one sum goes; the same question `TIDY` as before). Then `close_window` asks that one window
to close, as with its X. A window that was open before is never touched. Where the step named its window only that one counts, and where windows of several programs came at once without a name, none does (a browser window of somebody else had been closed along with the calculator). Nothing is forced, and work that is not saved keeps the program open (event `app.put_away` says what became of each). Windows only for now: on a Mac or Linux nothing is closed.

**The tool programs on Windows** (`mcp_servers/own_input.py`). The first Excel file after each start of the files tool was never answered: loading numpy looks at the standard input, where the tool waits for its next call. Now each tool program keeps that line for itself.

Tests: `test_opened_apps.py`, `test_state_delta.py`, `test_answers.py`, `test_activities.py`, `test_own_input.py`, `test_programs.py`, `test_taint.py`, `test_supervisor.py`, `test_ai_browser_pages.py`, `test_memory_at_hand.py`, `test_loop_talk.py`, `test_skills_library.py`, `test_contract.py`, `test_file_preview.py`.

### 15.36 Nothing works by itself any more unless it is needed: one gate for all background work (31 Dec 2026)
The owner: agents spawned on their own, far too many, and nearly none was needed. Measured over 14 days: 167 judged background jobs, 132 of them worth 0 or 1 of 10 (47 million tokens); 143 of 360 investigations had been asked for by
other investigations, the rest by six fixed triggers, an explorer every three hours and an idea put to the test every hour. The setting "quiet" had not stopped it.

`governance.py` is now the only place where work the platform gives itself can begin:
- **Noticed is not started.** The thinking, the news, reports, the Overseer's playbooks and Together only call `governance.found`. The six triggers (`delegation.detect`), the list of ready-made specialists and the follow-ups that started by themselves are gone.
- **`classify`**: everything noticed is judged in one go (gathered for half an hour; what has a time, at once) against numbered intents: goals, commitments, what the person asked in the last days, their own plans, the projects they work in. Outcome: ignore,
  save (memory), tell, or look into it. Code then checks: it serves an intent of the list, something changes by it, it is new, there is something exact to find out, and the day has room. Otherwise it is saved with the reason.
- **Contract** (`Discovery.contract`): objective, reason, goal, expected outcome, when it is done, agents, minutes, tokens, who allowed it. What repeats, changes things or takes more agents is for the person to allow.
- **`refused`** is asked by `worker.claim_one` before any job the platform gave itself: no contract that holds, no start, whatever put it into the line. A changed objective voids it. `core/loop.py` lets only the allowed number of helpers join.
- **`supervise`** runs in the scheduler every 30 seconds, without a model: used up = told to answer now, stopped when it goes on; goal reached, or never allowed = ended; self-made plans without a contract are switched off, the idea is kept.
- **Settings** (`activities.get_settings`): `attention` per day (goal 10, project 10, world 5, opportunistic 0) and `contract` (2 agents, 30 minutes, 600,000 tokens: half of the good jobs had used 580,000). Jobs → Autonomous → *Change*. With opportunistic 0 the
  explorer and the testing of own ideas do not run at all.
- The weekly self-improvement job is delivered switched off and was switched off once; who switches it on in Jobs has decided so.
- Work of the person is not touched by any of this: chat, their schedules, a step of their plan, an investigation they order.
`tests/test_governance.py` holds the owner's test: 100 unrelated discoveries start nobody, also when the model wants to look into every one of them.

### 15.37 The memory plan, phases 0, 2 and 3: one door, and what is about the person lies encrypted (31 Dec 2026)
Plan: `docs/evomind-unified-memory-plan.md`. Retrieval on 85 real questions stayed as it was (right one first 31, among eight 73); the median went from 101 to 86 ms.

- **The database asks who is asking** (`door.py`). Every session has a name (`info["who"]`): the platform, or an agent with its circle and jobs. PostgreSQL row-level security (`RULES`) shows only what fits; a session without a name sees nothing and a
  warning is logged ("a question to the memory without a name was answered with nothing"; in tests `NobodyAsks`). `PlatformSession` is for platform modules, `SessionLocal` stays nameless for the side of the agents. `benchmarks/memory_wall.py` tries 32 ways around it.
- **Logins**: programs use `agentoodle_app` (`APP_DB_PASSWORD`, no superuser); only the API has `DATABASE_ADMIN_URL` and makes tables, rules and foreign keys at its start. So the API starts first when the schema changes.
- **One form**: `EvoAssertion` has domain, memory, cognitive_type, origin, told_by, privacy, shared_with, last_used, helped, hurt; `EvoLifecycle` notes every change of state; `evomind/catalogue.py` holds the drawers as rows. `evomind/house.py` sorts 25
  entries every five minutes from the scheduler, only when nobody's work needs the model.
- **Personal** (`evomind/personal.py`, `seal.py`): profile, what was learned about the person, their position, what matters to them in their apps and the memory documents (owner.md, memory.md, …) are records in the vault, each with a key of its own; every
  version stays, except of the position. `held(db, name)` gives one to change; it is kept when `db` commits and lost when it rolls back. No copies: not in EvoMind, not in the event log. `personal.entries()` shows all of it in the one form.
- **What connected apps brought** (`privacy` personal, confidential, highly_sensitive) is locked in the tables: content, title, name, evidence and vector. The columns open themselves (`SealableJSON`, `SealableText`), so code reads them as before; SQL cannot look
  into them: search them after loading (`_matching` in `api/routes/memory.py`), find a name with `EvoEntity.called(name)`. The raw entries in `integration_items` are still plain.
- A program without the vault's key no longer makes a new one (`store._kek`); the scheduler now has `./data` mounted.
- Facts of the vault that stand in front of every agent have `at_hand` there; the unencrypted copies are gone.
Tests: `test_the_door.py`, `test_personal.py`; tests use a vault of their own (`conftest.py`).
Open: the person settling contradictions, the writers saying origin and who told it, tokens per job before and after.

### 15.38 The memory plan, phases 4 to 8: failures, the graph, one package, the life of a memory, what lies ahead (31 Dec 2026)
Retrieval on the 85 real questions: the right one stands first for 39 (31 before), among eight for 74 (73); median 80 ms.

- **What went wrong** (`evomind/failures.py`): kind "failure" with attempted, error, cause, worked, conditions, tool. Written by the model that reads a finished run (`overseer/playbook.py`, `failed`), told before such work and at the failing tool
  call (`core/loop.py` `_learned`, `_wrong_before`). No table of error patterns any more. A job leaves its whole episode (`work.complete_episode`).
- **The graph as a memory** (`cognition/graph.py`): `connect` (how two things hang together, with the proof of every link), `changes`, `merge/split/different` (all can be taken back), `settle` (the model decides doubtful pairs). In the memory tool: `connected`,
  `changed`. API: `/api/v1/cognition/graph/...`.
- **One package** (`evomind/package.py`): `gather` in the plan's sections, `for_job` for an agent that begins (nearest memories, meaning at least 0.7, event `experience.offered`). It replaced `evomind/context.py`, `cognition/context.py` and two classes.
  Meaning and words are merged by rank (`recall.merged`). Measured and left out because results got worse: the walk along the graph in the search (22 first instead of 32) and weighing by age (28 to 32 instead of 34).
- **The life of a memory** (`evomind/lifecycle.py`): exact copies are put together, near ones compared by the model (same, newer replaces, contradict, different), contradictions the evidence cannot settle become questions to the owner, texts that give
  orders and may come from outside are held back, one memory an hour is held against its original job, what did harm in two jobs is not given any more. Every step can be traced and taken back: `/api/v1/memory/nodes/{id}/trace`, `/restore`,
  `/memory/health`, `/memory/questions`. `evomind/house.py` runs it every five minutes when nobody waits, each part in its own `try`.
- **What lies ahead** (`ahead.py`): intentions are read out of what the person writes (what, for whom, their sentence, due when or upon what, done when) and kept in the vault as `owner_intentions`; only words they really wrote count. `everything()` is the one
  list over intentions, goals, plans, reminders, promises and what waits for them; `next_for_you()` what is worth a look now. Their pages keep working. Read by the thought (`THEY_MEAN_TO`), the gate (as a goal; private ones not) and the memory tool
  (`ahead`). Nothing is done with one by itself. API `/api/v1/together/next`, `/ahead`, `POST /ahead/{id}` (do, later, done, never).
- **Every guess has its day** (`cognition/reasoning.py`): after five days a guess is held once against what was learned since (`settle_due`, column `checked_at`), after seven it is let go. Outcomes feed `rate` and `own_record`.
Tests: `test_failures.py`, `test_graph_memory.py`, `test_package.py`, `test_lifecycle.py`, `test_ahead.py`.

### 15.39 The memory plan, phase 9: agents learn from each other (31 Dec 2026)
- **Lessons** (`evomind/shared.py`): when the memories are sorted, the model also says what of an agent's private memory would help others, with everything private taken out (`for_all`). It becomes a shared entry of kind "lesson"; the original stays private.
  Never out of a job that read things from outside, nor from what is highly sensitive. Who may read both gets it once (`twice`).
- **Claim, evidence and use stay apart** (`proof`): who claims it, whether it was held against its job, in how many jobs and for how many agents it held. Ten uses by one agent weigh less than three by three (`weight`). When it did harm, the condition under which it
  does not hold is written to it first (`unless` in `playbook._LEARN`, `not_for`); it is given up when it goes on doing harm.
- **Nobody learns a way round a refusal** (`failures.was_refused`): a blocked or not approved call is no failure to be learned from.
- **Trust by kind of work** (`overseer/trust.py` `records`, `words`): from answers that were checked by others or the person, never from what an agent says of itself. Stands beside the kept agents when work is given away and beside the entries when two memories are
  compared. Never loosens a permission; violations stay one record.
- **Working memory of a job**: `notes` has `for_the_others`; the others on the job read it at their next step, and who does what is told to all. Events `job.board`; it ends with the job.
- Sorting read nearly nothing before: lots were too long and the model described the drawer where its key was expected. Both are put right in `catalogue.sort`.
Tests: `test_collective.py`.

### 15.40 Connected apps were not understood any more: a write without a name (31 Dec 2026, 17:41)

`integrations/platform/service.py: extract` is called by the worker with a session of its own that does not say who asks (door.py). Reading gave nothing, and writing the first thing found was refused by the database, so what was
new in the connected apps stayed unread from 17:19 on. Now `by_platform` also takes functions that wait (`async`), and `extract` is one of them. The tests could not see it, because the database they run on refuses nothing and the
sessions of tests look at everything: with `AGENTOODLE_MEMORY_STRICT=1` a write to a guarded table without a name fails too, and the test calls `extract` as the worker does. All 1,479 tests passed with it; no other place was found.
Housekeeping of the memory (house.py) waits while a job of the person runs. A measurement that starts jobs of its own holds it up as well: 3,810 unsorted entries did not move for an hour because of mine.

### 15.41 The pages of the memory, and context from every source (plan phases 10 and 11, 31 Dec 2026)

**Pages** (`evomind/pages.py`, `static/memory-pages.js`): Knowledge → Memory has the tabs Work, World, Agents (the ten memories of each), Context, Graph ("How are these connected?") and Health; the Profile holds everything
remembered about the person (locked without the owner's sign-in), Observability says who read what, Together has "Next for you". What waits for the person, and what they promised, can now be answered there too (Do it, Done, Not now,
Never; kept under `ahead_answered` in the vault). An approval is only decided under Access.

**Context** (package `perception/`, plan section 11):
- `register.py`: one list of all sources in six groups. The switch is the row in `overseer_sensor_status` (also `connect`, the reading itself); connected apps are listed as they are. `alive()` is the sign of life, `watch()` says once
  that a source which is on has been silent for a day (event `source.silent`). To add a source: one `Source(...)`, something that calls `gather.keep` or writes an event, and its kind in `connect.EVENTS`.
- `gather.py`: sources without a store of their own. What they bring lies sealed in the vault table `perceived` (90 days after it was understood). Browser: the tool `browsed` of the program on the computer (the program has to be
  restarted once), titles and sites only, the address without its query sealed. Weather: open-meteo.com, position rounded to 0.1 degrees. Calendar links lie in the vault (`calendar_links`) and are shown and logged nowhere.
- `voice.py`: voice messages of the owner to their Telegram bot, by Whisper in the platform's own Python. Switching Voice on fetches the language model (145 MB) once.
- `connect.py`: every 30 minutes when nobody waits, at most three readings of 24,000 characters each, new and known together. One model call says what is worth keeping, what it belongs to, what belongs together across at least two
  sources, and what it wants to see whole the next time. Kept memories have kind `context` and the class of the strictest source; the rest is offered through `proactive.offer` (kind `context.together`). No agent is started.
- `mcp_server.py`: agents outside read what is common only (their sessions had no name since 15.38 and found nothing), and have the tool `tell`.

A first dry run on the real data gave the model 1.7 million characters of known memories for 47,000 characters of news, and it answered poorly: so the known ones count towards the size, and a long one is given by its title, which is said.

**Every source in the list is read by `connect.py`** (`EVENTS`, `PRIVATE`, the diary, the connected apps, `perceived`); `test_every_source_that_leaves_something_is_read` fails for one that is only listed. Long sessions of coding agents are told
by what was asked and brought whole when they matter. Screen and used programs are read out of `overseer_events`, since private events never go into the common log. Voice arrives as a message of the person; weather stands beside what is read.
The table `perceived` is made by whoever opens the vault first (`vault/store.py` loads the models of all vault tables): without that a program that never loaded `gather.py` had none.
An Overseer finding `duplicate_work` merges two equal jobs that run side by side: a comparison of agents has to run its jobs one after the other.
**A second look** (`connect._checked`): the first readings live said the same connection four times, joined things that only happened at the same time, and kept "tasks were fetched". So what the quick reading proposes is held against its
original texts, what is known and what was said before, by a second call that is only made when there is something to check. Those first 17 entries and 5 offers were taken out and that stretch is read again.
Tests: `test_perception.py`, `test_memory_pages.py`. Not verified: a real voice message (the language model is not fetched yet), a real calendar, the history of a real browser (the switch is off until the person turns it on).

## 15.42 Tables are held against what was read; a start does not fail on an open question; jobs nobody works on end (31 December 2026, evening)

**What an agent types from memory is not a source.** `core/sources.py`: a job had read 18 orders, saved whole, and then typed all 18 into its program: 15 of the 18 lists of goods were invented and one order number stood in 16 rows. A table (xlsx, csv, tsv)
that a program leaves is now held against everything that came back in the job. Only values the agent TYPED into the program are looked at; loaded and reckoned ones are not. Told with the row: a typed value that stands in no source, and a value that belongs to
another entry than the rest of its row. It comes with the result of the program (`held_against_what_you_read`) and once more when the agent wants to answer without having put it right (`Loop.loose`). No site or table is named; the agent decides what is its own words.
**Lists** (`ai_browser/operations.py collect_items`): any selector a click takes; when it fits nothing, the answer names what repeats on the page with the selector for it; an entry further down a list that loads as one scrolls is scrolled to again after the one before it was opened.
Programs open `_browser_data/...` directly. The browser runs in the host program, so this part needs one restart of it.
**Start** (`door.lock`): the rules in the database were laid again at each start, which needs each table for oneself; with a long question open on the log the start failed twice (20 s). They carry a mark now and are laid again only when the program or somebody by hand changed them.
**Running, held by nobody** (`worker.claim_one`): a job marked running without a holder in which nothing happened for 30 minutes ends as failed. Two such had been left by a measurement that was cut off, and looked like work the platform had begun by itself.
Tests: `test_sources.py`, `test_worker_restart.py`, `test_ai_browser_pages.py`, `benchmarks/memory_wall.py` (34 of 34 on a real PostgreSQL).

## 15.43 The main model had lost 98 % of its window; pictures in the chat; who uses a tab (31 December 2026, night)

**The window** (`llm/window.py`). In a minute full of refusals (HTTP 429) the weekly measuring wrote 8,131 tokens for the main model instead of 479,729. For six hours (08:57 to 14:53 UTC) every agent got most of its tools cut off (`fit_tools`: no `code`, no `files`) and its reading shortened: a question about an Excel file on the computer could not be answered. A refusal or a server error now ends the measuring without a result (`Busy`); a text without an answer counts only when a small one is answered right after it; and a window under half of the known one is believed only when it is found twice (`_believed`), also after a call that went well with less (`stepped`).
**Who uses a tab** (`loop._small`): the `agent_id` of a browser call is said by the platform alone. The model had written "default" there and was refused its own tab in the next call.
**Pictures.** A look at a page counts its pictures; `find="picture"` (or a word such as "logo") lists them with their address (`ai_browser/page.py`; needs a restart of the host program). `web fetch` of an address that is itself a picture says so and how to show it. A picture in an answer that lies elsewhere on the computer is copied to `outputs/pictures/` and shown from there (`loop._shown`): the chat had shown the path in brackets.
**The rules for answers** (`loop.HOW`): what the agent adds from its own knowledge is marked as that and never stands under a source that does not say it (capitals under "Source: Wikipedia" that the page does not have, one of them out of date); asked for simple terms, it uses them.
**The disk was full at 20:39**: tests failed with "disk is full" and the control program of Docker Desktop stopped answering; the containers went on. The page file (32 GB) shrinks only with a restart of the computer.
Tests: `test_window.py`, `test_one_loop.py`, `test_web_pictures.py`, `test_ai_browser_pages.py`; two tests that depended on how busy the computer was no longer do.
**The diary in the memory** (`evomind/pages.py`): the drawer Diary said 0 while `together_diary` had 7 entries; it is now read there, and its text is shown on the memory page only to the owner who signed in. Test: `test_memory_pages.py`.

## 15.44 A list was read one place off; whose time it is; past chats that nobody read (31 December 2026, late evening)

**The page before** (`ai_browser/page.py quiet`, `watch`). Blinkit shows the order it showed last until its server has answered. `collect_items` saw a page that had changed and stood still, and read each order from the place before it: 18 orders of December on the site,
13 in the table, each with the address of another one. A page that still asks its own server (fetch, XHR) does not stand still now, whatever it shows: up to 2.5 s for any step, up to 10 s for an entry of a list (`ARRIVES`). Addresses a page holds open for news (over 8 s) are left out of it.
An entry is read once two looks in a row are the same, and down to its end (`page.settled(whole=True)`, `joined`): Blinkit has only what is in view on the page, so a long order came without its number, and scrolled down it was without its goods.
A picture of the full page shows such a page empty; one of the window is right.
A list that loads as one scrolls stands at its beginning again once its entries were opened. `collect_items(start=21)` then answered "the list has 10 entries"; the agent took every order for listed twice and read 20 orders of November (2 min 30 s of tools, 2026-12-31).
Now `start` loads the list on by itself (`_loaded_to`), the end of a list is only said when it was reached, and `list_now` tells that the page went back to its beginning. Needs the desktop helper restarted.
**Calls written down as the answer** (`core/tools.py Hand.written`). The model wrote its next two calls as plain text; the job ended "completed" with that as its answer and without its Excel file. A reply that is nothing but calls of tools that are there is now carried out.
A snapshot of a page now says that it lists only what can be used, and that the words are told by `browser_get_visible_text`: the agent had looked for the goods of an order in snapshots and taken them for not there.
Open: in a chat the second reader comes after the answer. When it finds that the work itself is not done, nobody goes on with it; the fault is only kept (`doubt`).
**A failed job that stood as running** (`worker.py`). A program outside the queue (`benchmarks/notes_help.py`) left four failed jobs as "running"; the platform told the person "Still working on" them, and took that message for a sign of life. Now its own messages do not count, and a job nobody holds whose last word is `task.failed` is closed after two minutes.
What the time was too short for is named with its words (`go_on_with.entries`): an agent had taken 16 of 18 for all.
**Tables held against what was read** (`core/sources.py held`): a sheet in which nothing stands that was read (a summary with its own headings) is the agent's own work. Five notes about the heading "Total December Orders" had come while the real fault went unseen, and the answer spoke of them.
**An answer put right** (`loop.READ_AFTER`): the total in a chat answer was made up (the table was right); the second reader found it 40 s later, but the new text spoke of the reviewer and called the table wrong. It is asked for the same answer now, with only what was wrong changed.
**Standing aside is not working** (`activities.aside`, event `agent.goes_on`). Work of the platform stands aside while the person waits. That time counted: a job was told that its 20 minutes were used up before its first step, and "still working, 0 steps" came as news. The supervisor, the updates and the page Autonomous leave it out; the page says that it stands aside.
**Who stopped it** (`loop.stop_reason`): whoever stops a job writes why into its error; only the person needs no reason. What the supervisor had stopped stood there as "stopped by user".
**Past chats** (`cognition/histories.py Antigravity`): only the plans in the first of three folders were read. All three (`antigravity`, `antigravity-cli`, `antigravity-ide`) are read now with what was said and done (`transcript_full.jsonl`). CASS itself does not know the folder of the IDE.
**CASS** counts for 30 s and more on this computer; the limit was 30 s, and the page showed the figures of the day before (`cass.COUNTING`).
**Schedules** that are stopped do not name a next time any more.
Tests: `test_ai_browser_pages.py` (an app that keeps the entry before), `test_governance.py`, `test_sources.py`, `test_universal_memory.py`. The host program has to be restarted for the browser, the past chats and CASS.

## 15.45 What worked stands in front of what failed; how it was done is told; a job is learned from at once (31 December 2026, 23:30)

The same request (orders of a shop into Excel) had gone well at 22:01 and badly at 22:36; the run at 23:00 was told of the bad one only, read "this tool fails here", got advice about charts, and took one call for each click again. Four causes, all in the shared memory:
- **Of the same thing remembered several times** (`evomind/package.py _worth_most`) the closest was taken, whatever had come of it. Now: the one whose job was graded best; the newest ungraded one only when none did well (an ungraded "the names are only pictures" was believed over the page itself).
- **How it was done** (`evomind/ways.py`, event detail `way_of`): an agent was told what came of earlier jobs, never the way. Now it gets, as background and not as a plan (owner: "let it decide"), every call of the best earlier job with this request, with arguments, in order, its grade and what was found wrong. Jobs graded under 50 are not shown as a way; one that is not graded comes with what the second reader found. Only the agent's own jobs for the same words; else the job of the closest memory it was given. Long steps are on the shelf, refused ones are left out.
- **A wrong path that is right again** (`evomind/failures.py`): each record says in how many jobs its tool has worked since it was written (`_since`), and the learner names the entries a run has shown not to hold (`outdated`), which are then written anew, the old words kept.
- **Learned as what it was** (`overseer/playbook.py learn`): the kind of work is what the model named after the run, not the book that had been guessed before it. The list of kinds the model chooses from was cut at 60 by the alphabet ("web data extraction" was never on it); it is whole now. For a request that was made before, its own kind decides which book is given. The guides of up to three tools close to the request are given at the start (`about_fitting_tools`), not only after the tool was used.
- **Learning has its own line** (`overseer/brain.py learn_forever`, `learning.soon`): it stood at the end of the round that reads the news and began anew with each restart; the last job learned from was over two hours old. One job at a time, when nobody waits for the model, or 15 minutes after the job at the latest. When the model gives no answer the job is come back to (five times); before, all waiting jobs were passed over for good. `/intel/run` does not learn any more.
- **Two answers to the same request are held against each other** (`playbook.learn`, `ways.best`, `ways.top`): graded each by itself, 13 orders of 18 got 95 and "everything right". The grader now gets the answer of the best earlier job with this request and says which gives more of what was asked (`better`); the event keeps the job that is ahead (`best`), and that one is shown. A grade under 50 later (the person's word) takes it down again.
- **The end of a list** (`ai_browser/interaction.py scroll_to_load`): 1.5 seconds without anything new were "reached_bottom", and ten of eighteen orders were all there was. Now the tool waits for what the page itself is asking for (requests on their way, up to `PATIENCE` seconds), and goes up and down once more before it says so. Only the end takes a second longer. It also says what was loaded (`loaded_now`: the first and last new lines): for the orders of one month an agent had scrolled through all 629 of all years.
- **Drafts of a program** (`ways._anew`, 1 January, 00:40): the way showed the cut beginnings of three drafts with a mistake in them, and two runs copied them with the mistake (pack sizes in place of product names). A draft that was written anew is now named as one, with the step that counts; the versions that count stand whole (`WHOLE`, the last ones first). The log keeps 4,000 characters of a program, so a long call is also kept whole on the shelf (`arguments_ref`, `core/loop.py _log`).
- **Headings of rows are no values** (`core/sources.py _headed`): the check of tables named "Total December Orders" as a value without a source. To please it an agent made a right file anew from an older data file, and the names were wrong again. Where the first column of a sheet is typed and what stands beside it is not, that column is the headings.
- **What stands in a table is told with the program that wrote it** (`sources.standing`, result key `tables_as_they_stand_now`): the wrong file above was called right by its maker and by the second reader, because nobody had been shown what was in it. It also saves the step of opening the file again. The log has it as event `table.stands`, so the grader sees it too.
- **Put right before it is named as missing** (the rules in `core/loop.py`): a run had 36 of 37 goods, knew that its own program had dropped the last one, and told the person so in place of putting it right. The rule had only said "flag anything incomplete".
- **Work that leaves files is read over before the answer, in a chat too** (`Loop._read_first`): read afterwards, only the words of the answer can be changed, and one was changed to "the sheet now includes the missing item" while the file stayed as it was. Chat answers without files still go out at once and are read afterwards.
- **`browser_collect_items` with much text** shows the first two entries whole, no longer 240 characters of each (that was the menu of the page).
Result, the same request in a new chat without help, each file held against the shop's own values (18 orders, 37 goods, 7,012): 01:02 all right in 7 min 8 s; 01:10 all right in 5 min 21 s. Before these changes: 12 min 56 s without any name of a good, then 10 min 21 s with 36 of 37.
Harder practice tasks (1 January 2027, from 01:26), each in a new chat without help:
- Pop-ups, new window, late text, frames, shadow list: all six right, 8 min 40 s, of which 7 min 53 s the model (17 times "busy"). The guard had refused `browser_answer_dialog` as a phone call, because "dial" stands in "dialog": `overseer/policy.py` `tool_to_action` takes the word dialog out before it looks. Whatever really dials is refused as before.
- A long form: sent without the date, and told as right; the second time with 11/03/15 for 15 March 2027, told as right again. The page's calendar takes notice of a date only when a key goes up, and puts what it understood into the field when the mouse button goes down. `ai_browser/operations.py`: `fill` presses Shift after filling a text field, so that such fields take notice; `_not_kept`: before a click that sends a form, the fields filled in or typed into since are looked at again, and when one is empty or holds something else (another way of writing the same is no change) the form is not sent and the agent is told what it put in and what stands there now. It is told once; the same click again sends the form as it is.
- New York seasons with more than 45 wins (search box, two pages): read and searched right in 1 min 18 s, but two of the three seasons went out with the year of the row below; the second reader put it right 2 min 48 s later. `core/sources.py` `mixed`: before an answer with a table goes out, its rows are held against the rows of all tables that were read in the job (tabs of a page, strokes of a written table, files behind `data_path`); values that stand in the same columns there, but in different rows, are told to the agent once (`core/loop.py` `_mixed`, event `table.loose`), and the agent decides. Over the last 250 answers with a table it found just these two rows, and two needless notes about other wording.
- The same again (5 min 52 s, 5 min 4 s of it the model): right, but by luck. The agent had typed the second page into its program from memory, with invented figures, while the page lay in a file. `core/sources.py` `retyped`: rows of data that stand in a program are held against the rows that were read; what is not the same comes back with the result of the program (`typed_and_not_what_you_read`) and the agent decides. Over 407 real programs it spoke up twice, once needlessly.
- `core/gate.py`: a batch of browser steps is parted before a button that may send or pay, and the rest was counted from 1 again ("Step 1 did not work" for the eleventh). The number is that of the whole batch now. Steps inside a batch are looked at by the gate like single ones.
- `ai_browser/operations.py` `_draws`: before a click the page has to be drawn, one picture soon after the other. With 0.1 GB of memory left on the PC a new page had none for up to 15 seconds, and the click ran into its time limit.
- A harder one it had no notes about (teams with "New", 63 seasons on three pages, more than 46 wins, the fewest wins): all right, 12 min 7 s, 8 min 46 s of it the model. It copied the name of a saved page with a slip and opened all pages anew. What the browser saves has short names now (`_browser_data/text_akmz.json`), and a program that names one that is not there is told which ones the job has saved (`core/loop.py` `_code`, `not_there`). A page that is not drawn within 6 seconds is clicked on the element itself (`without_picture`) instead of running into the time limit.
- Quotes on a page that loads as one scrolls: told 10 of 100, as all of them. The browser had drawn nothing for more than a minute (right after a rebuild and restart, with 0.2 GB of memory free), and a page only hears of scrolling with the next picture. `ai_browser/interaction.py` `drawn`; `scroll_to_load` tells the page of the scrolling itself when there is no picture, waits up to 10 seconds at the end, and says `not_drawn` with `has_more_possible` instead of `reached_bottom`; clicks (`_press`, also in `collect_items`) and filling in (`_into`) do without the picture when the element is there and may be used. A page whose opening had not got through is opened anew instead of "already there"; a step in a batch may have its name under `tool` or `name`.
- The quotes again: all right (100 quotes, 50 authors, the first six and a tie), 6 min 7 s, 43 s of it the model. Two minutes went into clicking quotes that have nothing behind them: `collect_items` clicks three, and when none of them does anything it stops, gives the words of all entries and says so (`nothing_behind`; with `start` the others are clicked all the same).
- The 32 mystery books into Excel: every cell right, 12 min 43 s, 477 s of it the model. The category page did not open within 30 seconds, and `classify_failure` called that an "unexpected interaction failure", not worth a second try: the agent left the browser and read pages one by one for eight minutes, until `collect_items` read all 32 in 13 seconds. It is now `page_slow_to_open`, to be tried once more.
Tests: `tests/test_ways.py`, `tests/test_sources.py`, page `/late` in `tests/test_ai_browser_pages.py`.

## 16. Overseer, leaders, helpers, standup (1 January 2027, from 11:00)
What the owner wants: the Overseer leads the whole platform around the clock; every job has a leader who knows everything about its own helpers; agents of every kind can be made and given work; then a standup. Seven phases, each tested, live and pushed before the next.

### 16.1 Phase 1: helpers that begin, and a board that is true
- In the job of the mystery books the leader asked for five helpers "of the agent web". No agent is called so, none of them began, and the board of the job said "At work now" for all five.
- `core/loop.py` `_helpers`: an unknown agent name no longer stops a part. It goes to a helper of this job with the tools of its leader, and the report tells the leader so, with the agents there are. `instructions` in a task makes a specialist for this job
  (`core/agents.py` `for_this_job`); who is needed again is kept with the tool `agents`.
- The board (`_where_it_is`): a helper stands there as at work when it has begun, and as done, failed or stopped when it has ended. Others read only the latest of each. Events `agent.started`/`completed`/`failed` carry `key` and `leader`.
- Tried live (job 1d26ce3e, 56 seconds): four helpers began and ended, and the board said so. The checker had begun together with those it was to check; the tool `helpers` now says that all of one call begin at once and who needs findings comes in a later call.
Tests: `test_one_loop.py`, `test_collective.py`.

### 16.2 Phase 2: the chain of command
- `jobs/team.py` `of(db, tasks)`: for each job its title, leader and helpers with their state, read from the events of the job; no table of its own. A kept agent leads under its own name. Where the job was given to the main agent, it leads that one job in the Overseer's
  name as "Leader of <title>". The title is how the request begins, or what the leader says itself with `lead_as` when it calls helpers (`trigger_json.lead_as`). A short question costs no step more.
- The side panel of a job shows the team: Overseer, leader, helpers, helpers of helpers. `GET /jobs/card/run:<id>` has `team`; `GET /executions/<id>` now has a leader for every job.
- Tried live (job 2dcf5d35): the leader's name and team were right, but the checker began with the others again. So a helper can have `after`: it begins when the named ones are done and gets their reports with its task. Who waits stands on the board as waiting; a ring is refused.
Tests: `test_team.py`, `test_one_loop.py` (`..waits_for_those_it_checks..`).

### 16.3 Phase 3: who sees what
- The Overseer (the main agent) sees everything. A leader sees its own helpers, and theirs: memories, and the jobs they led with every step (`evomind/access.py` `led_by`, from the events `agent.started`). Another leader's only with `sees` in the tool `agents`
  (a permission of the kind `agent`; then that one's helpers too). `access.sees_job` says the same for jobs; the tool `job_status` keeps to it (`jobs/service.py` `own_jobs`).
- A helper sees its own work, the common memory and what its leader hands it. Also one without a name of its own, which works with the tools of the main agent: until now it had the main agent's sight as well. `access.as_helper` marks what a helper does; `access.who` is the name
  the database is told (`helper:<key>`), so the rules of the tables (door.py) hold for it too.
- Who read what: the list under Memory names the helper itself, no longer the agent whose tools it used.
Tests: `test_memory_access.py`.

### 16.4 Phase 4: every kind of agent
- No code for each kind: whoever makes an agent (tool `agents`) chooses four things, and a kind is a choice of these (`core/agents.py`, `kinds` gives the words for the page).
  `lives` kept | chat | job. `remembers` always | job | never. `acts` freely | asks | reads. What starts it: it is given work, or a plan of `schedule` with `agent` (a time, again and again, without end, when something happens).
  Persistent = kept; Ephemeral = job; Session-based = chat; On-demand = no plan; Scheduled, Recurring, Event-triggered, Long-running = its plan; Temporary stateful = remembers job; Stateless = remembers never.
- Held to by the platform: a temporary one is retired when its job is over or its chat deleted, and its name is free again; `lives` kept keeps it. Called twice in one job it goes on with its earlier talk. Without memory it is given none, has no memory tool and nothing of it is recorded.
  `gate.acting`: who helps an agent is never freer than that one. What a kept agent does as a helper is now recorded as its own work, so its leader sees it.
- The fixed end of an agent's run after 30 to 480 minutes is gone; a run ends with its job (`lifecycle/manager.py` `clean_up`).
- Tried live (job b438ed54, 33 seconds): an agent for one chat, without memory, only reading, did two tasks right.
Tests: `test_agent_kinds.py`.

### 16.5 Phases 5 and 6: the Overseer leads, and the standup (`overseer/lead.py`)
- `look` runs every minute in the Overseer, all day. It reads every job under way (`under_way`: leader, helpers, steps, what it waits for) without asking a model. A model is asked only when a standup is due or a leader goes round in circles (the very same call failed three times since the last look).
- Due: after 10, 20, 40 … minutes of a job, and after half of that when several jobs of the person run at once. Short jobs cost nothing.
- `hold`: each leader answers from its own talk (`working_state`) what is done, next, blocked, needed from the person, and what others could use. It is asked beside its work, which does not stop. `together`: the Overseer puts that next to the record, and where they differ the record counts.
  The person gets one short word for all jobs (thread job-updates, the bell), and a leader gets a word where it helps (`job.told` by overseer): another way, or that another has it already. It never stops what the person asked for and allows nothing: the guard stays separate.
- Without the model the record speaks (`jobs/updates.py` `line`). Work the platform gave itself is followed as before (`updates.tell`).
- In the chat: the tool `schedule` has `jobs` (who leads, who helps, how far), `standup` (asks all leaders now) and `tell` (a word to a leader). A leader sees, holds and ends only jobs it may see. The side panel of a running job shows its last standup.
Tests: `test_lead.py`.

### 16.6 Phase 7: each kind tried live through the chat (2027-01-01)
| Kind or way of working | What was tried | What came of it |
|---|---|---|
| Interactive, reactive, on-demand, stateless, session-based | Unit Checker, for one chat, two conversions | both right |
| Ephemeral, delegated, collaborative | three helpers look up Django, Flask, FastAPI; a fourth checks them | the fourth began when the last of the three was done; table with two sources each |
| Persistent, recurring, autonomous | Phase Seven Clerk counts a folder every 2 minutes | right five times in a row, the difference from its own memory |
| Event-triggered, event-driven | Phase Seven Doorman on a new file | began in the second the file came, told its first line 16 to 20 seconds later |
| Scheduled | one look-up three minutes later | ran at its minute |
| Temporary stateful | Keeper Two reads a file in its first task and is asked about it in its second | knew it, without reading again |
| Batch | all 26 books of a shop's category | 83 seconds |
| Human in the loop | Phase Seven Poet, which asks before each change, writes a file | one question with the exact change, one yes, written by the agent itself |
| Long-running, continuous | two programs of 400 and 440 seconds side by side | both ran to their end; the standup came by itself after 5 minutes |
| Proactive | nobody asked | the platform noticed that the two-minute plan brought little and asked whether hourly would do |
| Standup | asked for in the chat; and by itself after 10 minutes | 15 seconds for two jobs; the second said rightly that the job waited for a yes |

Found and put right: work for an agent with a name was done by the leader in its name when that agent was there already, so its rules did not hold (the tool texts now say how it gets its work); an agent that asks also asked in words (`agents.HOW`); the kinds did not show on the Agents page, and a line break in a table cell showed as `<br>`.
The joint standup of two long jobs (after 5 minutes, by itself) showed four more, put right: a program that was given 500 seconds was cut off after 180 (`mcp_bridge.call_timeout` now keeps to what the call asks for); programs of two jobs or helpers ran one after the other (`python_sandbox.py` runs them beside each other);
the Overseer's word made a leader leave out waits the person had asked for (the request now counts before its word, said to both); the message to the person repeated each request whole.
The second joint standup showed the gravest: a leader whose only program still ran reported all four runs as done, the last with a time to come. Leader and Overseer now get from the log what gave a result since the last standup and what still runs without one (`lead._log`); the Overseer names what is `not_so`, and that, not the leader's word, is shown and kept.
Access, tried live (job 71e1f8d8): an agent read another's result without having been given access, because what the platform writes down of each job lay in the common memory. Those records (`access.OF_A_JOB`: job, result, failure, artifact) are now read by whoever may see the job; lessons and facts stay common, the main agent reads all.
Left as it is: a program started straight on the computer (not in the sandbox) still asks for permission, also a harmless one; that is the file protection (`fsguard.py`).

## 17. Talking with the platform: voice, names, leaders one can talk to, the platform's own MCP (1 January 2027, evening)
Built from `docs/VOICE_PRD.md` and what the owner added (the Overseer has a name that is the wake word; an MCP of the whole platform; the meeting only on the Agents page; a voice and a tone for every agent; tested by speaking).
Everything that changes the look of a page is switched off until the person switches it on in **Profile → The Overseer's name and voice** (`on`, `wake`, `news`, `meeting`, `widget_at_start`; PlatformSetting `voice`).

**Where what runs.** Hearing and speaking run on the PC, in a process of their own beside the desktop helper (`src/agentoodle/voice/server.py`, 127.0.0.1:8767, started by `/api/v1/voice/start` through the helper, `voice/host.py`; it ends by itself
after 10 minutes without a page). Only a page from localhost with a ticket of two minutes gets in (`ticket.py`). The page (`static/voice.js`) brings microphone (echo cancelling of the browser) and loudspeaker. What was said goes the way of a typed
message (`POST /api/v1/chat`, `spoken: true`): one history, no second backend. Models (396 MB, `~/.agentoodle-desktop-host/voice-models`): Silero notices speech, Zipformer writes along, Whisper base.en reads the whole sentence, Kokoro speaks (straight
through ONNX Runtime; pronunciation in `sounds.py`).

| Part | Where |
|---|---|
| One speaker at a time, the person first, critical before answers before important news | `voice/floor.py` |
| Wake word: the writer-along only has to come near the name, then the sentence is read and must hold the name (`hearing.NEARLY`, `Names.find`) | `voice/hearing.py` |
| Name, voice, tone, colour of every agent, kept in `agent.metadata["identity"]`; the Overseer's in PlatformSetting `overseer_identity` | `voice/identity.py` |
| Registry of voices with versions (`voice_profiles`); a voice described in words is a mixture the model chooses | `api/routes/voice.py` |
| Work over 45 seconds gets a leader with a name, kept and used again (`trigger_json["led_by"]`) | `overseer/leaders.py` |
| Talking to a leader beside its work; a change is a new version of the plan (`job.plan`), reaches the work and its helpers at the next step | `overseer/leaders.py: talk, versions` |
| Workspace of a leader on the Agents page (`#/agents?job=…`), microphone in the chat, Profile card | `static/meeting.js`, `voice.css` |
| The meeting of the person with their agents, on the Agents page, like a video call: tiles, who speaks, captions, people with their record, chat, full screen, minutes | `static/meet.js`, `voice.css` (`.mr-…`) |
| Who sits there: whoever does a job now; is nobody at work, those who have done something; else all. Anybody can be called in or let go, also agents whose job is over (`/meetings/finished`) | `overseer/meeting.py: people, invited, finished` |
| How it goes on: one call of the main model per word gives who speaks, its words from its own record, what becomes a job, whether the person's turn is next or the meeting ends. The next word is thought of while this one is spoken; words of the person drop it | `overseer/meeting.py: next_`, `api/routes/meetings.py` |
| The round that floats over the others: a window of our own with a soft edge, its buttons (Mute, Chat, Open, Close; no Pause, owner 2027-01-01) come out beside it under the pointer | `voice/orb.py` |
| The page that holds its microphone and loudspeaker (Edge, own profile, beside the screen and not in the task bar; seen only while the browser asks for the microphone). Ends when the round ends | `static/voice.html`, `voice/host.py: widget` |
| The platform as a tool (`platform`: open a page before the person, find what can be done, do it) and as MCP at `/mcp` (`platform_open`, `platform_find`, `platform_do`). Access, guards and keys are not in it; deleting asks | `itself.py`, `mcp_server.py` |
| What is kept: no sound (unless days are set), words of talks with leaders for good or as many days as set (`leaders.forget_old`), who was heard with what (`voice.spoken`) | Profile |

**Measured on this PC, through the page, with the voices of Windows (1 January 2027):** whole sentence 1.27 s after the end of speech (wanted 1.5), first sound 0.63 s after the text (1.5), silent 0.29 s after the person begins (0.2, not reached), first words
0.6 to 0.8 s (0.5, not reached), 2 of 97 words differently written and none wrong ("16GB"). Wake word: 6 of 7 strange voices for "Nova" and "Athena", 7 of 7 for "Overseer", nothing wrongly woken in 6 sentences that sound alike. Not measured: a real microphone, accent, noise, echo.

**Meeting, measured with the real model and the page (1 January 2027, computer voices):** first word 8 to 17 s after the start, answers mostly 5 to 8 s (two calls after each other had taken 26). In the last check all 7 requests for work became a job and the one mere question did not; one real job given out in
a meeting was done and its file is there. At first an agent said "Done, saved" though nothing had been done: the answer now begins with the work and with what is not done yet, before the words. Not tested: a meeting with the owner's own voice, and with several at work at once.

**Only the name.** Called by its name alone it gives a soft tone and listens for 25 seconds without the name. Before, a second "Overseer" left it on "Thinking…" for good (owner, 1 January 2027): `server.py: _heard, answered`, `voice.js: here`.

**Memory.** The speaking model kept the most it ever needed (the service held 2.9 GB after an evening); now it gives it back after each sentence (`speaking.py: gives_back`): 0.8 GB for the model, as fast. The same evening: numpy's unused threads (480 MB in each of helper, round and speech service) and whisper on MKL (1160 MB, without it 190, understands the same, 0.08 s longer): `host.py: SPARING`. All three together 3160 MB before, 730 after. With 15.7 GB in the PC that had helped to grow the page file of Windows to 30 GB and to fill the drive.
After a restart of the PC Windows brings back the hidden page of the round, without the round and as an empty window: the helper ends it (`host.py: _strays`).

**Learned.** Windows 11 slows programs without a window: reading took 1.7 s instead of 0.8 (`speed.normal` switches that off now, for the helper and its servers too). A window is put on top only while it is in front. A page that a test serves itself counts as foreign, and
Chrome then blocks its way to localhost. Whisper needs the titles of the jobs to write names rightly ("My Sower" was Mysore). **Cannot:** cloning a voice and feelings in a voice need models of 2.5 to 4.5 GB, more than this PC has room for.

### 17.1 It talks, it does not take orders: one call hears, judges, thinks, speaks (2 January 2027, 00:45)
The owner: "it feels like a chatbot"; "always on, not every time we should call them; what is unrelated it should filter out"; "not every question is a task". Before, each spoken sentence ran as a job with the whole instructions for work, knew nothing of the day, and answered "Yeah." in the room.
- `POST /api/v1/voice/talk` -> `overseer/conversation.py turn`: **one** call of the main model gets who the person is, what was said (whole; where they broke in, what they heard), `aware.going_on` and the sentence, and gives `for_me`, `thought`, `can_say_it_now`, `do`, `say`. Not for it: silence, and nothing is
  written down. Can be said: said, as a plain chat message, **no job**. Has to be looked up or done: half a sentence at once, and `do` begins as before (`_chat`, `spoken: true`). `thought` comes first on purpose: without it "tomorrow" in a ten day old mail became tomorrow.
- `overseer/aware.py going_on`: jobs under way, over, planned, what waits for the person, with the day each note was written and what its "tomorrow" was. `aloud(task)`: something looked up in a talk is no job; it is left out of the live page's jobs, the jobs table (`chatcaps/tables.py`, which also leaves out the asking job) and this.
- `commitments.py _matter`: mails of one subject are one matter; what was answered no longer waits. What the person offered carries their own words and `answered: false`.
- Switch `wake`: on = only after its name (the rest never leaves the PC); off = it always listens, and **every sentence heard in the room goes as text to the main model** (hosted), which decides. The owner chose off on 2 January 2027. What is not for it is not kept.
- Talk of others that cuts it off: it stops, and when the sentence was not for it, it goes on from the sentence it was in (`voice.js goOn`).
- What came of work begun in a talk is **told** (`GET /voice/talk/{task_id}`, `conversation.told`): the agent writes for the screen, and its list was read out line by line. The whole stands in the chat.
- `llm/priority.py IN_TALK`: a question somebody listens for goes out on a second line after 5 s of silence (`ollama.TALK`), not 30.
- Known: it takes 3 to 8 s to the first word; explaining, it still likes technical terms; of a mail that says "in 2 days" it once in a while still counts wrongly. Tests: `tests/test_conversation.py`.

### 17.2 The Overseer does it itself, and the Calendar (2027-01-02)

What was lacking: the Overseer said "removed" and "they are gone" while nothing had happened. Its tool for agents could not remove one, and it had no hand in the meeting. Now:

- **`overseer/at_once.py`**: what the person wants of the platform itself is carried out in the same turn, in a talk and in a meeting: open a page, meet now, plan / move / cancel a meeting, remove an agent (`services/agents.remove`: status retired, the record stays, `bring_back` undoes it), send out of or call into a meeting. `by_hand` carries it out BEFORE the words are spoken; what failed goes back to the model with the reason, is put right and really done, or truly called not done. Where a name may mean somebody else (`could_also_be`) nothing is done and it asks.
- In a meeting only what the person has just said is carried out, and no meeting is begun from within one (it read "standup" in its own title and began one meeting after the other).
- All fields of a deed are `required` in the schema (empty where they do not apply): left optional, the model left out the time it had worked out.
- **Calendar** (`overseer/calendar.py`, `api/routes/calendar.py`, `static/calendar.js|css`, table `planned_meetings`, sidebar entry after Agents), laid out like Teams: day, work week, week, month; meetings with agents, jobs by a plan, reminders, meetings that were held. Click or drag a free time = new meeting, drag one = move, click = join / edit / cancel. A repeating one is one row (`starts_at` = next time, `left_out` = times cancelled or moved). `people` empty = everybody there is when it begins.
- The scheduler calls `calendar.tell` each round: a notice 15 minutes before (`remind`) and when it begins (bell, pop-up, spoken news), and a card with Join on every page. A meeting never begins by itself; one nobody came to is `missed`.
- The agenda goes with the meeting (`meetings.agenda`) and the Overseer leads through it.
- Columns added to a table that exists must be listed in `db._ensure_compat_columns`; `create_all` only makes new tables.

### 17.3 One microphone in a meeting, and what was still missing (2027-01-02, 01:45)

- **The ball rests during a meeting.** `GET /api/v1/meetings/on` (`on`: a page holds the meeting; `waits`: its window is closed or loading again). `static/voice.js`: every window but the meeting's closes its microphone, says nothing, and shows the state `meeting` ("In your meeting"); the ball is pale and its first button opens the meeting. Pressing Start elsewhere does not take the microphone from the meeting. Afterwards it listens again only if it did before, and a muted one comes back muted.
- The ball tries again by itself when the speech service or the helper had just restarted; not where the person has to allow the microphone.
- **Meetings**: a page that is loaded again joins again at once (`/away` on leaving frees the meeting; without it, after three minutes of silence). A meeting nobody closed gets its minutes all the same: `meeting.tidy`, scheduler job `minutes-of-meetings`, every two minutes. `meeting.held` gives the last meetings' minutes to the Overseer (`meetings_held`) and to the next meeting (`earlier_meetings`), so open points are asked for. Removed agents are not seated in a planned meeting.
- **By voice** (`at_once.py`): `remind`, `cancel_reminder`, `stop_job`, `be_quiet` (voice setting `quiet_until`: only what is critical is spoken until then), `stop_listening` (mutes the microphone after the answer; not offered in a meeting).
- **Calendar**: Reminder button; reminders are made, changed and cancelled there (`/api/v1/calendar/reminders`).
- **Found at the first question**: `main._platform_as_tool` makes the vectors of all operations at start; before, what an update brought was not found by `/mcp` and the platform tool the first time. In the typed chat "set up a meeting" had become a reminder; the tool descriptions now tell the two apart.
- Tested live with a fake microphone and typed sentences, not with the owner's own voice.

### 17.4 Every use case tried through the pages, and what that found (2027-01-02, 04:10)

Calendar, meetings, talking, ball, Profile, chat and all 22 pages with their tabs were tried in a real browser, with computer voices in the place of the microphone. Found and put right:

- **Hearing**: a sentence said the moment the microphone opens, or close on another one, lost its first word, the name, and with it the whole sentence. `Ear._step` always puts 0.45 s of quiet before it. The switch "Only listen after its name" shows at once (`Service.message`, `settings`).
- **Silence and wrong beginnings** (`conversation.turn`): it never goes to work without a word; what it asks the person about is not begun as a job meanwhile; words that claim a deed are compared with what was carried out (`claimed`, `at_once.by_hand`).
- **Meeting** (`meeting.TURN`): first `meant` (misheard names put right), then `ends` ("nothing", "an answer", "the meeting": "stop, that is enough" had ended the whole meeting); work only from `new_words`, so a question about a job begins no second one; the minutes keep what stays open out of what was agreed; `meet.js` looks at one answer at a time (one was thrown out right after Join).
- **Who was removed**: `core.agents.since_then` says beside an older result that an agent it names is gone; used by the meeting and by `aware.going_on`.
- **Agents by name**: `meeting._numbers(db, ...)` takes numbers or names for meetings and the calendar; an unknown one is refused with the names there are. Before, a name was passed over in silence and "a meeting with Sofia" was one with everybody.
- **Calendar**: changing a whole row keeps its cancelled and moved days and the days before; a repeating one begins at its first real time. Times said and shown are the person's own (`whereabouts.here`).
- **Pages**: `#/integrations` leads to Plugins & tools and loads it (`showRoute` refreshes that page); a tab pressed before all is there waits; nothing sticks out on a phone or on Capabilities. Read aloud: `excel_news_writer` as three words, 3.15.3 as a version.
- A test script that starts Chrome must not be wrapped in `timeout`: the browser is ended first and it looks as if the page had crashed.
- Not tried: the owner's own voice, a real room with noise.

### 17.5 Indian English, other languages, a quicker answer, speech models one can choose, and speaking up by itself (2027-01-02, 10:45)

- **Hearing**: Whisper large v3 turbo (int8, 814 MB, `voice-models/whisper-turbo`) reads whole sentences on the graphics card (`hearing.Models._chosen`; CUDA comes from the folder of llama.cpp or Ollama, `_graphics`); without
  room or card base.en on the processor as before. 60 clips of real Indian English lectures (NPTEL, 1187 words, one channel): wrong words 9.9 % before, 5.7 % now, 4.5 % with names as a hint. A sentence takes 0.45 s instead of 0.57. It
  takes 950 MB of the 4 GB card. `hangs`: "explain what an index is" is a whole sentence, "the reason is" is not.
- **Language** (`voice/languages.py`, switch `language`, chosen in Profile, "Language we talk in"): English of India, the US and the UK, Hindi, Hindi and English mixed; Kannada, Tamil, Telugu and Malayalam are understood less well, answered in
  English, and not measured. It goes into every prompt that speaks (talk, told, meeting, leaders, unasked). Hindi is spoken by Kokoro: `voice/indic.py` turns the scripts of India into its signs, and a Hindi voice is mixed in for
  such a sentence (`speaking._at_home`); read back by Whisper 2 % of the letters were wrong.
- **Voice**: "Jarvis-like" (bm_daniel .5, bm_george .3, bm_lewis .2) is kept in the registry and is the Overseer's; "Jarvis-like, deeper" lies beside it. They imitate nobody: they are mixtures of Kokoro's British men.
- **Quicker**: in a moment of silence the sentence is read and `/talk/ahead` begins to think (`conversation.Thought`, does and keeps nothing until the same sentence comes, dropped when the person goes on); `/talk` with `flow` gives the answer in
  lines while it is written, and what can be heard is said at once (`begun`; `claimed` stands before `say`, so a deed is never said before it is done); the first breath is short; what stays the same stands first in the prompt.
  Is the model silent for 1.8 s, the same model is asked once more and the first answer that can be heard counts.
- **NVIDIA refuses in waves** (HTTP 429, `nvcf-error-source: upstream_status`): then it takes one or two calls of ten, small or large, and the pace of asking does not matter (1 s: in after 28 and 4 s; 8 s: after 26 and 18 s). Thirteen background
  questions that each asked again had used up all 44 tries of a minute. Now (`registry._try_take`, `turned_away`) only one of all programs tries while it refuses, after pauses that grow to 30 s (5 s for somebody who waits), all stand aside for 8 s
  after the question of somebody who talks, and a refused call is no used one. Who talks is asked for every second; after the third refusal it says so (`languages.WAIT`, line `busy`).
- **Speech models on the Models page** ("Hearing and speaking", `voice/store.py` in the desktop helper, `static/speech-models.js`, `GET/POST /api/v1/voice/models`): the five models with job, size, licence, source; choose the one that reads, download,
  stop, delete (never one that is needed or in use), search Hugging Face for other Whisper models in the form of CTranslate2, test. Fixed version, every large file checked against its SHA-256, goes on where it broke off, needs 1 GB spare.
- **It speaks up by itself** (`overseer/unasked.py`): reminders, approvals and finished jobs were spoken, but the briefing, a full drive that paused all jobs and news of connected apps were only shown. Now the Overseer weighs each (`weigh`), knowing the
  person and what goes on, and says in its own words what matters now, or keeps silent; what happened while nobody listened for 20 minutes is weighed as one. What it decided and why stands in the event `voice.unasked`, so "tell me more about that" works.
  Switch: "Tell me important news aloud"; silent while it was told to be quiet.
- **Paused**: whoever lost the microphone to another window listens again by itself when that one lets go; only the ball did. A question to the speech service that was just begun anew is asked again (`voice.js asked`).
- Measured from the end of the person's sentence to the first spoken word, through the page: before 6.5 to 7.5 s, now about 5 s (4.4 to 6.2), of which 0.9 s is being sure that they have finished, 0.6 s the voice, and the rest the hosted model. In a wave of
  refusals it is as long as the wave. The other real way to be quicker is the same model at another, paid host.

### 17.6 Departments, levels and positions; agents call meetings and invite the person (2027-01-02)

Asked for in `docs/ORGANIZATION_REQUIREMENTS.md` (written down by a session beside this one, in the owner's words). Without a department everything works as before; no page and no agent says "company" or "organization".

- **Structure** (`core/structure.py`, tables `departments` and `agent_places`, `api/routes/structure.py`, card "Structure" on the Agents page, `static/structure.js`): departments with teams in them, level, position, duties and who reports to whom.
  All words are the person's own, nothing in the code knows a name or a level. "Reports to" is apart from `parent_agent_id`, because rights follow that one. Circles and two bosses are refused, everything is checked before anything is written, a
  removed department leaves its agents. Made by chat and voice (tool `agents`: arrange, remove_department; by voice `at_once`, with new agents as a job), or on the page.
- **Work in it**: who has people under it leads them inside a job whoever called it (`structure.leads`; the depth follows the structure), nobody hands work back up to who waits for it (`Loop.above`). Small work skips the levels: the Overseer judges.
  Each agent reads its place, its people and the other departments in its own words (`own_place`). The lineage shows who gave the work, where one stands, and who checked it.
- **Shared knowledge**: each department has a document `departments/<name>.md` in the encrypted memory, read and written by its people, those above and the teams in it, and the Overseer; others are refused (`core/memory.py`, `_mine`).
  Private memories stay private. It stands with the other documents on the memory pages, where it can be read and deleted.
- **Proposals** (`cognition/teams.py`): once a day the main model looks at what was asked in 30 days, who did it how well, and may propose one agent or department for work that comes again and again. Made only after a yes.
- **Meetings**: "standup with HR", "all managers", mixed (`structure.who`). Agents meet among themselves with `POST /api/v1/meetings/among-agents` (`meeting.among`): one call of the model writes the whole talk, because NVIDIA refuses too often
  for one call for each word; it is kept with its minutes, and the person is told only what matters or what is theirs to decide.
- **Invitations to the person** (`overseer/invitations.py`, `planned_meetings.asked` and `.answer`): who calls, why, what to decide. Never two things at one time (own meetings, connected calendars, told to be quiet): then it is the next free time within
  three hours of the hour that was wanted. The same matter joins the meeting that is there. On the linked Telegram with the buttons I come, Another time, No; also on the calendar page, in the chat and by voice. Did it not get out, it is tried again every 4 s and
  the page says so after 20 s; nobody says "sent" before it was. Moved by an agent, the person is asked anew; moved by the person, it is their answer.
- **Words and deeds** (`at_once`, `conversation.turn`): "Creating the HR department now" was said and nobody did. The list of departments was not demanded by the schema, so it came empty; then the work was given away as a job, and a line meant for
  "which one do you mean?" dropped it. Now only a deed that waits for an answer (`ask`) holds back the job, and then the words are found anew.
- **Names** (`identity.name_them`, run by `leaders.forever` every 20 s): everybody in the structure is called like a person, chosen once by the model; `named_by` in the agent's metadata says person, platform or itself. `agents.find` and `identity.find` take a
  name or a position; have several that position, `agents.nobody` says so and it is asked. An invitation keeps its caller by number (`by_id`), so another name loses nothing.
- **One small profile** (`static/profile.js`): any element with `data-who` (number or name) opens it: chart, meeting, calendar, chat, lineage. Data from `GET /api/v1/structure/people/{who}`.
- **Leaders and managers**: `leaders.appoint` offers the managers first, also several jobs at a time; work on the platform itself has no leader (`nobody_leads`). Before that a second "Finance Manager" was made for a job of Finance.
  `structure.past_the_manager`: parts for several people of one manager are sent back once with the word that the whole goes to the manager; asked for again it is done as it is.
- **Results of earlier work**: in the way of an earlier job (`evomind/ways.py`) the grade names what came out then, and it was handed in as the result of today. It is now said there, and over the memories, that it belongs to that time.
  The agents' own meeting first writes `known` (what each record really says); before, it made up the names of firms.
- **Answered invitations are no news** (`invitations.settled`): one that was declined was read out 20 minutes later.
- **The ball** (`voice/host.py`): its browser starts hidden and is taken out of the task bar before it is shown; one lock for opening; a round whose page is gone is ended (`_no_ball`), otherwise it stood there for a minute beside the next one.
  Try it through the product (POST /api/v1/voice/widget); the system's Python lacks what the page needs and the ball loses its page after ten seconds.
- **Tried live (2027-01-02)**: IT by chat, HR by voice, Finance on the page; they stay. A film crew by chat, a circle refused, removed. A Finance job through its manager with the right sum; standup with HR by voice; agents' meeting; invitations to one hour
  (the second moved by half an hour), Telegram, declined on the page, both answered by chat. All 1,661 tests pass. Small questions took 20 to 100 s while NVIDIA refused; one call each, nothing of ours in it.
- **Rooms**: built the same day, 17.7.

### 17.7 Rooms, real discussions, the ring and the wave, faces (2027-01-02)
What the owner asked for stands in `docs/ORGANIZATION_REQUIREMENTS.md`; what was built:
- **Names** (`voice/identity.py`, `core/agents.py`, `jobs/team.py`): every agent gets the name of a person, whoever makes it. Renaming changes no memory, job or right.
- **Rooms** (`overseer/rooms.py`, `api/routes/rooms.py`, `static/rooms.js`, `rooms.css`; sidebar: under Chat): `#all`, `#leaders`, one per department, rooms for a matter, a room of the agents of one's own. `forever()` in the Overseer looks after them: the person's words first, what agents
  write to each other one room after the other and only while nobody waits for the model (`nobody_waits`). One call (`ROUND`) writes the talk of a room as far as it gets. Threads, tags, search, decisions with yes/no, passing on. Whoever is named with @ and is not in the room gets it in the room of their
  department (`_elsewhere`). The memory search of every agent also finds the words of its rooms (`recalled`, "said_in_rooms").
- **Who ordered it** (the serious fault of that day): agents turned "what do we do about the full disk" into the job "delete 300 GB of backups", marked as the owner's order, and the guard read the agents' wording as the owner's wish. Nothing was deleted, the question for approval held. Now: each piece of `work`
  names the word of the person that orders it (`ordered_in`), and the code checks that it is one. Only then `by: user`, with `owner_said`. `talk.order` and `taint._owners_words` give the guard the owner's own words and never an agent's wording (meetings too). What agents think up themselves runs with
  `gate.acting("asks")`: looking and reading is free, whatever changes something asks.
- **Nothing invented** (`at_once.CHECK`, `checked`, `only_what_is_known`, `without`): a second call sorts every sentence of a room's talk into there / trade / view / their_own / as_done / promised. The last three are invented: written anew once, then only these sentences are taken out, and nothing is decided or begun on them.
  The writer's own list of what it made up missed nearly all of it, and asking the checker for "what is invented" missed 3 of 3; giving every sentence a kind finds them. The code cuts the talk into numbered sentences (`sentences`): asked to copy them itself, the checker went through old words
  and results of finished jobs too and kept Tomas from passing a real list of prices on. 30 of 30 in three runs of ten talks (five honest, five with inventions). It costs one more call, 2 to 5 s when NVIDIA answers normally.
- **Advice** has its own field (`advised`): agreed advice about something that is the person's to decide becomes a decision with the two buttons. As one sentence inside the rules for decisions it was mostly only told.
- **Meetings** (`overseer/meeting.py`): who has something of their own comes in by themselves, disagrees with reasons, the chair closes; the minutes hold what is seen differently. An agent is told that it is a program with a record and no life story (`identity.WHAT_THEY_ARE`): one had "spent 18 hours on repairs".
- **The ball** (`voice/orb.py`): its options are a ring of four parts around it (`ring()`, near an edge it moves inwards while open), and in it is the wave of the owner's picture, pink to blue, with a glowing rim (`picture()`).
- **Faces** (owner's yes 2027-01-02, live): everybody has one, the Overseer too. What is kept is the choice of parts (`identity.face`, `voice/faces.py`), chosen by the main model together with the name, or for whoever has none (`identity.name_them`); `faces.unlike` changes clothes, hair and ground until nobody there looks like it. With it a `sign`, one emoji for the position, asked for again when the position changes (`signed_as`).
  - The picture: `static/faces.js` draws it out of the parts with Three.js 0.188.0 (MIT, `static/three/`, without internet), once, in whichever open window sees first that there is none; kept in `agent_faces` under a number made from the parts, served at `/api/v1/faces/{number}.webp`, so another face is another address. `live.tell({"k": "faces"})` makes all open pages look again.
  - `static/face.js` is the one face for all pages: `AgentoodleFace.html({key, name, hue}, size)`; the first letter stands there until there is a picture and when it does not load. In use on Agents, Meeting, Rooms, Chat, job cards, Calendar, invitations, Lineage, Observability, Memory, Profile, the small profile. Agents of finished jobs that never had one keep the letter.
  - Another face: small profile, or the Overseer's settings in Profile (six others, or single things), or in words by chat and voice (`PUT /api/v1/voice/people/{who}` with `face`).
  - Meeting cards as in `docs/agent-avatars.png`: At work = has a job now, Available = has worked already, Idle = nothing done yet.
  - Found with it: the live line (`live.py`, `chat.js`) took every notice it did not know for a piece of a job and stopped for two seconds; Rooms notices were lost that way. Now only the kinds of a job's work are collected, all others pass.
- **Tried live**: 10 of 10 checks through the page (a decision and its yes, a room for a matter, passing on, search, @, phone size, asking the chat what was decided, writing into a room by chat). A job from a room brought four laptops with prices, the finance manager passed them on by themself and finance answered.
  Never say yes to a purchase in a test: the yes rightly begins a job "order it".
- **The image** (`Dockerfile.code-update`): every update lay on the one before, 651 layers and 15 GB, until Docker refused to build. It now builds on `agentoodle-base:latest`, which stays; 5.5 GB. After a full `docker compose build`: `docker tag agentoodle-app:latest agentoodle-base:latest`.
