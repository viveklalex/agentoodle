# Update From Antigravity (`update_from_antigravity.md`)

> **Living Engineering Log for `agentoodle-mvp`.**
> Every implementation, migration, bugfix, parity update, and verification run performed by Antigravity **must** be appended to this file immediately after completion.
> **Security Rule:** Never record raw API keys, tokens, passwords, or private user content in this file.

---

## Core Design Invariants
1. **Cross-OS Parity Always:** Every desktop/automation change must stay synced across **Windows** (`WindowsDriver`), **macOS** (`MacDriver`), and **Linux/Ubuntu** (`LinuxDriver`, X11 + Wayland).
2. **No Automatic LLM Fallback Router:** Strictly honor the model selected by the user (automatic fallback router was explicitly removed from `llm/registry.py` and `llm/ollama.py`).
3. **Zero App-Specific Hardcoding:** All desktop automation, coordinates, UI trees, and procedural recipes are generic across apps and OSes.
4. **Legacy CUA Kept Intact:** `cua_setup.py` and the legacy `cua-driver` binary remain untouched on disk; the internal `mcp__cua__*` tool namespace is routed to `omni_desktop` (`backend: "omni"`, `32` tools).
5. **Docker Host-OS Awareness:** Even when `agentoodle-api` runs inside a Linux container, `Loop._detect_target_os()` detects the connected user's real OS via `desktop_host` (`windows` / `macos` / `linux`).

---

## Complete File Inventory (Verified via `git status -s`)

### New Modules Added
| File | Purpose |
| :--- | :--- |
| `src/agentoodle/mcp_servers/omni_desktop.py` | MCP server exposing `32` cross-OS desktop tools (`backend: "omni"`), coordinate ruler integration, and opt-in `execute_batch(..., include_delta=True, target_window_id=..., return_crop=True)`. |
| `src/agentoodle/omni_desktop/__init__.py` | Driver auto-selection package entry point. |
| `src/agentoodle/omni_desktop/base.py` | Abstract `DesktopDriver`, `WindowInfo`, `UIElement`, `CaptureResult`, `SnapshotStore`, shared `drag()`/`drag_path()`, `get_focused_element()` hook, and `format_tree_markdown(..., include_coords=True)` (`@cx,cy` and `rect=(x,y,wxh)`). |
| `src/agentoodle/omni_desktop/windows.py` | `WindowsDriver` with persistent PowerShell UIA worker (including `op=focused`), Win32 `SendInput`, modal/hung-window hardening (`SMTO_ABORTIFHUNG`, `GetLastActivePopup`), ghost-window filtering, `10s` UIA timeout cap, and skipping `Alt`-tap when already foreground. |
| `src/agentoodle/omni_desktop/macos.py` | `MacDriver` using Quartz `CGEvent`, `ApplicationServices` AXUIElement (`_ax_bounds()` returning real `(x, y, width, height)` for `get_ui_tree()` and `get_focused_element()`), `timeout_ms` deadline, ghost-window & `kCGWindowLayer == 0` filtering, `minimize`/`restore`, and skipping `osascript` when already frontmost. |
| `src/agentoodle/omni_desktop/linux.py` | `LinuxDriver` supporting X11 (`Xlib XTest`/`xdotool`/`wmctrl`/`xclip`) & Wayland (`evdev`/`ydotool`/`wtype`/`grim`/`wl-clipboard`), `_active_window_id()`, ghost-window filter, `xdotool getwindowgeometry --shell` bounds fallback, `minimize`/`restore` without `wmctrl`, `AT-SPI2` bounds + `timeout_ms` deadline, `get_focused_element()`, and vertical+horizontal XTest/`xdotool` scrolling. |
| `src/agentoodle/omni_desktop/apps.py` | Cross-OS application name resolver (`resolve_app`). |
| `src/agentoodle/omni_desktop/keys.py` | Unified key normalization (`command`→`cmd`, `control`→`ctrl`, `escape`→`esc`) and Windows VK / macOS Quartz / X11 keysym / evdev tables. |
| `src/agentoodle/omni_desktop/annotate.py` | Non-destructive cross-OS coordinate ruler overlay + large work-area detector. |
| `src/agentoodle/omni_desktop/schema.py` | Canonical pre-flight batch validator (`normalize_op()`, `validate_batch()`) normalizing hotkey, sleep, click/move, and drag variants atomically before step 1. |
| `src/agentoodle/omni_desktop/delta.py` | Pure-Pillow closed-loop `before/after` perceptual visual diff (`compute_visual_delta()`), cropped changed-region PNG, and window/modal/focus diff (`compute_window_delta()`). |
| `src/agentoodle/omni_desktop/recorder.py` | Cross-OS **Show Me Once** semantic workflow recorder (NO audio, NO heavy video, NO raw passwords): captures active window/URL switches, focused accessibility controls (Windows UIA, macOS AX, Linux AT-SPI2), pointer clicks (Win32 / optional `pynput`), and lightweight visual-delta postconditions; masks secrets and ignores Agentoodle's own window. |
| `src/agentoodle/core/macro_compiler.py` | Trace → resilient semantic recipe compiler: auto-upgrades spreadsheet/data files to `code_read_table` (fast Python), browser/LinkedIn flows to `browser_semantic` (direct URL/filter extraction, deduplication, login/2FA/CAPTCHA pause), desktop apps to `semantic_element`; locks irreversible actions (`Send`/`Submit`/`Apply`/`Delete`/`Pay`) via `recovery.is_irreversible()`; persists to `procedural.py` and schedules via `jobs.service.define()`. |
| `src/agentoodle/files/preview.py` | Universal cross-OS readable file preview helper (zero extra dependencies): multi-sheet `.xlsx`/`.xlsm` via `openpyxl` (`read_spreadsheet`, `format_spreadsheet_markdown`), stdlib ZIP/XML `.docx` (`read_docx_markdown` preserving tables) & `.pptx` (`read_pptx_markdown`), and comprehensive `TEXT_KIND_MAP`. |
| `src/agentoodle/evomind/` | Complete **EvoMind Unified Cognitive & Memory Architecture** (`contracts.py`, `storage.py`, `wem.py`, `cdm.py`, `ple.py`, `capabilities.py`, `context.py`, `consolidate.py`): bi-temporal append-only WEM assertion ledger, conditional CDM `DecisionPatch` registry with `procedural.py` migration bridge, anti-autophagy PLE eval gate + auto-rollback, HMAC-chained attenuated capability tokens, unified `ContextAssemblyEngine` (reusing `llm/embeddings.py`), PostgreSQL + optional `pgvector` + local/MinIO cold store, transactional idempotent outbox, and VoI consolidation engine. |
| `src/agentoodle/api/routes/evomind.py` | FastAPI endpoints under `/api/v1/evomind/{status,migrate,assertions,patches,context,consolidate}`. |
| `src/agentoodle/core/procedural.py` | Outcome-verified procedural memory: OS/scope normalization, secret scrubber, coordinate-free `compile_semantic_recipe()`, Bayesian Laplace reliability + recency decay, hybrid scoring (+ optional embedding rerank), and atomic JSON persistence (`data/memory/procedures/ledger.json`). |
| `src/agentoodle/core/recovery.py` | Transactional recovery state machine: 10-class `classify_failure()`, separator-normalized `is_irreversible()` gate, 5-stage modality escalation ladder, cross-OS `CheckpointManager` (`cmd+z` macOS / `ctrl+z` Windows & Linux), and secret-scrubbed `build_research_query()`. |

### New Test Suites Added
| File | Coverage |
| :--- | :--- |
| `tests/test_gemini_thought_signature.py` | Gemini 3 `thought_signature` (`extra_content`) preservation and fallback on Google host only. |
| `tests/test_universal_desktop_pipeline.py` | Universal desktop tool routing, `screen_act`, coordinate ruler, and cross-OS pipeline contracts. |
| `tests/test_antigravity_pillars.py` | `code → actions_file → batch` bridge, inline `@cx,cy` coords, window caching, and visual completion check. |
| `tests/test_production_contracts.py` | Schema validator, hotkey normalization, duplicate-request guard, and model-selection contracts. |
| `tests/test_state_delta.py` | Visual diff, resize diff, modal popup detection, `execute_batch(include_delta=True)`, `_unwrap_batch_delta()`, Windows safety, cross-OS parity (`WindowsDriver`/`MacDriver`/`LinuxDriver`), Linux `minimize`/`restore` without `wmctrl`, and Linux XTest/horizontal scroll. |
| `tests/test_procedural_and_recovery.py` | Secret scrubbing, scope/OS normalization, coordinate-free recipe compilation, Bayesian demotion, failure taxonomy, separator-normalized irreversibility gate (`email__send_message`, `omni__kill_app`, etc.), cross-OS undo hotkeys & checkpoints, escalation ladder, one-shot research trigger, and `Loop` integration. |
| `tests/test_living_table.py` | Real Node.js VM execution of production `chat.js` testing GFM tables, outer-pipe-optional tables, automatic rescue of numbered Excel pipe lists (`Auto-structured` + filter pills), XSS escaping, CSV formula-injection neutralization, `node --check`, `HOW` prompt contract, and `?v=130` cache-busting. |
| `tests/test_teach_workflow.py` | Tests for `WorkflowRecorder` (secret/password masking, Agentoodle window ignore, delta postconditions), `compile_trace()` (Excel → Python fast-path + Send lock, LinkedIn URL/filter extraction + dedupe + CAPTCHA pause), `procedural.py` persistence, UI/API route wiring, and `node --check`. |
| `tests/test_lineage_helpers.py` | Regression tests confirming `lineage.plan_of()` keeps multiple loop helpers distinct (both legacy events where `by` held the parent name and new events with `helper_name` + `helper_agent_id`). |
| `tests/test_file_preview.py` | Tests for multi-sheet `.xlsx` parsing + embedded pipe escaping, `local_files.read_text()` spreadsheet mode, stdlib `.docx` (headings/paragraphs/tables) & `.pptx` slide extraction, `TEXT_KIND_MAP` coverage, and `node --check`. |
| `tests/test_evomind.py` | Tests for WEM bi-temporal supersession & time-travel, CDM preconditions/exclusions/conflicts & idempotent procedural migration, PLE anti-autophagy (LLM self-report ignored, external taint blocked, eval gate, auto-rollback), HMAC attenuated capability tokens, unified Context Assembly, consolidation & cold-tier archival, and outbox idempotency. |

### Existing Files Modified
| File | Summary of Changes |
| :--- | :--- |
| `src/agentoodle/core/loop.py` | Wired `screen_act`, `code → actions_file → batch`, `screen_win_cache`, `_verify_screen_result()`, `_unwrap_batch_delta()`, `_detect_target_os()`, `_research_on_stuck()`, `procedural` recall/recording, `recovery` state machine & desktop checkpoints, crisp planning prompt (`HOW`), and added `import os`. |
| `src/agentoodle/core/tools.py` | Exposed unified `screen_act` tool with cross-OS action & batch support. |
| `src/agentoodle/orchestration/desktop_loop.py` | Added explicit `plan_schema()` properties for `batch`, forced `self.show = True` in `judge()`, required `"visible"` before `"done"` in `READER_SCHEMA`, and avoided duplicate `@cx,cy` coordinates in `attach_coords()`. |
| `src/agentoodle/llm/llamacpp.py` | Preserved Gemini 3 `thought_signature` (`extra_content`) across `_tool_calls()`, `_streamed()`, and `to_openai()`. |
| `src/agentoodle/llm/ollama.py` | Removed automatic fallback router; raised `FIRST` hedging timeout from `2.0s` (`FIRST / 2`) to `20.0s` to stop duplicate hosted API storms; tightened `_CONSIDER` thinking prompt. |
| `src/agentoodle/llm/registry.py` | Removed automatic LLM fallback router and registered configured providers (including Mistral & Gemini models without printing secrets). |
| `src/agentoodle/llm/window.py` | Context/window handling updates aligned with unified loop. |
| `src/agentoodle/api/routes/desktop.py` | Wired `omni_desktop` backend status & `desktop_host` communication (`backend: "omni"`, `tools: 32`). |
| `src/agentoodle/desktop_host.py` | Host-side execution helper running `omni_desktop` on `127.0.0.1:8765` with auto-reload. |
| `src/agentoodle/integrations/mcp_bridge.py` | Routed `mcp__cua__*` namespace to `omni_desktop` while preserving legacy compatibility. |
| `src/agentoodle/mcp_servers/apps.py` | Changed `open_app` default to `in_front: bool = True` so newly launched apps open in front. |
| `src/agentoodle/mcp_servers/local_files.py` | Changed launch default to `in_background: bool = False`. |
| `src/agentoodle/tools/ten.py` | Aligned app-opening tool wrapper with front-opening defaults. |
| `src/agentoodle/config.py` / `.env.example` | Desktop host & provider configuration options (no secrets committed). |
| `src/agentoodle/hitl/controller.py` | HITL integration alignment with the updated loop. |
| `src/agentoodle/static/chat.js` | Upgraded `markdownCore()` with outer-pipe-optional GFM table parsing, automatic rescue of numbered pipe lists (`List (A \| B \| C):` + `1. a \| b \| c`), and full **Living Interactive Table Mini-App** (live search, click-to-sort numeric-aware headers, auto-detected categorical filter pills, status chips, row checkboxes + `Ask about N` composer handoff, `Copy TSV`, Excel-compatible UTF-8 BOM `Export CSV` with formula-injection neutralization, sticky headers, `✓ Verified Table` strip, and delegated event handling). |
| `src/agentoodle/static/style.css` | Theme-aware CSS for `.lt-card`, sticky headers, search bar, filter pills, action buttons, status chips, and tabular numerals across light/dark modes. |
| `src/agentoodle/static/index.html` | Bumped `style.css` and `chat.js` cache-busters from `?v=128` to `?v=129`. |
| `src/agentoodle/static/plugins.js` | Plugin UI status alignment for `omni_desktop`. |
| `tests/test_terminal_and_desktop.py` | Updated expectations for the `omni_desktop` backend. |

---

## Latest Verification Snapshot (`2026-12-28`)
- **Automated Tests:** **`39/39 passed`** across all 6 test suites:
  - `test_gemini_thought_signature.py`
  - `test_universal_desktop_pipeline.py`
  - `test_antigravity_pillars.py`
  - `test_production_contracts.py`
  - `test_state_delta.py`
  - `test_procedural_and_recovery.py`
- **Live Docker Stack (`agentoodle-app:latest`):**
  - `agentoodle-api`: **healthy** (`127.0.0.1:8001->8000/tcp`)
  - `agentoodle-worker`: **running**
  - `/health`: `{"status":"ok","service":"Agentoodle"}`
  - `/api/v1/desktop/status`: `backend=omni`, `tools=32`, `running=True`, `mode=desktop_host`
  - In-container check: `ALL_LIVE_CHECKS_OK target_os= windows`, `KILL_APP_GATE=True`, `SEND_GATE=True`, `CLICK_GATE=False`, OS undo chords verified for `windows` (`ctrl+z`), `macos` (`cmd+z`), and `linux` (`ctrl+z`).

---

## Chronological Change Log

### `2026-12-30` — Fix False `"<App> is not connected"` Banner & Batch App-Tool Discovery (`60 → 4` Calls)
- **Root cause (`clickup_001`):** `integrations/platform/apps.py:_judged()` fired up to `60` separate `judge.ask()` calls (`Semaphore(4)`) per sync, slamming NVIDIA's `44 RPM` limit and raising `"no model could be asked how this app is read"`; `integrations/drops.py:away()` then showed a misleading `"ClickUp is not connected"` banner for that internal LLM timeout.
- **Modified:**
  - `src/agentoodle/integrations/drops.py` — ignores internal LLM discovery errors (`"no model could be asked..."`) when reporting disconnected apps (real auth/reachability failures still alert immediately).
  - `src/agentoodle/integrations/platform/apps.py` — batches `_judged()` entry classification in chunks of `15` tools (`Semaphore(2)`, `60` tools → `4` calls, with per-tool fallback if a chunk omits a key).
- **Added:** `tests/test_drops_and_apps_batch.py` (`2` regression tests).

### `2026-12-30` — Privacy-Safe Habit-to-Workflow Detector & Daily Screen-Time Nudges
- **Added:** `src/agentoodle/evomind/habits.py` — detects recurring routines from two strictly privacy-safe sources:
  1. Repeated finished non-quiet user `Task` prompts across `>= min_days` (default `3`) distinct local days → computes dominant hour, cron (`0 H * * *`), and 1-click daily briefing proposal.
  2. Opt-in `ActivityWatch` (`OverseerEvent` `source="activitywatch", kind="activity.summary"`): mines recurring browser/app routines **only** when `allow_titles` provides `data.titles` (never reverses masked `title_hashes`), skips social scrolling apps from automation proposals, and emits daily **screen-time nudges** when social/entertainment apps exceed `daily_nudge_minutes` (default `60 min/day`; non-social apps use `2×` threshold so coding tools don't spam).
  - Persists dismissed/automated fingerprints & thresholds in `platform_settings` (`key="evomind_habits_state"`).
  - `automate_habit()` creates a real scheduled briefing job via `jobs.service.define()` and emits `habit.automated`.
- **Modified:**
  - `src/agentoodle/evomind/__init__.py` — exported `habits`.
  - `src/agentoodle/api/routes/evomind.py` — added `GET /api/v1/evomind/habits`, `POST /api/v1/evomind/habits/automate`, `POST /api/v1/evomind/habits/dismiss`, and `PUT /api/v1/evomind/habits/settings`.
  - `src/agentoodle/static/memory.js` & `src/agentoodle/static/index.html` (`memory.js?v=135`) — added the **Habits & Screen-Time Nudges** panel inside `#memAssurance` (`Scan habits`, 1-click `Automate daily` using custom `AgentoodleUI.confirm`/`toast`, `Dismiss`, automated routine list, privacy-mode indicator).
- **Added:** `tests/evomind_validation/test_habits.py` (`2` tests covering repeated tasks → real `AgentSchedule`, ActivityWatch privacy masking, Hacker News opt-in routine detection, Instagram overuse nudge vs VSCode non-spam, and persistent dismissal).
- **Verified:** **`42/42` pytest passed** (`6.35s`) across `tests/evomind_validation/`, `tests/test_evomind.py`, and `tests/test_desktop_speed_and_accuracy.py`; `node --check memory.js` clean.

### `2026-12-30` — Cross-OS Exact `read_text` & `clipboard_read` on `screen_act` (No More OCR Order Errors)
- **Root cause found in Blinkit task `7b1c6f32` (`"Open blinkit in edge browser and got my orders from account section"`, `14 steps`, `4 min`):** `screen_act` had no `read_text` or `clipboard_read` action, so agents relied on noisy screenshot OCR (`₹482` → `"4B (error)"`, `"2:06/2:08 PM"`).
- **Modified:**
  - `src/agentoodle/core/tools.py` — exposed `"clipboard_read"` and `"read_text"` inside `SCREEN_ACT` with explicit guidance to prefer `read_text` over OCR for exact prices, currencies, order IDs, tables, emails, and dates.
  - `src/agentoodle/core/loop.py` — implemented cross-OS `act == "clipboard_read"` and `act == "read_text"` (`windows`/`macos`/`linux`, uses `cmd` on macOS / `ctrl` on Win+Linux, saves & restores user clipboard, detects bare-URL address-bar focus) and added `HOW` Rule #7 forbidding screenshot OCR for exact numeric/account/order data when text extraction works.
  - `tests/test_desktop_speed_and_accuracy.py` — added `test_screen_act_exposes_exact_read_text_and_ocr_rule`.

### `2026-12-30` — Custom In-App Modals & Toast Notifications (Zero Native Browser Popups)
- **Replaced all native browser popups** (`confirm()`, `prompt()`, `alert()`) across the entire web UI with a sleek, theme-aware, keyboard-accessible in-app modal dialog & toast system matching light/dark modes (`Esc` cancels, `Enter` confirms, red danger styling for Stop/Delete/Revoke/Disconnect/Uninstall/Kill, non-blocking bottom-right toasts for fire-and-forget `alert()` notices).
- **Added:** `src/agentoodle/static/ui-dialog.js` (`window.AgentoodleUI.{confirm, prompt, alert, toast}` + `window.alert` toast upgrade).
- **Modified:** `src/agentoodle/static/style.css` (`.ag-modal-*` and `.ag-toast-*` rules), `src/agentoodle/static/index.html` (`ui-dialog.js?v=1`, `style.css?v=140`, cache-busted all modified JS tags), and migrated all `47` `confirm()`/`prompt()` call sites across `18` JS files (`access.js`, `activity.js`, `app.js`, `approvals.js`, `capabilities.js`, `chat.js`, `dashboard.js`, `executions.js`, `integrations.js`, `knowledge.js`, `lineage.js`, `memory.js`, `models.js`, `overseer.js`, `plugins.js`, `receipt.js`, `versions.js`, `workflows.js`).
- **Verified:** `0` native `confirm()`/`prompt()` calls left across `src/agentoodle/static/*.js`; `19/19` JS files passed `node --check`.

### `2026-12-29` — Removed Split-Brain `core/reflex.py` Fast-Lane (Single Brain Architecture)
- **Root cause found via live UI verification (task `218c2446`, `"what tool did you use to create this?"`):** Even after `talk.said()` passed `[Record from this turn — tools used: web, show; interactive visuals shown: Nagpur 10-Day High Temperature Forecast (°C) (line)]`, `reflex.step()` + `reflex.done()` hijacked the turn into a pointless `web` search for Nagpur weather instead of letting the main loop answer from turn history. (Turn 1 `9d9cda33` passed cleanly in UI, rendering the interactive SVG line chart directly via `web` + `show`.)
- **Removed:** `src/agentoodle/core/reflex.py` and `tests/test_reflex.py` (replaced permanently by **EvoMind Fast-Paths** (`5 ms`) → `known.by_heart()` → single `Loop._think()` brain, zero parallel split-brain RPM calls).
- **Modified:** `src/agentoodle/core/loop.py` (removed `reflex` import, `_wants_artifact` workaround, `plain()` in `_begin()`, and `reflex.done()` in `_end()` — keeping `known.meant()` and `show.rescue_xychart()`/`show.rescue_table_chart()` intact), `tests/test_one_loop.py`, `tests/test_desktop_speed_and_accuracy.py`.

### `2026-12-29` — Prevent `reflex.done()` From Hijacking Chart/Artifact Jobs + Table→Chart Auto-Rescue
- **Root cause found in task `97c67e4b` (`"Show me next 10 days of nagpur temperature here in line graph"`):** `core/reflex.py` (`reflex.done()`) ran inside `Loop._end()` after the 1st step (`web`), returned a plain Markdown table without tools, cancelled `self._think(shown)`, and prevented the agent from ever calling `show`.
- **Modified:**
  - `src/agentoodle/core/loop.py` — added `_wants_artifact(goal)` guard skipping `reflex.done()` whenever the request asks for a chart, graph, plot, diagram, visual, interactive output, HTML, spreadsheet, PDF, slide, doc, or image; wired `show.rescue_table_chart(job.goal, answer)` fallback in `_execute()` when `not job.shown`.
  - `src/agentoodle/core/show.py` — added `rescue_table_chart()` deterministically converting numeric GFM Markdown tables into real interactive `show` chart cards when the user explicitly requested a chart/graph/plot.
  - `tests/test_desktop_speed_and_accuracy.py` — added `test_reflex_artifact_guard_and_table_to_chart_rescue`.

### `2026-12-29` — Auto-Rescue `xychart-beta` → Real `show` Card, Clean Chart Titles & Follow-Up Tool Memory
- **Root causes found in `2d407ddd` & `2a251f4c`:**
  1. Model emitted a raw Mermaid `xychart-beta` code block instead of calling `show` (rendered as plain grey code).
  2. `talk.said()` dropped `result['shown']` and `outputs[0]['tools_used']`, so follow-up questions (`"what tool you sed to create this?"`) falsely denied creating the chart.
  3. `show.make()` left raw Markdown links (`[Open-Meteo](https://...)`) inside chart titles.
- **Modified:**
  - `src/agentoodle/core/show.py` — added `_clean_title()` (strips raw Markdown link syntax) and `rescue_xychart()` (deterministically converts `xychart-beta` blocks into real interactive `show` chart cards with zero extra LLM calls).
  - `src/agentoodle/core/loop.py` — updated `HOW` to explicitly forbid faking charts as `mermaid`/`xychart-beta`/ASCII blocks, and wired `show.rescue_xychart(answer)` in `_execute()` when `not job.shown`.
  - `src/agentoodle/core/talk.py` — `said()` now appends `[Record from this turn — tools used: ...; interactive visuals shown: ...]` so follow-up questions always know what tools/visuals ran earlier.
  - `tests/test_desktop_speed_and_accuracy.py` — added `test_show_clean_title_and_rescue_xychart` and `test_talk_said_preserves_tools_and_shown_visuals`.

### `2026-12-29` — Interactive Charts Fix (`show`-first + Offline `plotly` in Sandbox)
- **Root cause found in task `2c889e23` (`"I need interactive chart"`):** Agent generated HTML loading `https://cdn.jsdelivr.net/npm/chart.js`, which the Overseer blocked as an unrequested external CDN script; agent then gave up instead of calling native interactive `show` or writing zero-CDN HTML. Only `matplotlib` was installed in `/app/.python-sandbox`.
- **Modified:**
  - `src/agentoodle/core/loop.py` — updated `HOW` final-message rule to explicitly use built-in `show` first for interactive inline charts/diagrams in chat (`bar`, `line`, `pie`, `scatter`, `network`, `diagram`), and offline `plotly` (`fig.write_html(path, include_plotlyjs=True)`) or zero-CDN inline SVG/Canvas + vanilla JS for standalone `.html` charts (never external CDN `<script>` tags).
  - `Dockerfile` & `src/agentoodle/capabilities/registry.py` — added `plotly` to `BASE_PY` (kept strictly in sync across Docker, Windows, macOS, and Linux).
- **Verified:**
  - `test_universal_assistant.py::test_dockerfile_base_python_matches_the_catalog` (`1/1` passed) and `test_desktop_speed_and_accuracy.py` (`6/6` passed).
  - Rebuilt `agentoodle-app:latest`, restarted `api`/`worker`/`scheduler` (`/health: ok`), and synced the persistent `/app/.python-sandbox` Docker volume via `ensure_sandbox()`.
  - Live check: `plotly 7.3.0` generated a standalone `4.72 MB` offline HTML chart (`include_plotlyjs=True`) with **`EXTERNAL_SCRIPT_TAGS: []`**; `HOW_HAS_SHOW_FIRST: True` & `HOW_HAS_PLOTLY: True`.

### `2026-12-29` — 4 Desktop Speed & Accuracy Fixes (Instagram Trace `fde77db6` Post-Mortem)
- **Root causes found in `fde77db6` (`8m 34s`, `34` LLM calls, `1.71M` prompt tokens, `20` Supervisor calls = `54.0s`):**
  1. Blind visual judge mismatch (`supports_vision()` checked `reader_for` while `chat()` checked `target_for`, stripping images and causing fake `"empty desktop / 2025/6/12"` `done: false` verdicts twice → 3 restarts).
  2. `HOW` rule #4 listed `"scroll lists"` before `"use search bars"` → 8 blind scrolls instead of searching `"friend"` in the followers modal (`friend01_` OCR misread).
  3. All `12` old `get_window_state` trees (`max_elements: 2500`) stayed permanently in `self.messages` (`17k → 75.5k` tokens/turn).
  4. `core/gate.py` called the Supervisor LLM (`2.70s` avg) on every benign `scroll`, `move`, and `bring_to_front`.
- **Modified:**
  - `src/agentoodle/llm/ollama.py` — `supports(..., "vision")` now checks `registry.target_for(model)` (matching `chat()`) and honors `_unseen` provider cooldown.
  - `src/agentoodle/core/loop.py` — added `_BLIND_JUDGE_RE` guard in `_verify_screen_result()` rejecting hallucinated `"no open window"` verdicts when `window_title` confirms an open app; upgraded `HOW` rule #4 to **Search before scrolling**; added ephemeral `_prune_stale_snapshots()` keeping only the latest `1` large desktop snapshot and latest `1` screenshot message in outgoing `_think()` calls (never mutates `self.messages`).
  - `src/agentoodle/orchestration/desktop_loop.py` — added matching Search-before-scrolling guidance for lists, modals, inboxes, and tables.
  - `src/agentoodle/core/gate.py` — added strict `is_benign_cua_nav()` allowlist bypassing the Supervisor LLM call ONLY for `bring_to_front`, `scroll`, `move`, and pure `scroll`/`move`/`sleep`/`wait` batches (when untainted); `click`, `type_text`, `set_value`, `hotkey`, `press_key`, `kill_app`, `open_app`, and all destructive actions remain strictly supervised/gated.
- **Added:** `tests/test_desktop_speed_and_accuracy.py` (`6` regression tests).
- **Verified:** **`58/58` pytest passed** (`28.70s`) including `test_desktop_speed_and_accuracy.py`, `test_evomind.py`, `tests/evomind_validation/`, `test_antigravity_pillars.py`, `test_production_contracts.py`, and `test_state_delta.py`.

### `2026-12-29` — EvoMind Zero-LLM Compiled Fast-Path Runner & `list_windows` TTL Cache
- **Added:** `src/agentoodle/evomind/fast_path.py` — compiles verified, safe, deterministic multi-step workflows into parameterized Fast-Paths stored natively in `evomind_decision_patches` (`mechanism="fastpath_v1"`):
  - `register_fast_path()` enforces `recovery.is_irreversible()` and blocks unsafe credential keys (`password`, `token`, `secret`, `api_key`).
  - `match_fast_path()` performs strict OS isolation (`windows` / `macos` / `linux` / `any`), skips `taint="external"`, requires `success_count >= 1` for `shadow` patches, and includes a `_MULTI_CLAUSE_RE` guard so compound requests (e.g., `"open X and find Y"`) are never hijacked by a single-step template.
  - `execute_fast_path()` runs all bound steps locally with zero LLM calls / zero screenshots / zero OCR and sets `fallback_to_llm=True` on any miss or failure.
  - `compile_from_verified_trace()` refuses blind pixel clicks (`click`, `execute_batch`, `get_window_state`) and window-handle/coordinate args (`window_id`, `pid`, `x`, `y`).
- **Modified:**
  - `src/agentoodle/evomind/__init__.py` — exported `fast_path`.
  - `src/agentoodle/api/routes/evomind.py` — added `GET /api/v1/evomind/fastpaths`, `POST /api/v1/evomind/fastpaths`, and `POST /api/v1/evomind/fastpaths/match`.
  - `src/agentoodle/core/loop.py` — wired `match_fast_path()` + `execute_fast_path()` + `ple.record_outcome(verifier="delta")` at the start of `Loop.run()` before `_by_heart()`, and completed the 2.5s `self._win_list_cache` TTL cache in `Loop._small()` (reads on back-to-back `list_windows()`, populates after successful calls, clears immediately on `open_app` or any mutating `mcp__cua__*` action).
- **Added:** `tests/evomind_validation/test_fast_path.py` (`2` tests covering registration, OS isolation, compound-clause guard, `<50 ms` match latency, execution, fallback-to-LLM, irreversibility blocking, and fragile pixel trace rejection).
- **Verified:**
  - **`56/56` pytest passed** (`28.65s`) across `tests/test_evomind.py`, `tests/evomind_validation/`, `tests/test_gemini_thought_signature.py`, `tests/test_antigravity_pillars.py`, `tests/test_production_contracts.py`, and `tests/test_state_delta.py`.
  - Rebuilt & restarted Docker stack (`agentoodle-api` healthy, `agentoodle-worker` & `agentoodle-scheduler` running).
  - Live HTTP smoke test on `agentoodle-api` (`pgvector_enabled: true`): **`5.63 ms`** HTTP round-trip Fast-Path match, `os_isolation_blocked: true`, `compound_guard_blocked: true`, `irreversible_blocked: true`, temporary smoke-test patch cleaned up.

### `2026-12-29` — Prevent Guessed Profile URLs From OCR (Generic Desktop & Main Loop Fix)
- **Root cause found in task `b0c499b7`:** Agent read `"anna_example"` via OCR on Instagram's logged-in page, dropped the dot/guessed `https://www.instagram.com/anna_example/`, and typed it into Edge's address bar via `mcp__cua__set_value` after Overseer blocked its direct click — navigating to a stranger's profile without checking ownership.
- **Modified:** `src/agentoodle/core/loop.py` (added desktop rule #6) and `src/agentoodle/orchestration/desktop_loop.py` (generic rule: never guess/OCR-reconstruct profile/account URLs into an address bar; click the logged-in Profile/Account control and verify the loaded page belongs to the signed-in user before reading personal lists).

### `2026-12-29` — Deterministic Live Situation Frame (`PAST | NOW | NEXT`)
- **Added:** `src/agentoodle/evomind/situation.py` — code-owned, secret-scrubbed, strictly budgeted `PAST | NOW | NEXT` frame compiled fresh before every multi-step LLM turn (verified tool receipts, duplicate-failure loop guard, live EvoMind open contradictions/OS/scope, applicable shadow/validated CDM patches, matching active If-Then `EvoRule`s, and `recovery.is_irreversible()` guard reminders).
- **Modified:** `src/agentoodle/evomind/__init__.py` (exported `situation`), `src/agentoodle/core/loop.py` (non-fatal ephemeral injection inside `_think()` only when `self.job.used` or `self.brought` is non-empty — zero mutation of `self.messages` and zero overhead on simple 1-turn Q&A), `src/agentoodle/api/routes/evomind.py` (`POST /api/v1/evomind/situation` preview endpoint).
- **Added:** `tests/evomind_validation/test_situation_frame.py` (`2` tests).
- **Bug caught & fixed by test:** Naive end-truncation chopped off `NOW:`/`NEXT:` under tight `max_chars=400` → switched to **proportional section budgeting** reserving `header`, `GOAL`, `NOW`, `LOOP GUARD`, and `NEXT` first while trimming oldest `PAST` receipts.
- **Verified:** **`54/54` pytest passed** (`53` in full suite + `2/2` `test_situation_frame.py` after budget fix).

### `2026-12-29` — Closed-Loop EvoMind Flywheel (Execution → Outcome → Patch/Rule → Next-Run Context)
- **Added:** `src/agentoodle/evomind/flywheel.py` — closes the compounding intelligence loop while strictly enforcing PLE anti-autophagy safety:
  - `capture_task_outcome()` writes objective `evomind_outcomes` (trusted verifiers only, deduplicated per `(task_id, verifier)`), detects in-run self-corrections (tool failure → recovery sequence), mints candidate `EvoDecisionPatch` & deterministic safe `EvoRule` entries (`http_429_rate_limit`, `transient_timeout`, `schema_mismatch`, `missing_file_path`), and invokes `ple.evaluate_and_evolve()`.
  - `capture_user_rating()` turns owner **`Right` / `Not right`** clicks into `human_approval` verifier proof and mints corrective patches when the owner supplies feedback.
  - `backfill_historical_outcomes()` ingests real finished `Task` and `answer.rated` records into EvoMind.
  - `auto_check_contradiction()` wires automatic contradiction detection for overlapping `(entity_id, predicate)` assertions.
- **Modified:**
  - `src/agentoodle/core/loop.py` — wired non-fatal `flywheel.capture_task_outcome()` on every non-quiet task completion/failure.
  - `src/agentoodle/api/routes/receipt.py` — wired `flywheel.capture_user_rating()` on `POST /{task_id}/rate`.
  - `src/agentoodle/evomind/contracts.py` & `src/agentoodle/evomind/context.py` — added `active_rules` to `ContextBundle` so active If-Then rules inject automatically alongside WEM assertions and CDM patches.
  - `src/agentoodle/llm/embeddings.py` — passed `input_type="query"` for `question()` calls (preserving `passage` for indexing).
  - `src/agentoodle/api/routes/evomind.py`, `src/agentoodle/static/memory.js`, `src/agentoodle/static/index.html` (`?v=132`) — added `POST /api/v1/evomind/flywheel/cycle`, `outcomes` / `validated patches` telemetry, and the **Run Flywheel Cycle** button inside `#memAssurance`.
- **Added:** `tests/evomind_validation/test_flywheel.py` (2 tests covering failure → rule, recovery → patch, idempotency, owner correction rating, context rule injection, and auto contradiction detection).
- **Verified:**
  - **`26/26` pytest passed** (`tests/test_evomind.py`, `tests/evomind_validation/`, `5.20s`).
  - Live `POST /api/v1/evomind/flywheel/cycle?limit=80` on PostgreSQL (`pgvector:pg16`, `vector 1.0.0`): **`outcomes: 0 → 90`** (`80` real finished tasks + `10` real owner ratings), **`patches: 1 → 50`** (`49` candidate patches compiled), `self_correction_rate: 0.9667`, `calibration_error: 0.3333 → 0.3135`, `verdict: healthy`.
- **UI polish:** Spaced `#memAssurance` metric cells (`display:flex;justify-content:space-between;gap:8px`, tabular numerals) and bumped `memory.js?v=133`.

### `2026-12-29` — Native `pgvector/pgvector:pg16` + EvoMind Contradictions, If-Then Rule Engine & Continuous Intelligence Assurance
- **PostgreSQL upgraded to native `pgvector/pgvector:pg16`:**
  - Saved clean pre-swap backup: `data/evomind/cold/pg16_pre_pgvector_backup.sql.gz` (`339.7 MB`).
  - Updated `docker-compose.yml` (`postgres:16-alpine` → `pgvector/pgvector:pg16`), enabled `CREATE EXTENSION IF NOT EXISTS vector;` (**`vector 1.0.0`** active; all `6,577` `evomind_assertions` intact).
  - Added `pgvector_installed()` and per-bind caching (`_VERIFIED_BINDS` skipping `:memory:` SQLite to prevent `id(eng)` reuse collisions) in `src/agentoodle/evomind/storage.py`.
- **Added 3 native engines directly inside `src/agentoodle/evomind/`:**
  - `contradictions.py` (`evomind_contradictions`): detects & classifies all 8 types (`factual`, `temporal`, `contextual`, `logical`, `causal`, `policy`, `instructional`, `self_contradiction`), enforces `root_source_id` evidence independence, recalibrates confidence, and preserves unresolved conflicts without silently overwriting claims.
  - `rules.py` (`evomind_rules`): Conditional Knowledge & If-Then Rule Engine supporting nested `AND`/`OR`/`NOT` AST, strict exception precedence, environment scoping, temporal validity/expiration, dependencies, conflict-group priority, immutable versioning, repeated-failure auto-suspension, governance blocking, and validation-gated activation.
  - `assurance.py` (`evomind_assurance_runs`): Independent Continuous Intelligence Assurance (CIA) engine tracking all 12 Intelligence Stability metrics, Expected Calibration Error (ECE), policy oscillation detection (`A→B→A→B`), independent regression gating, and automatic suspension/rollback.
- **API & Unified Memory UI:**
  - Updated `src/agentoodle/evomind/__init__.py`, `src/agentoodle/api/routes/evomind.py` (`/assurance`, `/assurance/run`, `/contradictions`, `/rules`, `/rules/{id}/activate`, `/rules/evaluate`, enriched `/status`), `src/agentoodle/api/routes/memory.py`, `src/agentoodle/static/memory.js`, and `src/agentoodle/static/index.html` (`?v=131`) to display `Vector index: pgvector`, `pgvector: native (pg16)`, `Contradictions`, `If-Then rules`, `Assurance`, the 12 metrics grid, and the live **Run Assurance Check** button directly inside the EvoMind Memory UI.
- **Bugs caught & fixed by validation suite:**
  - `src/agentoodle/evomind/cdm.py`: `find_applicable_patches()` allowed Windows-only patches to leak to Linux (`SI_005`) → added strict OS-family filter (`p.os_family in {"any", target_os}`).
  - `src/agentoodle/evomind/storage.py`: `_VERIFIED_BINDS` collided on reused Python `id(eng)` for SQLite `:memory:` engines → skipped cache for `:memory:` SQLite.
- **Added `tests/evomind_validation/test_intelligence_evolution.py`** covering `SI_001..008`, `SC_001..007`, all 8 contradiction types + evidence independence, `RULE_001..012`, Section 14 learning failures (policy oscillation, ECE, contamination, regression), Section 16 epistemic reliability, Section 17 collective learning, Section 18 goal integrity, Section 21 Five Hard Tests (`A–E`), and CIA 12-metric assurance.
- **Verified:**
  - **`50/50` pytest passed** across `tests/test_evomind.py`, `tests/evomind_validation/` (including `test_intelligence_evolution.py` `4/4`), `tests/test_gemini_thought_signature.py`, `tests/test_antigravity_pillars.py`, `tests/test_production_contracts.py`, and `tests/test_state_delta.py`.
  - Live API confirmed `pgvector_available: true`, `pgvector_enabled: true`, `verdict: healthy` (`6,559` active / `6,577` total assertions, `5,658` entities, `2,562` edges, `knowledge_contamination_rate: 0.0`, `goal_integrity: 1.0`).
  - **Live Browser UI & Chat (`http://localhost:8001/` — zero console errors, zero 4xx/5xx):** `memory.js?v=131` loaded `200`, Memory UI displayed `Vector index: pgvector` / `pgvector: native (pg16)` + all 12 metrics, clicking **Run Assurance Check** returned `HTTP 200` and refreshed cleanly, and live Chat recalled *"Your preferred table style in EvoMind is dark-mode compact tables."* in `5s`.

### `2026-12-29` — Complete Hard Cutover to EvoMind-Only (All Legacy Systems & Tables Deleted)
- **Cold backup taken before drop:** `data/evomind/cold/legacy_cutover_backup_20261229T072108Z.json.gz` (`2.98 MB`: `2` namespaces, `34` permissions, `6,590` nodes, `2,596` edges).
- **Added EvoMind-native replacements:**
  - `src/agentoodle/evomind/utils.py` (`scrub_secrets`, `normalize_os`, `normalize_scope`, `compile_semantic_recipe`).
  - `src/agentoodle/evomind/work.py` (`record_work`, `search_work`, `open_memory`, `change_memory`, `done`, `remember_shared`, `create_assertion_node`, `link_edge`, `traverse_graph`, `ensure_namespace`, `purge_expired`, `warm_begin`).
  - `src/agentoodle/evomind/listed.py`, `src/agentoodle/evomind/texts.py` (pure indexing helpers moved cleanly into `evomind`).
- **Expanded `src/agentoodle/evomind/storage.py`:**
  - Added indexed metadata columns on `evomind_assertions` (`agent_id`, `task_id`, `namespace`, `kind`, `memory_tier`, `metadata_json`).
  - Added `evomind_edges`, `evomind_namespaces`, `evomind_permissions`.
  - **Bug fixed:** Guarded `ensure_schema()` DDL checks behind `_VERIFIED_BINDS` + `information_schema.columns` inspection so hot API/worker requests never issue `ALTER TABLE` locks!
- **Added `cdm.record_episode()` in `src/agentoodle/evomind/cdm.py`** (removed `import_from_procedural()` & all `procedural.*` references).
- **Rewired 100% of platform callers to EvoMind-only:** `core/memory.py` (zero flat `.md` files or `EVOMIND_PRIMARY` branch), `core/loop.py`, `core/macro_compiler.py`, `core/recovery.py`, `omni_desktop/recorder.py`, `evomind/{wem,cdm,context}.py`, `worker.py`, `scheduler.py`, `agents/fundamentals.py`, `tools/gateway.py`, `overseer/hands.py`, `overseer/playbook.py`, `cognition/histories.py`, `cognition/memory.py`, `integrations/platform/{apps,service}.py`, `api/routes/{agents,chat,evomind,integrations,lineage,memory,ops}.py`, `static/memory.js`, `static/index.html` (`?v=130`).
- **Deleted ALL legacy platform memory modules, files, toggles, and PostgreSQL tables:**
  - Removed `src/agentoodle/memory/` (entire folder), `src/agentoodle/core/procedural.py`, `src/agentoodle/evomind/migrate.py`, `data/memory/` (including `.earlier/`), `EVOMIND_PRIMARY` env flags in `docker-compose.yml`, `/api/v1/evomind/migrate`, and legacy ORM classes (`MemoryNode`, `MemoryEdge`, `MemoryVector`, `MemoryNamespace`, `MemoryPermission`) in `models.py` + `db.py`.
  - Atomic PostgreSQL backfill: `6,537/6,537` active work-graph nodes (`source_id` cleaned: `legacy_node:`→`work_graph:`, `legacy_md:`→`owner_doc:`, `legacy_vault:`→`owner_fact:`), `2,559` remapped edges, `2` namespaces, `34` permissions.
  - **`DROP TABLE IF EXISTS memory_vectors, memory_edges, memory_nodes, memory_permissions, memory_namespaces CASCADE;`** — confirmed `Did not find any relation named "memory*"`.
- **Untouched safety note:** `overseer/vault/` (separate encrypted SQLite security/consent DB holding `1` sensitive `held` item) was deliberately left encrypted and intact so no user secret is destroyed or exposed.
- **Verified:**
  - **`46/46` pytest passed** (`tests/test_evomind.py`, `tests/evomind_validation/`, `tests/test_gemini_thought_signature.py`, `tests/test_antigravity_pillars.py`, `tests/test_production_contracts.py`, `tests/test_state_delta.py`, `31.17s`).
  - Full Docker stack rebuilt & running (`api`, `worker`, `scheduler`, `guardian`, `gateway`, `overseer`); zero `ImportError`, `UndefinedTable`, or `Traceback` errors in logs.
  - Live API checks: `engine=evomind`, `total=6,553` (`wem=4,117`, `work=2,346`, `app=90`), `edges=2,559`, `entities=5,652`, `patches=1`, `namespaces=2`, `lineage jobs=5`.
  - **Live Browser UI & Chat (`http://localhost:8001/` — zero JS errors, zero HTTP 500s):** Legend shows ONLY `WEM`, `CDM`, `WORK`, `APP` (no `STM`/`WM`/`LTM`). Background job live-incremented `6,553→6,555` active, `5,652→5,654` entities, `2,559→2,560` edges, `3→4` outbox. Chat recalled `evomind_ui_check.md` straight from EvoMind WEM (*"Anna prefers dark-mode compact tables for EvoMind reports."*, `5 steps · 15.4s`).

### `2026-12-29` — EvoMind `EVOMIND_PRIMARY=1` Full Live Sync Across Every Step, Chat & Memory UI
- **Modified:** `docker-compose.yml` — enabled `EVOMIND_PRIMARY: "1"` for `api`, `worker`, and `scheduler`.
- **Modified:** `src/agentoodle/evomind/migrate.py` — added `evomind_primary_enabled()`, idempotent `sync_node_to_wem()` (mirrors create, update, expire, and `forgotten` → `revoked`), and savepoint-guarded `sync_node_safely()`.
- **Modified:** `src/agentoodle/memory/service.py`, `src/agentoodle/memory/work_graph.py`, `src/agentoodle/memory/manager.py` — wired `sync_node_safely(db, node)` on every `MemoryNode` create/update so jobs, chat turns, shared facts, and API writes mirror into EvoMind WEM automatically in real time.
- **Modified:** `src/agentoodle/core/memory.py` — synced `at_hand()`, `search` (`evomind_world` + `evomind_patches`), `open` (reads active EvoMind WEM documents, excluding revoked docs from `there_are`), `add`/`write` (writes directly to EvoMind WEM with versioned superseding, zero flat `.md` disk writes), and `forget` (marks `status="revoked"` + emits `world.assertion.revoked` in outbox).
- **Modified:** `src/agentoodle/api/routes/memory.py` — added `_evomind_summary()` to `/api/v1/memory/stats` and `/api/v1/memory/explorer`, included EvoMind-native WEM assertions & CDM patches (`scope=evomind` filter), and extended `/expire` & `DELETE` to revoke EvoMind assertion IDs cleanly.
- **Modified:** `src/agentoodle/static/memory.js`, `src/agentoodle/static/index.html` (`?v=129`) — surfaced live EvoMind KPI cards (`EvoMind active`, `EvoMind entities`, `CDM patches`, `PLE outcomes`, `WEM owner/docs`), `WEM`/`CDM` legend & type/scope filters (`EvoMind only`, `EvoMind + work graph`).
- **Added:** `tests/evomind_validation/test_live_sync.py` (3 tests: `sync_node_to_wem` lifecycle idempotency, `core.memory` round-trip in `EVOMIND_PRIMARY=1` mode with zero flat files, and revoked doc exclusion from `there_are`).
- **Bugs caught & fixed:**
  - `core/memory.py` `open` branch listed revoked document names in `there_are` (fixed by joining active `EvoAssertion` rows) and caught missing `EvoAssertion` import in that branch.
- **Verified:**
  - **`28/28` pytest passed** (`tests/test_evomind.py`, `tests/evomind_validation/`, `tests/test_procedural_and_recovery.py`, `6.88s`).
  - Rebuilt `agentoodle-app:latest` and restarted `agentoodle-api` (healthy), `agentoodle-worker`, and `agentoodle-scheduler`; confirmed `EVOMIND_PRIMARY=1` inside all 3 containers.
  - Idempotent catch-up migration: `6,527/6,527` active work-graph nodes (`55` forgotten skipped), `29/29` non-`held` Vault rows (`1` held locked, `0` errors).
  - **Live Browser UI + Chat Verification (`http://localhost:8001/`):** Zero JS console errors. Memory tab loaded `6,542` active / `5,643` entities / `1` CDM patch / `0` PLE outcomes with `WEM`/`CDM` legend and `EvoMind only` filter showing `notes.md`, `memory.md`, Vault `domain` rows, and CDM patch. Sent live chat (`NVIDIA · nvidia/nemotron-3-ultra-550b-a55b`, `34.1 s`) asking to save and read back `evomind_ui_check.md`; Memory UI immediately updated to **`6,547` active (`+5`) / `5,646` entities (`+3`)** showing `WEM evomind_ui_check.md · document` (`owner_private`, `taint: trusted`, `v1`, `92%`) plus the 2 auto-mirrored `WORK` nodes.
  - **PostgreSQL Parity Check:** `FLAT FILE EXISTS: False` and **`active memory_nodes=6533 | mirrored evomind legacy_node=6533`** (exact 1:1 parity across live chats and tool calls).
- **Known note:** Configured embedding model `nvidia/nemotron-3.5-embed-1b` returned `HTTP 400` on live calls; EvoMind transparently falls back to lexical + confidence hybrid scoring without failing writes/reads.

### `2026-12-29` — Full Live Memory Migration to EvoMind + Legacy Flat-File Retirement
- **Added:** `src/agentoodle/evomind/migrate.py` — idempotent bulk migration across all 4 legacy stores (`procedural`, `markdown`, `work_graph`, `vault`) with recursive `_scrub_obj()` secret scrubbing, cold backup to `data/evomind/cold/legacy_backup/<ts>/`, safe `held` Vault skip (never decrypts sensitive held items), and `retire_legacy_files()`.
- **Modified:** `src/agentoodle/api/routes/evomind.py` (`POST /api/v1/evomind/migrate?retire_files=...`), `src/agentoodle/core/memory.py` (`at_hand()` reads directly from EvoMind WEM when flat files are retired), `src/agentoodle/core/procedural.py` (`record_episode()` writes directly to EvoMind CDM/PLE when `EVOMIND_PRIMARY=1`).
- **Added:** `tests/evomind_validation/test_migration.py` (long 9,000-char JSON safety, secret scrubbing, backup, file retirement, idempotency).
- **Bugs caught & fixed:**
  - `migrate.py` sliced JSON strings mid-quote (`[:6000]` before `json.loads`) → replaced with recursive `_scrub_obj()`.
  - `migrate_vault()` omitted `vdb` session argument in `decrypt(vdb, row.statement_enc)` → fixed (`errors: 0`).
- **Live migration verified (`http://localhost:8001/api/v1/evomind/status`):**
  - `procedural`: `1/1` migrated (`ledger.json` backed up & removed)
  - `markdown`: `2/2` files (`4` sections — `memory.md`, `notes.md` backed up & removed)
  - `work_graph`: `6,527/6,527` active migrated (`55` `forgotten` skipped; Run #2 `imported: 0`)
  - `vault`: `29/29` non-`held` migrated (`1` `held` sensitive item kept safely encrypted; `errors: 0`)
  - Final EvoMind PostgreSQL counts: `entities: 5,643`, `assertions_active: 6,542`, `assertions_total: 6,560`, `patches: 1`
  - Runtime verified: `AT_HAND_FROM_EVOMIND=True` (`4,452` chars).
- **Safety hold:** Legacy PostgreSQL tables (`memory_nodes`, `owner_memories`) and Python modules still imported by existing routes were **not** dropped destructively pending explicit user confirmation.

### `2026-12-29` — EvoMind 10-Category Architecture Validation Framework & Bi-Temporal Fix
- **Added:** `tests/evomind_validation/` (`test_wem_suite.py`, `test_cdm_suite.py`, `test_ple_suite.py`, `test_context_security_e2e.py`) covering `WEM_001..010` (incl. critical bi-temporal CEO A→B→learned-in-June test), `CDM_001..010` (identical situation with different constraints, expiry, revocation, conflict set, external taint), `PLE_001..010` (evidence integrity, LLM self-report ignored, eval gate, mutation budget, auto-rollback), `CA_001..010` (cross-tenant zero-leakage & budget), `DI_007` (outbox idempotency), `SEC_001..007` (multi-hop attenuated token security), `E2E` Golden Benchmark (`Baseline < WEM < WEM+CDM < WEM+CDM+PLE`), and 250-entity / 100-patch scale latency smoke.
- **Bug caught & fixed (major):** In `src/agentoodle/evomind/wem.py` (`state_at()`), a superseded assertion's `valid_to` had been hiding what was believed *before* the superseding fact's `recorded_at`! Fixed to honor `valid_to` only when the superseding assertion's `recorded_at <= known_at` — making bi-temporal time-travel mathematically exact.
- **Verified:** **`16/16`** EvoMind validation tests green (`4.98s`), **`70/70`** total tests green across all 12 suites; rebuilt `agentoodle-app:latest` (`agentoodle-api` healthy, `agentoodle-worker` running); live PostgreSQL checks verified (`SUPERSEDED_OK=True`, `CEO_NOW=Bob`, `CTX_OK=True MS=12.99ms`).

### `2026-12-29` — EvoMind Unified Cognitive & Memory Architecture Migration
- **Added:** `src/agentoodle/evomind/` package:
  - `contracts.py` — frozen Pydantic v2 contracts (`TemporalProvenance`, `IdentityContext`, `GoalSpec`, `EntityRecord`, `EvidenceRecord`, `AssertionRecord`, `DecisionPatchRecord`, `OutcomeRecord`, `EvoEvent`, `ContextBundle`) + `ObjectStore` & `EventBus` protocols.
  - `storage.py` — additive SQLAlchemy tables (`evomind_entities`, `evomind_evidence`, `evomind_assertions`, `evomind_decision_patches`, `evomind_outcomes`, `evomind_outbox`), PostgreSQL + optional `pgvector` auto-detection, SQLite test compatibility, `LocalObjectStore` (MinIO drop-in ready), and `embed_text()` reusing `agentoodle.llm.embeddings`.
  - `wem.py` — bi-temporal append-only World Evolution Model (`record_entity`, `record_evidence`, `assert_fact` with supersession preserving history, `state_at` time-travel, hybrid `current_assertions`).
  - `cdm.py` — Causal Decision Mesh (`propose_patch`, `find_applicable_patches` enforcing explicit preconditions/exclusions/expiry/taint/conflict sets, idempotent `import_from_procedural()`).
  - `ple.py` — Policy Learning & Evolution with anti-autophagy defense (ignores `llm_self_report`, blocks `taint="external"` auto-promotion, requires `eval_suite` pass, enforces daily mutation budget, auto-rolls back degraded policies).
  - `capabilities.py` — HMAC-SHA256 chained attenuated delegation tokens (child strictly ⊆ parent, `<1ms` verification outside LLM).
  - `context.py` — unified `ContextAssemblyEngine` fusing WEM + CDM + `core/procedural.py` under strict char budget with shared embeddings + non-fatal `assemble_safe()` fallback.
  - `consolidate.py` — expiry sweep, cold-tier archival to `ObjectStore`, and sanitized `collective` promotion.
- **Added:** `src/agentoodle/api/routes/evomind.py` — `/api/v1/evomind/{status,migrate,assertions,patches,context,consolidate}` routes.
- **Modified:** `src/agentoodle/main.py` (mounted `evomind_routes` + non-fatal `ensure_schema()` on startup), `src/agentoodle/core/loop.py` (wired `evomind.context.assemble_safe()` into `_learned()` and `_screen_act(window_state)`, and verified `delta` outcomes into `evomind.ple.record_outcome()`).
- **Added:** `tests/test_evomind.py` (`5` comprehensive tests).
- **Bugs caught & fixed:**
  - In `consolidate.py`, changed `elif` to `if` so newly expired patches are archived to cold storage in the same consolidation pass.
  - In `cdm.py`, `import_from_procedural()` now reads `procedural._load_unlocked()` directly (instead of OS-filtered `query_procedures()`) so cross-OS recipes migrate completely.
  - Fixed 4-space indentation inside `main.py` `lifespan()` caught immediately by container startup.
- **Verified:** **`59/59` tests green** (`54` existing + `5` new in `test_evomind.py`, `7.22s`). Rebuilt `agentoodle-app:latest`; `agentoodle-api` (**healthy**) & `agentoodle-worker` (**running**). Live PostgreSQL checks: `dialect=postgresql`, `pgvector_available=false` (JSON float vector fallback active; ready for `pgvector/pgvector`), `MIGRATE imported=1 skipped=0`, `CTX_OK=True MS=174.75`.

### `2026-12-28` — Universal Side-Card File Viewer (Excel, Word, PowerPoint, CSV/TSV, PDF, Code/Text)
- **Root cause:** Clicking `.xlsx` / `.docx` / `.pptx` / extra code files returned `kind="binary"` in `deliveries.py` (showing *"This file type cannot be shown here"*) and fell into `_packed_text()` raw XML chunks in `local_files.py`.
- **Added:** `src/agentoodle/files/preview.py` — multi-sheet `.xlsx`/`.xlsm` parser (`openpyxl`), stdlib `.docx` & `.pptx` Markdown extractors, and comprehensive `TEXT_KIND_MAP`.
- **Modified:** `src/agentoodle/mcp_servers/local_files.py` — `read_text()` now formats `.xlsx`/`.xlsm` as clean GFM Markdown tables, `.docx` preserving tables, and `.pptx` as slide-by-slide Markdown.
- **Modified:** `src/agentoodle/api/routes/deliveries.py` — `view_file()` returns structured multi-sheet `spreadsheet` JSON (workspace) or Markdown tables (host computer), `.docx`/`.pptx` Markdown, extracted `.pdf` text fallback on host, and expanded text/code support.
- **Modified:** `src/agentoodle/static/chat.js`, `src/agentoodle/static/style.css`, `src/agentoodle/static/index.html` — added interactive sheet tabs (`fv-sheets`) + Living Interactive Table rendering for `.xlsx`/`.xlsm`/`.csv`/`.tsv` (with RFC-4180 quoted CSV parser), widened side card (`min(920px, 94vw)`), bumped cache-buster `?v=130 → ?v=131`.
- **Added:** `tests/test_file_preview.py` (`3` tests); generalized cache-buster regex assertions in `test_living_table.py` & `test_teach_workflow.py`.

### `2026-12-28` — Fixed Lineage Helper-Agent Collapse Bug
- **Root cause:** In `core/loop.py`, `_event()` unconditionally overwrote `details["by"]` with the parent agent's name (`self.name`, e.g. `"Agentoodle"`), so `api/routes/lineage.py` collapsed both `ai_news_researcher` and `excel_news_writer` into one key (`"Agentoodle"`), showing `(1)` instead of `(3)` in Lineage (while graph-based jobs like `World watch` showed all `8` from `plan_json["agents"]`).
- **Modified:** `src/agentoodle/core/loop.py` — `_event()` now preserves explicit `details["by"]` (`{"by": self.name, **details}`); `agent.started` / `agent.completed` / `agent.failed` emit `helper_name`, `helper_agent_id`, and `by: name`.
- **Modified:** `src/agentoodle/api/routes/lineage.py` — added `_helper_name_from_row()` (prefers `helper_name`, falls back to parsing `"<name> started"` from `ExecutionEvent.message` so **existing** jobs like `c2b000f8` render all connected helpers immediately!), preserves real persistent `helper_agent_id`, and attributes `job_graph()` runtime state to the exact helper node.
- **Added:** `tests/test_lineage_helpers.py` (`2` regression tests, passing `1.90s`).

### `2026-12-28` — Bet #2: "Show Me Once" Semantic Workflow Recorder & Compiler (`● Teach`)
- **Added:** `src/agentoodle/omni_desktop/recorder.py` — thread-safe cross-OS semantic recorder (Windows/macOS/Linux; NO audio, NO heavy video, NO raw passwords). Zero CPU overhead when idle.
- **Added:** `src/agentoodle/core/macro_compiler.py` — deterministic trace-to-recipe compiler with automatic modality upgrade (`code_read_table` for spreadsheets, `browser_semantic` for web/LinkedIn, `semantic_element` for desktop GUIs), automatic parameter extraction, irreversibility safety locks, `procedural.py` persistence, and `schedule_compiled_recipe()`.
- **Modified:** `src/agentoodle/desktop_host.py` — added token-protected `Route("/teach/{op}")` (`status`, `start`, `stop`, `mark`).
- **Modified:** `src/agentoodle/api/routes/desktop.py` — added `/teach/status`, `/teach/start`, `/teach/stop`, `/teach/schedule` (routes cleanly to `desktop_host` in Docker mode or local `get_recorder()` natively).
- **Modified:** `src/agentoodle/static/index.html`, `src/agentoodle/static/chat.js`, `src/agentoodle/static/style.css` — added `● Teach` pill button next to `📎` (pulses red while recording), Compiled Workflow Card (`Run now`, 1-click `Schedule` picker, modality & draft-only safety badges), cache-buster bump `?v=129 → ?v=130`.
- **Added:** `tests/test_teach_workflow.py` (`4` tests). Updated `tests/test_living_table.py` version assertion (`?v=130`).
- **Verified:** **`49/49` tests passing** (`38.46s`); rebuilt `agentoodle-app:latest`, restarted `agentoodle-api` (healthy) & `agentoodle-worker` (running), restarted `desktop_host` daemon on port `8765`, verified live `INDEX_TEACH_V130=True`, `JS_TEACH_OK=True`, and `/api/v1/desktop/teach/status`.

### `2026-12-28` — Living Interactive Table Mini-App ("Verified Mini-App" Wedge #1)
- **Modified:** `src/agentoodle/core/loop.py` — updated `HOW` reply rule so all models format structured multi-column records as GFM Markdown tables with exact verified totals instead of numbered pipe lists.
- **Modified:** `src/agentoodle/static/chat.js` — added tolerant outer-pipe-optional GFM parsing, automatic rescue of legacy numbered pipe lists (e.g., `List (Scenario ID | Name | Description | Active):` + `1. ... | ...`), live search, numeric-aware click-to-sort headers, auto-detected categorical filter pills, status cell pills, row selection + `Ask about N` composer action, `Copy TSV`, UTF-8 BOM `Export CSV` with spreadsheet formula-injection neutralization, and a single delegated listener (`initLivingTables()`).
- **Modified:** `src/agentoodle/static/style.css` & `src/agentoodle/static/index.html` — theme-aware Living Table styling with sticky headers and cache-buster bump `?v=128 → ?v=129`.
- **Added:** `tests/test_living_table.py` (`6` tests executing production `chat.js` inside Node.js VM).
- **Verified:** Live container rebuilt & healthy (`HEALTH={"status":"ok"}`, `INDEX_V129=True`, `LIVE_JS_OK=True`, `LIVE_CSS_OK=True`). Tests: **`45/45` passing** (`39` existing + `6` new in `test_living_table.py`, `2.46s`).

### `2026-12-28` — Created Living Changelog (`update_from_antigravity.md`)
- Documented complete inventory of all added, migrated, and modified files verified against `git status -s`.
- Recorded core design invariants, latest test/live verification results, and chronological history.

### `2026-12-28` — Outcome-Verified Procedural Memory & Transactional Recovery Loop
- **Added:** `src/agentoodle/core/procedural.py` (semantic coordinate-free recipes, Bayesian reliability, decay, secret scrubbing, hybrid scoring, OS/scope normalization).
- **Added:** `src/agentoodle/core/recovery.py` (10-class failure taxonomy, irreversibility gate, modality escalation ladder, cross-OS `CheckpointManager`, secret-scrubbed research query builder).
- **Modified:** `src/agentoodle/core/loop.py` (`import os`, `_detect_target_os()`, `_research_on_stuck()`, automatic recall in `_learned()` and `_screen_act(window_state)`, checkpoints before mutating desktop actions, recovery tracking in `_small()` and `_unwrap_batch_delta()`, verified recipe recording on `screen_changed: True`).
- **Added:** `tests/test_procedural_and_recovery.py` (`8` tests).
- **Bugs caught & fixed:**
  - Added missing `import os` in `core/loop.py`.
  - Fixed `is_irreversible()` regex boundary bug where `_` in MCP names (`email__send_message`, `omni__kill_app`) broke `\b` matching; normalized separators and updated space-normalized tokens (`kill(?:\s+app)?`, `post\s+message`, `empty\s+trash`, `delete\s+forever`, `deploy\s+prod`).
- **Verified:** `39/39` tests green; rebuilt `agentoodle-app:latest` and restarted `agentoodle-api` (healthy) & `agentoodle-worker` (running); live `target_os=windows` auto-detected inside Linux container.

### `2026-12-28` — Full Cross-OS Parity Sync (Windows, macOS, Linux/Ubuntu)
- **Modified:** `src/agentoodle/omni_desktop/macos.py` — added `_ax_bounds()` for real `(x, y, width, height)` in `get_ui_tree()` and `get_focused_element()`, plus `timeout_ms` deadline.
- **Modified:** `src/agentoodle/omni_desktop/linux.py` — fixed `set_window_frame(minimize|restore)` when `xdotool` runs without `wmctrl`, added `xdotool getwindowgeometry --shell` bounds in `list_windows()`, added `AT-SPI2` bounds + `timeout_ms` deadline in `get_ui_tree()`, and added `Xlib XTest` vertical+horizontal + `xdotool` horizontal scrolling.
- **Modified:** `tests/test_state_delta.py` — fixed `MacDriver` import, split OS-native overrides vs shared `DesktopDriver` helpers, added Linux `minimize`/`restore` and XTest/horizontal scroll tests.
- **Verified:** `31/31` tests green (`9.10s`), cleared stale zombie PID on previous `agentoodle-worker`, rebuilt & restarted healthy stack; confirmed in-container `IN_CONTAINER_PARITY_OK tools= 32 delta_params= ['include_delta', 'return_crop', 'target_window_id']`.

### `2026-12-28` — Closed-Loop State-Delta Verification
- **Added:** `src/agentoodle/omni_desktop/delta.py` (`compute_visual_delta`, `compute_window_delta`, `encode_png_b64`).
- **Modified:** `omni_desktop/base.py`, `omni_desktop/windows.py`, `omni_desktop/macos.py`, `omni_desktop/linux.py` (`get_focused_element()`, ghost-window filtering, skip focus disturb when already active).
- **Modified:** `mcp_servers/omni_desktop.py` (opt-in `include_delta`, `target_window_id`, `return_crop` on `execute_batch`).
- **Modified:** `core/loop.py` (`_unwrap_batch_delta()` pops `delta_image_base64` into `images[]`, invalidates `screen_win_cache` on modal/window switch, emits crisp `NO VISUAL CHANGE DETECTED` hint).
- **Added:** `tests/test_state_delta.py`.

### Earlier Migrations & Foundations (Same Project Cycle)
- **Omni Desktop Migration:** Built `omni_desktop` (`windows.py`, `macos.py`, `linux.py`, `keys.py`, `apps.py`, `base.py`) + `mcp_servers/omni_desktop.py` and wired `desktop_host.py` / `api/routes/desktop.py` / `integrations/mcp_bridge.py` to replace CUA runtime while keeping legacy `cua_setup.py` / `cua-driver` untouched.
- **Gemini 3 `thought_signature` Preservation:** Preserved `extra_content` across streaming/non-streaming turns in `llm/llamacpp.py`.
- **Fallback Router Removal & Request-Storm Fix:** Removed automatic LLM fallback router in `llm/registry.py` & `llm/ollama.py`; raised `FIRST` hedging timeout to `20.0s`.
- **Modal/Hang Hardening & Annotations:** Added `SMTO_ABORTIFHUNG` + `GetLastActivePopup` + `10s` UIA cap in `windows.py`, non-destructive ruler in `annotate.py`, inline `@cx,cy` / `rect=(x,y,wxh)` in `base.py`, canonical pre-flight validator in `schema.py`.
- **Foreground App Launch & Planning Polish:** Changed `open_app` defaults (`in_front=True` / `in_background=False`), added independent pixel-only `_verify_screen_result()` check, tightened planning/thinking prompts (`HOW` / `_CONSIDER`), and wired `code → actions_file → batch` bridge.

### `2026-12-29` — Unified `BrowserController`, Real-Browser `open_app`, `known_steps` Hygiene, `cass timeline` Recency, & Inline Chat Images
- **Added:**
  - `src/agentoodle/web/browser_controller.py` — Unified Playwright-backed `BrowserController` (`playwright+cdp` for Chromium/Edge/Chrome/Brave/Opera, `playwright+bidi` for Firefox, `playwright+webkit` for WebKit) with persistent per-engine profiles, automatic on-demand `playwright install <engine>` (`ensure_engine_installed`), OS default browser detection on Windows (`_windows_default_browser_channel`), compact top-to-bottom DOM interactive snapshot including clickable `cursor: pointer` `<div>`/`<span>` controls (`data-ag-ref="eN"`, **11 ms** live on Blinkit), modal/overlay detection + `blocked_by_overlay` click guidance, generic `[eN] role "label"` / `role "label"` target normalization, and hard anti-retry-loop `403`/`429`/`503`/challenge block guard with 120 s per-host cooldown.
  - `src/agentoodle/web/cdp_browser.py` — Zero-extra-dependency stdlib RFC 6455 loopback CDP helper (binary path resolution for Edge/Chrome/Brave/Opera, host matching, AX snapshot formatting, fallback CDP actions).
  - `tests/test_browser_controller.py` & `tests/test_cdp_browser_fastpath.py` — Full regression suite (`31` tests total with `test_desktop_speed_and_accuracy.py`).
- **Modified:**
  - `src/agentoodle/mcp_servers/local_files.py` — Added `browser_navigate`, `browser_snapshot`, `browser_click`, and `browser_type` MCP tools; simplified `open_app` to hand `http`/`https` URLs directly to the user's real already-logged-in browser (with DNS check for dot-less site words like `blinkit` → `blinkit.com`), avoiding blank isolated profiles.
  - `src/agentoodle/mcp_servers/apps.py` — Changed `_start()` to open URLs as a **new tab in the current browser window by default**, passing `--new-window` only when `another_window=True`.
  - `src/agentoodle/tools/ten.py` — Grouped `browser_navigate`/`browser_snapshot`/`browser_click`/`browser_type` under `"browser"`, hid duplicate headless `--isolated` `mcp__playwright__*` tools when unified `BrowserController` tools are active, and clarified intent-based tool contracts (`web` crawler first for public reads/logos, `BrowserController` for JS interaction/clicks/logins, `open_app` only when visibly opening on screen).
  - `src/agentoodle/core/gate.py` — Fast-allowed safe read-only `browser_snapshot`, `http`/`https` `browser_navigate`, and browser-only `http`/`https` `open_app` to skip unnecessary 3–4 s Supervisor LLM calls.
  - `src/agentoodle/core/known.py` — Versioned `known_steps` cache key with `sha256(ten.TEN)[:12]` (`_contracts_hash()`), added `30`-day TTL (`TTL_DAYS = 30`), blocked speculative fuzzy replay (`_is_fuzzy_safe`) of window-opening calls (`open_app`, `close_app`, `launch_app`, `kill_app`, `screen*`), skipped memorizing window-opening step 1 when later corrective steps ran, and added `clear_all(db)`.
  - `src/agentoodle/cognition/cass.py` — Switched recency queries (`last`/`latest`/`recent` + agent name) from `cass search "*"` (0 hits) to `cass timeline --since ...` filtered by agent and sorted newest-first; mapped `"claude"` → `"claude_code"`.
  - `src/agentoodle/orchestration/desktop_loop.py` — Wired `BrowserController`/CDP fast-path + deterministic `judge()` fast-verify, removed forced `self.show = True` screenshot inside `judge()`, cached failed `show_behind` windows (`_no_behind`), added cross-step repeat `(window_id, x, y)` click guard (`_click_tries`), and tightened fallback `launch_app` polling (`0.4s` → `0.15s` with title check before UIA walk).
  - `src/agentoodle/api/routes/deliveries.py`, `src/agentoodle/static/chat.js`, & `src/agentoodle/core/loop.py` — Mapped `AGENTOODLE_OUTPUT_DIR` host paths strictly to `outputs/...` inside `_safe()`, rendered backticked host image paths and direct image URLs inline as `<img>` tags, and updated prompt guidance to embed images with `![alt](...)`.
  - `src/agentoodle/config.py` — Lowered default `worker_poll_seconds` from `2.0` → `0.2`.
  - `scripts/setup-windows.ps1`, `scripts/desktop-host.ps1`, & `scripts/desktop-host.sh` — Included `playwright` automatically across all install paths.
- **Bugs caught & fixed:**
  - Removed temporary extension relay (`extension_relay.py`, `deploy/edge-extension/`, `scripts/launch-edge-cdp.ps1`) to simplify stack (`-606` lines in `cd3c13a`).
  - Eliminated split-browser Cloudflare 403 spirals caused by headless `--isolated` `mcp__playwright__*` sitting beside real `BrowserController` tools.
  - Caught & resolved `open_app` always passing `--new-window`, `open_app` silently falling back to bundled Chromium on transient errors, `known_steps` replaying stale `open_app` calls via speculative `quick.answer`, `cass search "*"` returning 0 hits, `"claude"` missing `claude_code` (`1,330` sessions), `show_behind` spamming 8× failures on maximized windows, and `deliveries._safe()` ignoring `AGENTOODLE_OUTPUT_DIR` host paths.
- **Verified:**
  - Commits pushed on `origin/main`: `7bdbcab`, `2664eb8`, `68b76ab`, `eb51ba3`, `7d532ea`, `46c018f`, `96c3170`, `f4624f0`, `94dba71`, `eb21fab`, `921d06b`, `69b0fd7`, `cd3c13a`, `5601dd0`, `b4afc50`, `50fe60a`, `a23aa8a`, `206bc35`.
  - `31 passed in 3.78s` (`tests/test_browser_controller.py`, `tests/test_cdp_browser_fastpath.py`, `tests/test_desktop_speed_and_accuracy.py`).
  - Live checks: Edge/Chrome/Brave/Opera/Firefox all passed on `https://blinkit.com/` via `BrowserController` (Firefox auto-installed on first use; Blinkit DOM snapshot `11 ms`); `cass timeline` returned live `antigravity` & `claude_code` hits; `GET /api/v1/deliveries/files?path=C:/Users/conne/Documents/Agentoodle/openclaw_logo/openclaw_avatar.png` returned `HTTP 200 image/png`.
  - Docker image `agentoodle-app:latest` rebuilt and restarted (`agentoodle-api` `/health` HTTP 200, `agentoodle-worker` healthy, `desktop_host` daemon on `:8765` HTTP 200).

### `2026-12-29` — Follow-Up Production Hardening (`local_files`, `open_app`, `BrowserController`, `READ_AFTER`)
- **Modified:**
  - `src/agentoodle/mcp_servers/local_files.py` — Mapped Docker `/app/workspace/outputs/...` and mistaken double `outputs/` paths inside `AGENTOODLE_OUTPUT_DIR` to the real host file inside `resolve()` (preserving full allowed-folder containment); clarified `another_window=false` default so URLs open as a new tab in the current window; remembered the requested browser via `set_preferred_browser()` and warned against calling `browser_navigate` for the same URL.
  - `src/agentoodle/tools/ten.py` — Reinforced `another_window=false` default unless the user explicitly asks for a new/separate window.
  - `src/agentoodle/web/browser_controller.py` — Added `set_preferred_browser()` so follow-up `browser_navigate` calls reuse the browser explicitly requested in `open_app` instead of falling back to the OS default browser.
  - `src/agentoodle/core/loop.py` — Updated `READ_AFTER` to state it has no tools, added `_LEAKED_MONOLOGUE_RE` to block leaked reviewer/tool-planning monologue from overwriting user-facing answers, and marked unresolved reviewer faults as `completed_with_warnings` (`answer.unverified_fault` event).
  - `tests/test_browser_controller.py` — Added `test_read_after_blocks_leaked_monologue`.
- **Verified:**
  - Commits pushed on `origin/main`: `352e423`, `a593a24`, `6604d4b`, `5bba482`.
  - `32 passed in 3.08s` (`tests/test_browser_controller.py`, `tests/test_cdp_browser_fastpath.py`, `tests/test_desktop_speed_and_accuracy.py`).
  - Live services: `agentoodle-api` `/health` HTTP 200, `agentoodle-worker` restarted, `desktop_host` daemon running on `:8765`.

### `2026-12-29` — Lossless Compaction, Latency Hardening & Shared-Window Tab-Switch Fix
- **Modified:**
  - `src/agentoodle/core/loop.py` — Implemented lossless, non-mutating request-time compaction inside `_prune_stale_snapshots()`: state-superseding dedup (`list_windows`, `get_screen_size`, `browser_snapshot`, `get_desktop_state`, `window_state`), stale `thinking` stripping (keeps latest 1 assistant message), lossless `shelf.keep()` archival + `result_read(ref=...)` handles on evicted large outputs, deterministic Pinned Working Ledger (`_build_working_ledger`), and high-water-mark compaction (`_COMPACT_CHAR_THRESHOLD = 48_000`, tail `8` messages). Offloaded `evomind_context.assemble_safe()` inside `_screen_act()` via `await off_loop(...)`.
  - `src/agentoodle/hitl/supervisor.py` — Included built-in `mcp__cua__` tool descriptions in `_own_words()` and added a `20.0s` `asyncio.wait_for` timeout on the `think=True` second-look call (eliminated `101s` stall; observed `3.0s` / `<1s` allowed calls in live traces).
  - `src/agentoodle/llm/embeddings.py` — Reduced OpenAI-compatible embedding `max_wait` `20→3`, `timeout` `20→5`, and raised `_down_until` circuit-breaker cooldown `60s→300s` (eliminated `21s` startup stall).
  - `src/agentoodle/orchestration/desktop_loop.py` — Fixed `_run_batch()` coordinate scaling (`ox + float(v) / sc`, `oy + float(v) / sc`), updated `read_screen` to refresh live `list_windows` and skip `bring_to_front` when the same `pid` is already on top, and added a generic `0 ms` `may_change()` fast path for clicking a `tab`/`TabItem` whose label matches keywords from `self.goal` (without granting `own_place` over the whole window).
  - `src/agentoodle/overseer/playbook.py` — Guarded `about_tools()` against `EvoAssertion` objects lacking `.content`.
  - `tests/test_browser_controller.py` — Added tests for large-tool pruning, dedup + thinking stripping + `shelf` round-trip + ledger, high-water-mark compaction, `_run_batch` `frame_scale`, and `may_change()` requested tab switch.
- **Verified:**
  - Commits pushed on `origin/main`: `71545da`, `4dfacc0`, `c19bfd4`, `bc7300e`.
  - **`37 passed in 6.08s`** (`tests/test_browser_controller.py`, `tests/test_cdp_browser_fastpath.py`, `tests/test_desktop_speed_and_accuracy.py`).
  - Live telemetry improvements on Blinkit Chat UI (`3567fc86`, `a8e32e72`): startup delay `34s→11.4s`, embedding fallback `21s→0.95–5.7s`, supervisor click check `101s (blocked)→<1–3s (allowed)`, prompt tokens flat (`34,267` at turn 10 vs `42,223+` prior). Remaining wall-clock latency is driven by NVIDIA free-tier `nemotron-3.5-super-120b-a12b` emitting `3,400–4,700` `<think>` tokens per UI turn.
  - Known follow-up note: `local_files.resolve()` maps `/app/workspace/outputs/...`, not `/app/workspace/screenshots/...` yet.

### `2026-12-30` — Lineage Multi-Agent & UI Audit Fixes (`99660b5`..`24ae197`)
- **Modified:**
  - `src/agentoodle/core/tools.py`, `src/agentoodle/core/loop.py`, `src/agentoodle/jobs/live.py`, `src/agentoodle/static/lineage_dash.js`, `src/agentoodle/static/index.html` — persisted all `helper_agent_id`s, `helper_names`, and `origin_task_id` on scheduled workflows, rendered full team before first cron tick, and fixed singular/plural (`1 agent` / `N agents`).
  - `src/agentoodle/api/routes/lineage_dashboard.py` — read all `agent_ids` in `_members()` (stopped slicing `[:1]`), included `helper:*` nodes in Overview graph, added `helper_runs` timing/state query so `Agent Graph` shows `Helper (20)` and `Task Flow` shows `21/21 completed`, guarded `role_of.get(aid, ...)` against `KeyError`, prioritized active/scheduled/multi-agent finished jobs in `show=all`, and raised `MOST_JOBS` `24 → 60`.
  - `src/agentoodle/static/lineage_dash.css`, `src/agentoodle/static/lineage.js`, `src/agentoodle/static/style.css`, `src/agentoodle/static/app.js` — fixed KPI wrapping (`4 + 3` at `<=1500px`), unclipped `Run History` tab at `1280px`, equal-height aligned `.registry-card`, and `Agentoodle` `READY` badge.
- **Verified:** Backfilled `daily_ai_news_summary_9pm` (`agents: 2`); 20-agent workflow `#DCF357` (`21/21` completed) renders `agents: 20`; live browser verified at `1280×800` (`0` console / `0` HTTP errors).

### `2026-12-30` — Zero-Hardcoding CASS History Lookup Fix (`a2b5941`..`c29a512`)
- **Modified:**
  - `src/agentoodle/cognition/cass.py` — removed all hardcoded phrase, filler-word, regex, and agent-name lists (`_RECENCY_RE`, `_FILLER_WORDS`, `_AGENT_PHRASES`, `_KNOWN_AGENTS`, `_rewrite_recency_query()`).
  - `src/agentoodle/core/memory.py`, `src/agentoodle/tools/gateway.py` — exposed structured `agent` and `recent: bool` params on `memory.SPEC` / `memory.run()` / `history_search`; treated redundant `query == agent_slug` as `""` and skipped `work_memory_search` / `world_recall` noise when `agent + recent=true`.
  - `src/agentoodle/core/known.py` — included `memory.SPEC` in `_contracts_hash()` and flushed `6` stale `known_steps` rows.
- **Verified:** Live lookups confirmed `antigravity` (`hits: 3`) and `claude_code` (`hits: 3`) with zero hardcoding.

### `2026-12-30` — Jobs → Autonomous Triage Rebuild (`a0ad683`, `67ea802`)
- **Modified:**
  - `src/agentoodle/static/app.js`, `src/agentoodle/static/index.html`, `src/agentoodle/static/style.css`, `src/agentoodle/static/activity.js` — merged standalone `Activity` into `Jobs` (`Jobs | Scheduled | Autonomous`), moved badge to `Jobs`, renamed view to **Autonomous**, added `Quiet | Balanced | Proactive` mode switch, color-coded daily token budget & signal bar, `Dismiss all`, compact expandable rows with cost estimates, `Yes / Always / No / Never` actions, standing-rule Reset, and `See steps` links.
  - `src/agentoodle/activities.py`, `src/agentoodle/api/routes/activities.py` — added `PlatformSetting` (`autonomy.settings`), generic Jaccard topic-signature dedup & standing-rule matching, `dismiss_all()`, `_estimate_tokens()`, `POST /api/v1/activities/dismiss-all`, and `POST /api/v1/activities/settings`.
  - `tests/test_browser_controller.py` — added `test_activities_topic_signature_and_standing_rule_matching`.
- **Verified:** **`40 passed in 4.93s`**; `API_HEALTH_OK (200)`; live browser verified (`0` console / `0` HTTP errors).

### `2026-12-30` — Profile Overhaul: Durable Gate, Conflict Check, Prompt Preview & Chip Editor (`5ada916`)
- **Modified:**
  - `src/agentoodle/agents/owner_model.py` — added required `durable` & `one_off` booleans to `_READ` (zero hardcoding; rejects questions, status checks, and one-off commands), `_profile_conflict()` against `user_profile` (with generic token-overlap fallback when embeddings are offline) holding clashing notes in `conflict` status, `confirm()`, `edit()`, `promote()`, `restore_struck()`, `clear_pending()`, `owner_preview()`, and expanded proof retention (`3 → 5`).
  - `src/agentoodle/agents/fundamentals.py` — two-way `evomind_entities` / `evomind_assertions` sync in `save_profile()` superseding & removing cleared/deleted rows.
  - `src/agentoodle/activities.py` — removed duplicate `profile_text(...)` injection inside `_person()`.
  - `src/agentoodle/api/routes/profile.py` — added `GET /preview`, `POST /position/refresh`, `POST /learned/{id}/confirm`, `PATCH /learned/{id}`, `POST /learned/{id}/promote`, `POST /learned/restore`, `POST /learned/clear-pending`, and returned `detected_timezone` + `country` on `GET /api/v1/profile` (keeping `/position` backwards-compatible).
  - `src/agentoodle/static/index.html`, `src/agentoodle/static/settings.js`, `src/agentoodle/static/style.css` — rebuilt **Identity & preferences** (5 core fields, **Pinned facts** chip editor, collapsible **More details** with `auto: Asia/Kolkata`, dirty-state Save/Discard bar + `beforeunload`), **Learned from working with you** (filter tabs, expandable all-proof rows, conflict banner, non-wrapping `Keep / Edit / Promote / Not right / Restore`), **What agents actually see** preview, **Location access** (`~10 km` rounded vs exact on-demand cache + `Refresh`), and renamed Overseer's competing `My Profile` tab to **Privacy Vault**.
  - `tests/test_owner_model.py` — added tests for `one_off`/`durable` rejection, conflict holding, `edit`/`promote`/`restore`/`clear_pending`/`preview`.
- **DB Cleanup:** Removed 8 noisy/contradictory `owner_learned` rows (kept 1 valid preference) and superseded/deleted 2 ghost `evomind_entities` rows (`User said: Prefers short answers`, `User profile: people`).
- **Docker Note:** Active containers import from `/usr/local/lib/python3.11/site-packages/agentoodle/` (not `/app/src/agentoodle/`); sync files to **both** paths when hot-deploying.
- **Verified:** **`52 passed, 1 warning in 11.84s`**; `API_HEALTH_OK (200)` (`PREVIEW_TOKENS=152`, `ACTIVE=1`, `CONFLICTS=0`); live browser verified 6/6 PASS (`0` console / `0` HTTP 4xx/5xx).

### `2026-12-30` — Merged Briefings → Together Hub, Consolidated Navigation, `Ctrl+K` Palette & Actionable Badge Hygiene (`8bf8999`, `23606da`, `5aec753`)
- **Added:**
  - `src/agentoodle/api/routes/overseer_comms.py` — extracted `/briefings*` and `/chat*` routes out of `overseer.py` (~195 lines smaller; mounted via `router.include_router(_comms_router)` with zero URL changes). Includes `POST /chat/mark-all-read`, `DELETE /chat/{thread}`, `POST /chat/archive-stale`, `POST /chat/prune` (`prune_old_messages(db, days=30)` deleting **only read passive rows** in `job-updates`/`digest`/`n-*`), and `unread_recent` / `unread_stale` fields on `GET /chat/threads` (`ACTIONABLE_DAYS = 7`).
  - `src/agentoodle/static/palette.js` — global `Ctrl+K` / `Cmd+K` Command Palette indexing all pages/tabs, quick actions, Agents, recent Jobs, Knowledge sources, Chat sessions, and Together message threads.
- **Removed:**
  - Standalone `Briefings` sidebar link (`13 → 12` items), `#briefingsSection`, separate `Settings` tab (folded inline inside `Briefings`), and dead `src/agentoodle/static/briefings.js` (deleted from repo and containers).
  - Duplicate `Memory` sub-tabs from `Agents` and `Profile`.
  - **43 leaked test rows** across 8 junk threads in PostgreSQL `overseer_messages`.
- **Modified:**
  - `src/agentoodle/static/app.js` — consolidated `Memory` under **`Knowledge`** (`Sources | Memory`); `Agents` → `Agents | Lineage`; standalone `Profile`; `#/briefings` redirects to `#/together?tab=messages|briefings`.
  - `src/agentoodle/static/together.js` — unified 3-tab controller (`Messages`, `Briefings` with inline `Schedule & delivery settings`, `Diary & Presence`), `Unread only`, `Archive >7d`, `Prune >30d`, `Mark all read`, 2-click `Delete thread`, `window.openNotification(id)` deep-link, single active-tab poller, and **7-day actionable badge hygiene** (`99+` → `43`).
  - `src/agentoodle/overseer/brain.py` — wired automatic daily `prune_old_messages(db, 30)` inside `attend()`.
  - `src/agentoodle/static/dashboard.js` — added unified **`Needs you`** strip below the hero (`Together`, `Autonomous` via `act.needs_you`, `Access`, `Jobs`).
  - `src/agentoodle/static/index.html`, `src/agentoodle/static/style.css` — updated markup, cache-busters, high-contrast amber `.tg-tab-count` pill (`[hidden]`-safe), `.cmdk-*` palette styles, and `.db-needs` styles.
  - `tests/test_together.py` — added `test_chat_mark_all_read_long_thread_and_delete`, `test_chat_prune_only_removes_old_read_passive_messages`, `test_chat_recent_unread_badge_and_archive_stale`, and `palette.js`/`briefings.js` HTML assertions.
- **Verified:**
  - **`15 passed` (`8bf8999`), `44 passed` (`23606da`), `27 passed` (`5aec753`)**; fixed `nonlocal` → `global _last_prune_at` caught by pytest.
  - Deployed to all 4 running containers (`agentoodle-api`, `agentoodle-worker`, `agentoodle-overseer`, `agentoodle-scheduler`), `API_HEALTH_OK (200)`.
  - Live browser verified (`Overview` `Needs you` strip, `Together` amber `43` badge, `Archive >7d (212)` + `Prune >30d` + `Mark all read`, `Knowledge → Sources | Memory`, `Agents → Agents | Lineage`, standalone `Profile`, `Ctrl+K` filtering `digest`/`together`/`memory`, **`0` console errors, `0` HTTP 4xx/5xx**).

### `2026-12-30` — Observability → Watch & Live Events Overhaul
- **Modified:**
  - `src/agentoodle/api/routes/overseer.py` — `GET /computer/install` now returns graceful HTTP `200` (`host_agent_online: false`) instead of HTTP `503` when the optional host agent is offline; lowered `GET /decisions` default `limit` `50 → 25`; added `prune_overseer_logs(db, event_days=14, world_days=30)` and `POST /api/v1/overseer/maintenance/prune` (deletes high-volume `overseer_events` / `overseer_world_items` using `seen_at`; **never** modifies tamper-evident `overseer_audit`); removed a duplicate `@router.get("/decisions")` decorator.
  - `src/agentoodle/overseer/brain.py` — wired `prune_overseer_logs(db, 14, 30)` into the existing daily `retention` task inside `attend()`.
  - `src/agentoodle/static/index.html`, `src/agentoodle/static/overseer.js` (`?v=129`), `src/agentoodle/static/overseer.css` (`?v=129`) — collapsed **15 flat wrapped Watch tabs → 5 clean single-row groups** (`Overview`, `Safety`, `Activity`, `Host & World`, `Vault & Audit`) with secondary `#ovSubTabs` pill bar; balanced `3 × 2` KPI grid (`LLM calls saved (1h)`); replaced duplicate `Latest briefing` card with `Together → Briefings` link and duplicate full Sensors table with compact pill summary; added `Prune old logs` button; converted `Decisions` to fast `25`-row searchable expandable cards; deduplicated `Commitments` (`×N` badge); rendered `Playbooks` as structured cards with collapsed raw JSON; collapsed raw `Computer` logs inside `<details>`; added search + `Load 200` pagination to `Audit`; updated sign-in prompts (`above` instead of `top right`); shortened truncated subtitle; fixed `Live events` active button contrast, toolbar wrapping, and non-wrapping timestamps.
  - `tests/test_together.py` — added `test_overseer_log_prune_and_install_status_graceful` verifying `overseer_audit` preservation and HTTP `200` `/computer/install` fallback.
- **Verified:** `node --check overseer.js` passed; `test_overseer_log_prune_and_install_status_graceful` passed (`1 passed`); deployed to all 4 containers (`agentoodle-api`, `agentoodle-worker`, `agentoodle-overseer`, `agentoodle-scheduler`); `API_HEALTH_OK (200)`, `HAS_OV_JS_129=True`, `HAS_OV_CSS_129=True`, `HAS_5_GROUPS=True`, `HAS_SUBTABS=True`, `INSTALL_200=200`, `DECISIONS_25=25`, `PLAYBOOKS=12`, `AUDIT_50=50`, `COMMITMENTS_ME=13`.
- **Visual note:** The built-in `webview_browser` bridge timed out (`OP_TIMEOUT`) during post-deploy visual verification, so live browser screenshots remain unverified for this deploy — hard-refresh `http://localhost:8001/#/overseer` once to inspect visually.

### `2026-12-30` — WOW Launch Pack: Live Team Strip, `Keep this team`, Compounding Receipt & Chat Starters
- **Modified:**
  - `src/agentoodle/receipt.py` — added `_helpers(db, task)` (extracts unique ephemeral specialists from `agent.started` events and marks those already saved in `agents`), `_compounding(db, task, cur_tokens, cur_seconds)` (generic Jaccard similarity `>= 0.50` across latest 60 prior completed runs, computing real `run_number`, `speedup`, and `token_saved_pct` — zero fabricated savings), and `keep_team(db, task)` (idempotently promotes ephemeral helpers into persistent `Agent` rows); included `helpers` and `compounding` on `receipt.of()`.
  - `src/agentoodle/api/routes/receipt.py` — added `POST /api/v1/tasks/{task_id}/keep-team` with audit logging (`team.promoted`).
  - `src/agentoodle/static/receipt.js` (`?v=129`), `src/agentoodle/static/receipt.css` (`?v=129`) — rendered the **`⚡ Run #N · X× faster · Y% fewer tokens`** compounding badge (linking to the prior run) and the **`Keep this team (N)`** 1-click promotion button (turns into `✓ Kept ... in Agents` linking to `#/agents`).
  - `src/agentoodle/static/chat.js` (`?v=132`), `src/agentoodle/static/style.css` (`?v=139`), `src/agentoodle/static/index.html` — added the **Live Team Strip** directly inside multi-agent job cards (clickable pills straight to Lineage) and replaced the blank Chat screen with **3 one-click starter cards**.
  - `tests/test_receipt.py` — added `test_compounding_receipt_and_keep_team` (verifying `run_number=2`, `speedup=4.0`, `token_saved_pct=70`, and idempotent `keep-team` promotion).
- **Verified:** `node --check` passed on `receipt.js` and `chat.js`; **`9 passed, 1 warning in 3.63s`** (`tests/test_receipt.py`); deployed to all 4 containers (`agentoodle-api`, `agentoodle-worker`, `agentoodle-overseer`, `agentoodle-scheduler`); `API_HEALTH_OK (200)`, `HAS_RECEIPT_129=True`, `HAS_CHAT_132=True`, `HAS_STYLE_139=True`; live `#DCF357` receipt returned **`DCF357_HELPERS=20`**, `SECONDS=241.7`, `TOKENS=437701`, `COMPOUNDING=False` (first run baseline).

### `2026-12-30` — Outcome Contracts v1 (Deterministic Zero-Check Verifier)
- **Added:**
  - `src/agentoodle/core/contract.py` — pure Python deterministic verifier (`verify_task()`, **zero LLM calls**, zero app-specific hardcoding) checking 5 objective clauses against real execution records: `tool_reliability`, `links_grounded`, `numbers_grounded` (currency, `%`, decimals, comma-grouped, `>= 100`; skips ISO dates, clock times, bare 4-digit years), `files_verified`, and `no_silent_side_effects` (matched against approved `ApprovalRequest` rows). Subjective / no-lookup claims are honestly marked `needs_eyes` — never `proved`.
  - `tests/test_contract.py` — 4 tests verifying all-proved happy path, hallucinated number/link/missing-file gap detection, no-lookup `needs_eyes` honesty, and unapproved vs approved external actions.
- **Modified:**
  - `src/agentoodle/receipt.py` — attached `contract` summary to `receipt.of()` for completed/failed jobs.
  - `src/agentoodle/static/receipt.js` (`?v=130`), `src/agentoodle/static/receipt.css` (`?v=130`), `src/agentoodle/static/index.html` — rendered clickable **`✓ N/N Proved`** / **`⚠ X/Y Proved · Z gap`** / **`◎ X proved · Y needs eyes`** stamp at the top of receipts, expanding directly onto the **Outcome Contract** clause breakdown; updated `[data-rc-open]` binding to wire all toggle triggers.
- **Verified:** `node --check receipt.js` passed; **`13 passed, 1 warning in 6.17s`** (`tests/test_contract.py` + `tests/test_receipt.py`); deployed to all 4 containers (`API_HEALTH_OK (200)`).
- **Live `#DCF357` contract check:** **`VERDICT=gap PROVED=3 GAPS=1 TOTAL=4`** — proved `Steps completed cleanly (3/3)`, `Files verified on disk (1)`, `No silent external actions`, and **caught 10 ungrounded AI-invented figures (`500`, `70%`, `99.9%`, `0.1%`, `$0.10`, `$2.00`…) instead of bluffing green.**

### `2026-12-30` — Observability & Intelligence Console Redesign
- **Modified:**
  - `src/agentoodle/static/overseer.js` (`?v=131`) — rebuilt **`Vault & Audit → Intelligence`** into a structured console: clean header + `Think now` / `Forecast now` buttons, live **EvoMind Cognitive Foundation bridge bar** (`/api/v1/evomind/status`: Assurance verdict, `pgvector`, active assertions, CDM patches, outcomes, rules, open conflicts, link to `#/memory`), **5-tile KPI strip**, **2-column responsive card grid** (Left: Actionable & Planning — *Needs Review*, *Contradictions* side-by-side comparison boxes, *What-If Simulator*, *Plans Over Days*; Right: Reasoning & World Learning — *Forecasts & Calibration*, *Causes Inferred*, *News Linked to You*, *Task Learning & Guides*), and collapsible *Perception Sources* drawer. Updated **`Overview`** (removed duplicate `State`/`Autonomy` tiles, synced sensor counts against full `/sensors`, added 4 quick-jump cards, semantic service health pills), **`Understanding`** (renamed internal `Intelligence` heading to `Cognitive dimensions`), **`Fleet & trust`** (merged duplicate `Status`/`State` columns, capped inline `Jobs` to 3 chips with `+N more`), **`Commitments`** (`white-space: nowrap` on `For` column), **`Playbooks`** (2-column grid surfacing `title`, `guidance`, and `allowed_actions`), **`Audit`** (explained `rows_checked` vs latest `seq`, stripped trailing empty colons on `target`), and compact `.is-locked` panel toggle when signed out as owner.
  - `src/agentoodle/static/overseer.css` (`?v=131`) — fixed broken `.ov-item` `display: flex` collision bug (now block layout with dedicated `.ov-item-head`, `.ov-item-meta`, `.ov-item-actions`, `.ov-compare-pair`), added theme-aware dashboard classes (`.ov-intel-head`, `.ov-bridge-bar`, `.ov-kpi-strip`, `.ov-intel-grid`, `.ov-section-card`, `.ov-pb-grid`, `.ov-jumps`, `.ov-table-wrap`, `.ov-nowrap`, `.ov-panel.is-locked`), and bounded `.ov-job-list`/`.ov-job-chip` grid/flex truncation so long prompts never overflow into adjacent columns.
  - `src/agentoodle/static/app.js` (`?v=134`) — fixed `named()` regex doubling `"Agentoodle Overseer"` → `"Agentoodle Agentoodle"` and updated legacy Constitution path hint to `Observability → Safety → Constitution → Sign`.
  - `src/agentoodle/static/index.html` — renamed Watch page header to `Observability` with concise non-truncating subtitle (`Safety, decisions, fleet, sensors, intelligence, vault, and audit.`) and bumped cache-busters (`overseer.css?v=131`, `overseer.js?v=131`, `app.js?v=134`).
- **Bugs caught & fixed:** Browser verification caught long job chips overflowing horizontally in **Activity → Fleet & trust** into the `✓ / ✗ / Violations` column and minor subtitle truncation at desktop width; fixed in `overseer.css?v=131` and `index.html`, redeployed, and re-verified clean (`overlaps: false`).
- **Verified:** `node --check overseer.js` & `app.js` exit `0`; CSS braces balanced (`227/227`); `agentoodle-app:latest` overlay built & `agentoodle-api` healthy; live browser verified **8/8 PASS** (`Metrics #/overview`, `Overview`, `Playbooks`, `Constitution`, `Fleet & trust`, `Commitments`, `Audit`, compact signed-out `Intelligence`), **`0` JS console errors, `0` HTTP errors**.

### `2026-12-30` — Registered Cloudflare Workers AI Provider (`CLOUD_FARE_API`)
- **Added (Live Model Registry `platform_settings["model_registry"]`):**
  - Provider `cloudflare` (`Cloudflare Workers AI`), adapter `openai`, base URL `https://api.cloudflare.com/client/v4/accounts/cf5c0b4b3700f153211a3d42bb7c5462/ai/v1`, `api_key_env: "CLOUD_FARE_API"` (verified loaded in all 6 running containers — key never printed).
  - Registered `@cf/deepseek-ai/deepseek-v4.1-flash-1017` (ready for Workers Paid) plus verified Free-tier models: `@cf/qwen/qwen3.8-27b` (`262K`, reasoning/tools/vision), `@cf/google/gemma-4-26b-a4b-it` (`256K`, reasoning/tools/vision), `@cf/zai-org/glm-4.7-flash` (`131K`, reasoning/tools), `@cf/meta/llama-4-scout-17b-16e-instruct` (`131K`, tools/vision), and `@cf/qwen/qwen3-embedding-0.6b` (`8K`, embedding).
- **Important Check:** Both Cloudflare's OpenAI-compatible `/ai/v1/chat/completions` and REST `/ai/run/@cf/deepseek-ai/deepseek-v4.1-flash-1017` return **`HTTP 403` (code `5035`: `not available on the Workers Free plan`, `require_workers_paid: true`, aliased to `deepseek-v4.1-flash-1214`)**. Kept active roles on working `nvidia` models instead of breaking every request.
- **Verified:** Agentoodle `/api/v1/settings/registry/test` succeeded on `@cf/qwen/qwen3.8-27b` (`ok: true`, `latency_ms: 1807`, `routed_to: cloudflare`) and confirmed tool calling (`tool_calls=1`) across `qwen3.8-27b`, `gemma-4-26b-a4b-it`, `glm-4.7-flash`, and `llama-4-scout-17b-16e-instruct`.

### `2026-12-30` — Activated Cloudflare Qwen + Gemma Role Split & Fixed `/ai/models/search` Fallback
- **Role Assignments (`platform_settings["model_registry"]`):**
  - `main`, `plan`, `coding`, `critic` → `cloudflare` / `@cf/qwen/qwen3.8-27b`
  - `decision`, `vision` → `cloudflare` / `@cf/google/gemma-4-26b-a4b-it`
  - `embedding` → `nvidia` / `nvidia/nemotron-3.5-embed-1b` (kept pinned so existing `pgvector` dimensions remain intact)
- **Modified:**
  - `src/agentoodle/llm/llamacpp.py` (`list_models`, `to_openai`) — added Cloudflare Workers AI fallback (`GET /ai/v1/models` returning `404`/`405` → `GET /ai/models/search?per_page=100`, parsing `result[].name`); added `api.cloudflare.com` to `strict_openai` (skips `chat_template_kwargs`, caps `max_tokens <= 65536`) and added a `max(512, int(ctx * 0.02))` tokenizer safety buffer on `cap` so `prompt_tokens + max_tokens` never overshoots `ctx` (fixed `@cf/google/gemma-4-26b-a4b-it` `HTTP 400: 256003 > 256000`).
  - `src/agentoodle/llm/window.py` (`_reads`) — added `api.cloudflare.com` to `strict_openai`.
  - `src/agentoodle/api/routes/model_registry.py` (`provider_models`) — matching `/ai/models/search?per_page=100` fallback so **Load provider's models** works in the Models UI.
- **Verified:** All 6 containers recreated on `agentoodle-app:latest`; `GET /api/v1/ollama/status` returned `{"connected": true, "backend": "cloudflare", "configured_model": "@cf/qwen/qwen3.8-27b", "model_available": true}`; `GET /api/v1/settings/registry/providers/cloudflare/models` returned `53` models; live `/api/v1/settings/registry/test` passed:
  - `cloudflare/@cf/qwen/qwen3.8-27b` (`chat`): `ok: true`, `"OK"`, `1761 ms`
  - `cloudflare/@cf/google/gemma-4-26b-a4b-it` (`chat`): `ok: true`, `"OK"`, `4808 ms`
  - `cloudflare/@cf/google/gemma-4-26b-a4b-it` (`vision`): `ok: true`, `"Red"`, `4669 ms`
  - `nvidia/nvidia/nemotron-3.5-embed-1b` (`embedding`): currently returning upstream NVIDIA error `DEGRADED function cannot be invoked` (kept pinned to preserve `pgvector` dimensions).

### `2026-12-30` — Browser-First (CDP/Playwright) Routing & Lean `get_window_state` Defaults
- **Root Cause Diagnosed (Blinkit trace `e03b8795`):**
  - Cloudflare was **2×–6× faster** than NVIDIA (`qwen3.8-27b` `worker` avg `9.3s`, `uvicorn` `1.8s` vs NVIDIA `18.7s` / `62.0s`); the `36s` stall in that run was container restart (`task.handed_back`).
  - `open_app()` emitted `"Do NOT also call browser_navigate for the same URL"`, forcing the model onto `get_window_state(include_screenshot=true, max_elements=2500, tree_format="both", ruler=true)` (~19K–20K input tokens per step and OCR errors).
- **Modified:**
  - `src/agentoodle/web/browser_controller.py` — `BrowserController` now defaults `cdp_url` to `cdp_browser.cdp_base_url()` (`http://127.0.0.1:9222` or `AGENTOODLE_CDP_URL`) so it auto-attaches over CDP whenever Edge/Chrome exposes a debugging port (otherwise uses persistent Edge/Chrome profile across Windows/macOS/Linux).
  - `src/agentoodle/mcp_servers/local_files.py` — replaced the `"Do NOT also call browser_navigate"` note in `open_app()` with guidance directing data/interaction tasks to `browser` tools (`browser_navigate`, `browser_snapshot`, `browser_click`, `browser_type` — Playwright/CDP exact DOM) or `screen_act(action="read_text")`.
  - `src/agentoodle/mcp_servers/omni_desktop.py` — changed `get_window_state` defaults from `include_screenshot=True, max_elements=2500, tree_format="both"` → `include_screenshot=False, max_elements=400, max_image_dimension=1280, tree_format="markdown", ruler=False`.
  - `src/agentoodle/core/loop.py` — updated `HOW` rules (Browser-First Playwright/CDP for web tasks; screenshot-free `window_state` by default for desktop) and updated `screen_act(action="window_state")` defaults (`include_screenshot=False`, `ruler=False`, `max_elements=400/1200`, `tree_format="markdown"/"both"`).
  - `src/agentoodle/core/tools.py` — aligned `SCREEN_ACT` description/schema and added optional `max_elements` & `tree_format` params.
  - `src/agentoodle/tools/ten.py` — updated `browser` tool description to explicitly direct Playwright/CDP-first for web data/interaction/logged-in pages.
- **Added:** `tests/test_browser_first_and_lean_state.py` — contract tests verifying CDP auto-attach default, `open_app` note, lean `get_window_state` defaults, and `HOW`/`SCREEN_ACT`/`ten.TEN["browser"]` rules.
- **Verified:** `py_compile` passed on all 6 files; **`16 passed in 4.59s`** (`test_browser_first_and_lean_state.py`, `test_antigravity_pillars.py`, `test_production_contracts.py`); overlay built and all 6 containers recreating on `agentoodle-app:latest`.

### `2026-12-30` — Google Gemini + NVIDIA Role Split & Fail-Fast Daily-Quota Detection (`4006`)
- **Root Cause:** Cloudflare Workers Free quota (`10,000` Neurons/day) hit `HTTP 429 code 4006` (*"you have used up your daily free allocation of 10,000 neurons"*). `ollama.py` treated every `HTTP 429` as transient `model.busy` and retried for `240s` as `"overloaded"`.
- **Role Assignments (`platform_settings["model_registry"]`):**
  - `main`, `coding`, `vision` → `google` / `models/gemini-3-flash-preview` (`1.59–1.93s` live verified; NVIDIA vision timed out)
  - `decision` → `google` / `models/gemini-3.5-flash-lite` (`2.20s` live verified)
  - `plan`, `critic` → `nvidia` / `nvidia/nemotron-3-ultra-550b-a55b` (`1.53s` live verified; isolates background reasoning from Gemini RPM)
  - `embedding` → `nvidia` / `nvidia/nemotron-3.5-embed-1b` (pinned to preserve `pgvector` dimensions)
- **Modified:** `src/agentoodle/llm/ollama.py` — added `_is_hard_quota_exhausted(status_code, body_text)` detecting Cloudflare `code 4006`, `"daily free allocation"`, `"used up your daily"`, `"insufficient_quota"`, and `"exceeded your current quota"`; raises `OllamaError("Daily quota reached...")` immediately instead of looping `240s` as `model.busy`.
- **Added:** `tests/test_daily_quota_failfast.py` — verifies Cloudflare `4006` & `insufficient_quota` fail fast while transient `429`/`503` still retry (`2 passed in 0.70s`).

### `2026-12-30` — Cut Static Prompt & Tool Schema Bloat by `~5,450` Tokens/Step
- **Root Cause Measured (`agentoodle-worker` live catalog = `241` tools):**
  - `many.room()` scaled linearly with the full `1M` context window (`367K` chars), so `apps` (`133` ClickUp/Gmail/Telegram tools) **never** entered lazy search mode — dumping **`15,857` chars (`~3,964` tok)** on every single turn even for unrelated tasks.
  - Verbose prose inside `loop.HOW`, `SCREEN_ACT`, `SCHEDULE`, `CODE`, and `HELPERS` added another `~3K` static tokens/step.
- **Modified:**
  - `src/agentoodle/tools/many.py` — added `MAX_ROOM = 4_000` (`~1K` tok cap per group) so large groups like `apps` automatically switch to `many.Many.find()` search mode (`15,857 → 1,041` chars, **`-93.4%`**).
  - `src/agentoodle/core/tools.py` — tightened `SCREEN_ACT` (`4,414 → 3,225`), `SCHEDULE` (`3,870 → 1,576`), `CODE` (`2,135 → 1,562`), and `HELPERS` (`1,369 → 759`) keeping every op, parameter, and contract intact.
  - `src/agentoodle/core/loop.py` — tightened `HOW` (`4,947 → 2,639` chars, **`-47%`**) keeping every grounding, safety, Playwright/CDP, `read_text`, `show`, `plotly`, and GFM table rule verbatim.
- **Measured Before → After (`agentoodle-worker` live):**
  - `apps`: `15,857` → `1,041` chars (`-93.4%`)
  - Total `_shown` tools (`20`): `52,875` (`~13,218` tok) → `33,393` (`~8,348` tok)
  - `loop.HOW`: `4,947` (`~1,236` tok) → `2,639` (`~659` tok)
  - **Net savings: `~5,450` tokens/step** with zero feature loss (`searched groups: ['apps']` live confirmed).
- **Verified:** **`50/50` passed** (`test_many_tools`, `test_ten_tools`, `test_browser_first_and_lean_state`, `test_antigravity_pillars`, `test_desktop_speed_and_accuracy`, `test_living_table`, `test_daily_quota_failfast`, `test_production_contracts`); Cloudflare `4006` fail-fast verified live (`1.15s`, clear `"Daily quota reached"` message); all 6 containers healthy/running on `agentoodle-app:latest`.

### `2026-12-30` — Prevent Two Browser Windows & Don't Fail-Fast on Gemini Per-Minute 429s
- **Root Cause (Blinkit trace `4b8dd213`):**
  - Model called `open_app("Microsoft Edge", "https://blinkit.com/order")` (real logged-in Edge) **and** then `browser_navigate("https://blinkit.com/order")` (second blank Playwright Edge window showing `Select Location`).
  - Also caught Gemini's transient per-minute `429` (`exceeded your current quota ... PerMinute`) being treated as hard daily exhaustion.
- **Modified:**
  - `src/agentoodle/mcp_servers/local_files.py` — `open_app()` explicitly warns not to also call `browser_navigate` for the same URL (use `screen_act(action="read_text")` on that logged-in tab).
  - `src/agentoodle/core/loop.py` — `HOW` rule instructs picking **ONE** browser path per site (never both `open_app` + `browser_navigate`).
  - `src/agentoodle/llm/ollama.py` — narrowed `_is_hard_quota_exhausted()` so `PerMinute` / transient rate limits still retry normally, while Cloudflare `4006` / `PerDay` / `insufficient_quota` fail fast.
  - Updated `tests/test_browser_first_and_lean_state.py` & `tests/test_daily_quota_failfast.py`.

### `2026-12-30` — Official Playwright MCP `--extension` Mode, `browser="edge"` Fix & Composite `browser_run`
- **Modified:**
  - `src/agentoodle/desktop_host.py` — added `browser_extension_mode()` (`DESKTOP_HOST_BROWSER_EXTENSION=true` or `PLAYWRIGHT_MCP_EXTENSION_TOKEN` set): runs official `npx -y @playwright/mcp@latest --extension` (no `--isolated`, no `--headless`, no debugging port `9222`) to attach straight to the user's real logged-in Edge/Chrome tabs; added `browser_mode` (`"extension"` / `"isolated"`) to `status()`.
  - `src/agentoodle/tools/ten.py` — added `mcp__computer_files__browser_run` to `browser` group; when extension mode is enabled, surfaces official `mcp__playwright__*` tools while keeping composite `browser_run` (hiding duplicate single-step `BrowserController` tools).
  - `src/agentoodle/web/browser_controller.py` — added composite `run_steps(steps, browser_hint, max_chars)` executing up to 20 DOM ops (`goto`, `fill`/`type`, `click`, `press`, `scroll`, `wait`, `snapshot`, `extract_text`) in ONE tool call, stopping cleanly on errors/blocks.
  - `src/agentoodle/mcp_servers/local_files.py` — added `browser: str = ""` to `browser_navigate(url, browser="")` (fixes fallback to Windows default `BraveHTML` when `"edge"` is requested!) and exposed `browser_run(steps, browser="", max_chars=8000)`.
  - `src/agentoodle/plugins/catalog.py` & `.env.example` — updated `playwright` entry to `--extension` and documented optional `DESKTOP_HOST_BROWSER_EXTENSION` & `PLAYWRIGHT_MCP_EXTENSION_TOKEN`.
  - `src/agentoodle/core/loop.py` — updated `HOW` to pass `browser="edge"` (or requested browser), prefer composite `browser_run`, and avoid `browser_take_screenshot` unless visually verifying layout.
- **Added:** `tests/test_playwright_extension_and_composite.py` — verifies extension mode flag switching, `ten.groups()` routing, composite `run_steps()` execution, and `browser_navigate`/`browser_run` contracts.
- **Verified:** `py_compile` passed on all 6 files; **`26 passed, 1 warning in 13.76s`** (`test_playwright_extension_and_composite`, `test_browser_first_and_lean_state`, `test_ten_tools`, `test_many_tools`, `test_daily_quota_failfast`); deployed to all 6 containers and restarted Windows `desktop_host` (`8765`).
- **Live Chat UI Run (`83006070` — `"Open blinkit in edge browser and click on account"`):**
  - **Browser DOM speed confirmed blazing fast:** `browser_snapshot` **`100–140 ms`**, `browser_click` **`210 ms`** (~`0.57s` total browser interaction!).
  - **Two bugs caught & fixed in `src/agentoodle/web/browser_controller.py`:**
    1. `msedge.exe` hit a `downgrade_utils.cc` / `ShaderCache` `Access is denied` (`exitCode=33`) on `BrowserProfiles\chromium-msedge`, and `"cannot find the path specified"` in that error falsely triggered fallback to bundled Chromium (`channel: null`). Fixed `missing_browser` check so profile lock/downgrade errors never silently swap Edge for bundled Chromium.
    2. Added `press_key` → `press`, `wait_for` → `wait`, and `time` → `seconds` aliases in `run_steps()`.
  - **Verified:** `8 passed in 2.30s` (`test_playwright_extension_and_composite`, `test_browser_first_and_lean_state`).

### `2026-12-30` — Default `@playwright/cli` Browser Engine & Full Legacy CDP Removal
- **Deleted:**
  - `src/agentoodle/web/cdp_browser.py` — removed legacy custom WebSocket CDP client & port `9222` helpers.
  - `tests/test_cdp_browser_fastpath.py` — removed legacy CDP test suite.
- **Added:**
  - `src/agentoodle/web/pw_cli.py` — default cross-OS (`win32`/`darwin`/`linux`) async adapter for official Microsoft `@playwright/cli@latest` (`0.1.27`):
    - Extension mode (`DESKTOP_HOST_BROWSER_EXTENSION=true` or `PLAYWRIGHT_MCP_EXTENSION_TOKEN`): verifies `extensionInstalled` via `playwright-cli list --all --json` and attaches straight to the user's real logged-in Edge/Chrome tabs via `playwright-cli -s=<session> attach --extension=<channel> --session-color=blue`. Refuses silent fallback to Brave or bundled Chromium with an exact actionable error naming the browser/profiles checked.
    - Isolated mode: opens persistent sessions via `playwright-cli -s=<session> open [url] --browser=<channel> --persistent`.
    - Supports `goto`, `snapshot` (partial `target` + `--depth`), `find` (targeted snapshot search saving tokens), `click`, `fill`/`type`, `press`, `scroll`, `eval_js`, and composite `run_steps()` (up to 20 ops in ONE tool call), plus anti-retry-loop block detection.
  - `tests/test_playwright_cli_default.py` — covers command building, channel resolution, missing-extension refusal, `--extension=msedge` attach, composite `find`+`eval`, isolated mode, and zero legacy CDP references.
- **Modified:**
  - `src/agentoodle/mcp_servers/local_files.py` — routes `browser_navigate`, `browser_run`, `browser_snapshot`, `browser_click`, and `browser_type` through `pw_cli` by default (falling back to `BrowserController` only if `@playwright/cli` is not installed); added `browser_find` and `browser_eval`.
  - `src/agentoodle/tools/ten.py` — unified `browser` tool surface: defaults to `@playwright/cli` (`computer_files__browser_*` including `browser_find`, `browser_eval`, `browser_run`), hiding duplicate `mcp__playwright__*` tools unless `AGENTOODLE_BROWSER_BACKEND=mcp`.
  - `src/agentoodle/desktop_host.py` — `browser_extension_mode()` now reads `.env` fallback too; `status()` reports `browser_mode` and `browser_cli`; removed legacy `9222` comment.
  - `src/agentoodle/web/browser_controller.py` & `src/agentoodle/orchestration/desktop_loop.py` — removed all `cdp_browser`, `cdp_url`, `cdp_fallback`, `connect_over_cdp`, and `9222` references; inlined pure stdlib URL/host/binary helpers.
  - `src/agentoodle/core/loop.py` — updated `HOW` to teach `@playwright/cli` default (`browser_run`, `browser_find`, `browser_snapshot`, `browser_click`, `browser_type`, `browser_eval`).
  - `scripts/desktop-host.ps1` & `scripts/desktop-host.sh` — cross-OS parity forwarding `DESKTOP_HOST_BROWSER_EXTENSION`, `PLAYWRIGHT_MCP_EXTENSION_TOKEN`, and `AGENTOODLE_BROWSER_BACKEND` (default `cli`), with install hint if `playwright-cli` is missing.
  - Updated `tests/test_browser_controller.py`, `tests/test_browser_first_and_lean_state.py`, and `tests/test_playwright_extension_and_composite.py`.
- **Verified:** **`63 passed, 1 warning in 15.22s`** across all browser & core test suites; zero remaining `cdp_browser|connect_over_cdp|cdp_fallback|9222` references in `src/`; installed `@playwright/cli@latest` (`0.1.27`) globally on Windows.

### `2026-12-30` — Full Removal of Legacy Browser Automation & New Dedicated AI Browser (Google Chrome Stable + Async Playwright + MCP)
- **Removed End-to-End (web fetch & crawling untouched):**
  - Deleted `src/agentoodle/web/browser_controller.py`, `src/agentoodle/web/pw_cli.py`, `tests/test_browser_controller.py`, `tests/test_browser_first_and_lean_state.py`, `tests/test_playwright_cli_default.py`, and `tests/test_playwright_extension_and_composite.py`.
  - Removed all `browser_*` tools from `src/agentoodle/mcp_servers/local_files.py`, removed `browser_extension_mode`/`browser_params`/`SERVICES["browser"]` (`@playwright/mcp` / `playwright-cli`) from `src/agentoodle/desktop_host.py`, cleaned `scripts/desktop-host.{ps1,sh}`, removed `DESKTOP_HOST_BROWSER_EXTENSION` / `PLAYWRIGHT_MCP_EXTENSION_TOKEN` from `.env` and `.env.example`, and stripped the legacy `playwright` entry from `MCP_SERVERS_JSON` in `.env`.
  - Cleaned `orchestration/desktop_loop.py`, `web/research.py`, `tools/gateway.py`, `tools/ten.py`, `core/loop.py`, `plugins/catalog.py`, and `skills_library/specs/__init__.py`.
- **Added Dedicated Cross-Platform AI Browser (`src/agentoodle/ai_browser/`):**
  - `config.py` — OS-native dedicated persistent Chrome Stable profile paths (Windows `%LOCALAPPDATA%\Agentoodle\AIBrowser\ChromeProfile`, macOS `~/Library/Application Support/Agentoodle/AIBrowser/ChromeProfile`, Linux `${XDG_DATA_HOME:-~/.local/share}/agentoodle/ai-browser/chrome-profile`), download dir, env-var settings, and structured JSON logging.
  - `security.py` — redacts cookie values, auth/cookie/Set-Cookie headers, sensitive `localStorage` keys, and `storage_state` secrets by default; URL scheme guard (`http`/`https`/`about:blank` only); sensitive-action confirmation gate; untrusted-content prompt-injection framing.
  - `telemetry.py` — per-tab bounded network request/response ring buffers (headers redacted) and download registry.
  - `sessions.py` — multi-agent tab ownership registry (`owner_agent_id`), per-tab `asyncio.Lock` write serialization (concurrent reads allowed), and `TabAccessDenied` isolation so agents never mutate or close another agent's tab.
  - `manager.py` — singleton `BrowserManager` owning the **one visible Google Chrome Stable window** via `launch_persistent_context(user_data_dir=..., channel="chrome", headless=False, no_viewport=True)` with cross-OS exclusive lockfile (`msvcrt`/`fcntl`), crash recovery, saved-tab persistence/restore (`tabs.json`), health status, and graceful shutdown (never closed when a task finishes).
  - `operations.py` & `server.py` — FastMCP server (`ai_browser`) exposing all **45 MCP tools** (`browser_*` with `TOOL_ALIASES` mapping all dotted `browser.*` spec names) covering Navigation, Tabs, Interaction, Page Understanding, Visual, Network, Files, Browser State (redacted), and Health.
  - `__main__.py`, `scripts/ai-browser.ps1`, `scripts/ai-browser.sh` — standalone launcher (`--launch`) and stdio MCP entry point.
- **Integrated into Agentoodle:**
  - `src/agentoodle/desktop_host.py` — mounts single-owner AI Browser MCP server at `/ai-browser/mcp` plus lifecycle endpoints `/ai-browser/{status,start,restart,stop}`.
  - `src/agentoodle/integrations/mcp_bridge.py` — connects `ai_browser` via `/ai-browser/mcp/` (Docker host) or `python -m agentoodle.ai_browser` (native install).
  - `src/agentoodle/tools/gateway.py` — injects caller `agent_id` automatically for multi-agent tab ownership.
  - `src/agentoodle/plugins/catalog.py` — updated catalog entry and starter skill to `ai_browser`.
- **Added:** `tests/test_ai_browser.py` — covers 45-tool registration, cross-OS profile paths, secret redaction & guards, multi-agent tab ownership, telemetry & download tracking, profile lockfile, zero legacy remnants, and live visible Google Chrome Stable persistence across restart.
- **Verified (Tests, Rebuild & Live MCP Benchmark):**
  - `tests/test_ai_browser.py` + core tests: **`8/8` AI Browser tests passed (including live visible Chrome Stable persistence of cookies + `localStorage` across full shutdown/restart)**; updated legacy test fixtures (`test_ten_tools.py`, `test_browser_loop.py`, `test_screen_procedure.py`, `test_taint.py`, `test_one_loop.py`) → **`42 passed in 3.59s`**.
  - Clean `docker compose build` + `up -d` across all 6 services (`api`, `worker`, `scheduler`, `overseer`, `gateway`, `guardian`) reloaded cleaned `.env` (`MCP_SERVERS_JSON` without `playwright`); restarted host `desktop_host` serving `/ai-browser/mcp/`.
  - Live `agentoodle-api` `mcp_bridge` check: **`servers: ['ai_browser', 'computer_files', 'cua', 'python', 'terminal']`**, **`45` `ai_browser` tools**, **`0` legacy `playwright` tools**.
  - Live Docker → `desktop_host` → visible **Google Chrome Stable** MCP timing:
    - Cold launch + navigate (`https://example.com`): `3,947 ms`
    - Warm navigate: **`61 ms`** · DOM snapshot: **`15 ms`** (cold `36 ms`) · Visible text: **`13 ms`** (cold `20 ms`) · Title: **`11 ms`** · Health: **`12 ms`** · Screenshot: **`101 ms`**.
  - Live Chat UI run (`#6256BF` on `http://localhost:8001/#/home`): executed strictly `ai_browser` tools (`browser_new_tab`, `browser_get_visible_text`, `browser_get_page_html`) with **`0` tool errors**, **`0` console errors**, **`0` HTTP errors**; each tool call finished inside the same second (`< 1s`!). Total wall time (`2m 1s` / `Thought for 99 s`) was caused purely by **4 upstream NVIDIA `model.busy` overload retries** on `nvidia/nemotron-3-ultra-550b-a55b` (`9:16:00`, `9:16:14`, `9:16:29`, `9:16:45 PM`), not the browser.
- **Wikipedia → India → States Live Chat UI Run (`#B50A3E`) & `_locate_best()` Fix:**
  - **Chat UI (`#B50A3E`):** Extracted all **28/28 Indian states + 8/8 union territories** (`✓ 3/3 Proved`, `✓ Verified Table`, `0` tool/console/HTTP errors) using `ai_browser` (`browser_navigate`: `4.05 s`, `browser_get_dom_snapshot(300)`: `250 ms`) + `web` (`via: "browser"`, `2.30 s` + `3.41 s`). Total tool time **`~10 s`** vs **`~131 s`** LLM + 4 NVIDIA `model.busy` retries (`2m 21s` wall time).
  - **Fixed `src/agentoodle/ai_browser/operations.py` (`_locate_best()`):** prefers visible DOM matches when duplicate hidden nodes exist (e.g., collapsed search boxes / nav links on Wikipedia Vector 2022), while still allowing hidden `<input type="file">` uploads. Verified `8 passed in 7.23s` in `tests/test_ai_browser.py` and restarted `desktop_host`.
  - **Full live interactive multi-page Wikipedia benchmark (13/13 PASS, `6.4 s` total incl. `3.3 s` sleeps = `~3.1 s` real work):**
    - `new_tab(Main_Page)` `1,203 ms` → `click(Search)` `102 ms` → `fill("India")` **`37 ms`** → `press_key(Enter)` **`647 ms`** → landed on `/wiki/India` (`12 ms`) → `scroll` **`125 ms`** → `scroll_into_view(#firstHeading)` **`239 ms`** → `hover` **`186 ms`** → `screenshot_element` **`104 ms`** → `click(States and union territories of India)` **`362 ms`** → `get_url` **`11 ms`** → `get_visible_text(39,487 chars)` **`24 ms`** → `close_tab` **`39 ms`**.
    - All read/state/network/tab calls benchmarked live at **`9–61 ms`**.
- **Auto-start `desktop_host` (AI Browser + host tools) with Agentoodle:**
  - Updated `scripts/start.ps1` (Windows) and `scripts/start.sh` (macOS/Linux) so starting Agentoodle automatically checks `http://127.0.0.1:<port>/status` and launches `agentoodle.desktop_host` hidden in the background if not already running (no separate manual step, no duplicate process).

### `2026-12-30` — AI Browser Complete Upgrade (All 5 Spec Gaps Closed: 53 MCP Tools, Human-Like Interaction, Verify/Classify, Batch Runner, Monitor UI)
- **Added:**
  - `src/agentoodle/ai_browser/interaction.py` — smooth eased mouse movement, coordinate click (`click_at`), smooth `drag_and_drop`, visible modal detector, and lazy-load `scroll_to_load` (zero fingerprint spoofing / CAPTCHA bypass).
  - `src/agentoodle/ai_browser/verifier.py` — deterministic before/after `PageState` fingerprinting (`url`/`title`/`dom`/`focus` delta verification) and `classify_failure()` with escalation routing (`DOM → Accessibility → Vision`).
  - `src/agentoodle/ai_browser/audit.py` — bounded per-action `ExecutionAuditLog` tracking `agent_id`, `task_id`, `tab_id`, `method`, `duration_ms`, `ok`, `verified`, `failure_reason`, `recovery_attempts`, active in-flight ops, and avg/p95 latency.
- **Modified:**
  - `src/agentoodle/ai_browser/manager.py` — attached `audit` log, safe `dialog` listener (records all dialogs; auto-dismisses only `alert`/`beforeunload`, never accepts confirms/prompts), and `monitor()` payload.
  - `src/agentoodle/ai_browser/operations.py` & `server.py` — expanded from **45 → 53 MCP tools** (added `stop_loading`, `get_active_tab`, `click_at`, `drag_and_drop`, `scroll_to_load`, `run_steps` batched deterministic sequence runner, `get_storage_metadata`, and `get_browser_status`), wired automatic state verification & audit logging on mutating calls, and human-like `human_like=true` option on `click`.
  - `src/agentoodle/desktop_host.py` — added `/ai-browser/monitor`.
  - `src/agentoodle/api/routes/desktop.py` — added `/api/v1/desktop/ai-browser/monitor` and `POST /api/v1/desktop/ai-browser/{start,restart,stop}`.
  - `src/agentoodle/static/overseer.js` & `index.html` (`?v=132`) — added **AI Browser** monitoring tab under **Observability → Host & World** showing Chrome status, profile path, open tabs & agent ownership, active ops, succeeded/failed counts, avg/p95 latency, recent failures, execution audit log, and Launch/Restart/Shutdown/Refresh buttons.
  - `src/agentoodle/core/loop.py` — updated `HOW` to prefer batched `browser_run_steps`.
- **Expanded & Verified:** `tests/test_ai_browser.py` **`9 passed in 13.55s`** covering all 53 tools, verifier/failure classification, audit log, batched `browser_run_steps`, new spec tools, **live Chrome IndexedDB + cookie + `localStorage` persistence across restart**, **concurrent multi-agent tab isolation**, and **simulated crash auto-recovery**; `node --check overseer.js` OK.
- **Live Deploy & UI Verification (`7d92667`):**
  - Rebuilt `agentoodle-app:latest`, recreated all 6 containers, restarted `desktop_host`: **`53` `ai_browser` tools · `0` legacy `playwright` tools**.
  - Live single-call batched `browser_run_steps`: **`9/9` steps passed in `6,037 ms`** (`Main_Page` → smooth human-like click Search → fill `"India"` → Enter → click `States and union territories of India` → extract `39,487` chars).
  - Verified **Observability → Host & World → AI Browser** (`http://localhost:8001/#/overseer`) live: status, profile path, KPI cards (`Open tabs: 3`, `Active ops: 0`, `Succeeded / Failed: 9 / 2`, `Avg / p95 latency`, `Restarts: 0`), open tabs table with owner agent (`shared`, `batch_demo`, `batch_demo2`), `Recent failures`, `Recent execution log`, `Refresh`/`Restart`/`Shutdown` buttons, **`0` console errors**, **`0` HTTP errors**.
- **Reference-Counted Multi-Job Auto-Close:**
  - `src/agentoodle/ai_browser/manager.py` — added `acquire_job(job_id)` / `release_job(job_id, close_when_idle=True)` tracking `_active_jobs`; closes the finishing job's owned tabs, keeps Chrome open while any other job still holds a lease, and gracefully shuts down Chrome (preserving cookies/`localStorage`/IndexedDB) **only after the last job completes**.
  - `src/agentoodle/ai_browser/sessions.py` — fixed `register()` race where `context.on("page")` pre-registered new tabs as `"shared"`, preventing `owner_agent_id` upgrade to the calling job.
  - `src/agentoodle/desktop_host.py` & `src/agentoodle/core/loop.py` — exposed `POST /ai-browser/{acquire,release}` and wired automatic lease acquire on first `mcp__ai_browser__*` call + release in `Loop._leave_browser()` (`finally:` block).
  - `src/agentoodle/static/overseer.js` & `index.html` (`?v=133`) — added `Active jobs` KPI and `white-space: nowrap` on `Avg / p95 latency`.
  - **Verified:** `tests/test_ai_browser.py` **`9 passed in 10.51s`** (including live Chrome `job_A` + `job_B` concurrent tab isolation, keeping Chrome open when `job_A` exits, auto-closing Chrome when `job_B` exits, and full IndexedDB/cookie/`localStorage` persistence on restart).
- **Root-Cause Fix: Stop `open blinkit.com` From Falling Back to Brave:**
  - `src/agentoodle/fsguard.py` — `browser_run_steps` matched the generic substring regex `run`, triggering `WAITS` ("Not run yet — waits until the person has said yes"), causing the model to fall back to `open_app("https://blinkit.com")` → Windows `os.startfile` → **Brave**. Exempted `mcp__ai_browser__` (keeping `browser_upload_file` / `browser_download_file` gated; sensitive clicks already gated inside `operations.py`).
  - `src/agentoodle/desktop_host.py` & `src/agentoodle/mcp_servers/local_files.py` — added `POST /ai-browser/open` and routed all web URLs in `open_app()` directly to the single-owner dedicated AI Browser (Google Chrome Stable), never calling `os.startfile(url)` (so Brave/OS default browser is never launched).
  - Deleted 2 stale cached `known_steps` rows referencing `open_app` / `blinkit` / `brave` / `playwright`.
- **Manual User Handover (Login / Signup / OTP / CAPTCHA / "Keep Open"):**
  - `src/agentoodle/ai_browser/security.py` — added `detect_user_input_needed()` flagging CAPTCHA, password inputs, login/signup/OTP pages.
  - `src/agentoodle/ai_browser/manager.py` — added `handover_to_user(reason, tab_id)` (brings tab to front, marks tab owner `"user"`, sets `_user_hold` preventing auto-close when jobs finish) and `release_user_hold(close_when_idle=True)`.
  - `src/agentoodle/ai_browser/operations.py` & `server.py` — expanded **53 → 55 MCP tools** with `browser_handover_to_user` and `browser_release_user_hold`, and attached `user_input_needed` detection on `navigate()`.
  - `src/agentoodle/desktop_host.py`, `src/agentoodle/api/routes/desktop.py`, `src/agentoodle/static/overseer.js` (`?v=134` in `index.html`) — exposed `POST /ai-browser/{handover,release-hold}` and added the **Handed over to you** banner + **Done — Release & Close** button in **Observability → Host & World → AI Browser**.
  - `src/agentoodle/core/loop.py` — updated `HOW` so the agent immediately calls `browser_handover_to_user` and stops touching the page whenever manual login, signup, OTP, CAPTCHA, or *"keep the browser open"* is needed.
  - **Verified:** `node --check overseer.js` OK; `tests/test_ai_browser.py` **`9 passed in 16.51s`** (incl. live Chrome handover keeping Chrome open after job completion and closing cleanly on release).
- **1-Click `"Done — Agent Take Over"` Mid-Task Pause & Resume:**
  - `src/agentoodle/ai_browser/manager.py`, `operations.py`, `server.py` — added `wait_for_takeover=True` + `asyncio.Event` on `handover_to_user()`; pauses the agent cleanly while Chrome stays in front for login/OTP/CAPTCHA, and resumes **immediately in the same turn** with live URL/title and restored tab ownership when the user clicks Take Over (`release_user_hold(close_when_idle=False)`).
  - `src/agentoodle/desktop_host.py` & `src/agentoodle/api/routes/desktop.py` — added `POST /ai-browser/take-over` (and `/api/v1/desktop/ai-browser/take-over`).
  - `src/agentoodle/static/chat.js` (`?v=134`) & `overseer.js` (`?v=135`) — added inline `#aiBrowserHandoverBar` right above the Chat composer (auto-polls every 2.5 s) with **`Done — Agent Take Over`** + **`Close Browser`** buttons; added **`Done — Agent Take Over`** to Observability → AI Browser too.
  - `src/agentoodle/core/loop.py` — updated `HOW` to use `wait_for_takeover=true` when continuing after login/OTP/CAPTCHA, and `false` for keep-open requests.
  - **Verified:** `node --check chat.js` & `overseer.js` OK; `tests/test_ai_browser.py` **`9 passed in 14.93s`** (incl. live Chrome `wait_for_takeover=True` pausing and resuming immediately on Take Over with Chrome kept open).
- **Zero-Knowledge Password Vault (Enterprise Open-Source Credential Manager for AI Agents):**
  - `src/agentoodle/ai_browser/credential_vault.py` — added local **AES-256-GCM** encrypted credential vault (`~/.agentoodle-desktop-host/vault/credentials.enc`, `vault.key` `0600` perms, optional `AI_BROWSER_VAULT_KEY`), pure-stdlib RFC 6238 `generate_totp()`, CSPRNG `generate_password()`, `mask_username()`, strict HTTPS `domain_matches()` anti-phishing origin-binding, and optional **`BitwardenAdapter`** (`bw` CLI + `BW_SESSION` compatible with Bitwarden / self-hosted Vaultwarden).
  - `src/agentoodle/ai_browser/operations.py` & `server.py` — expanded **55 → 57 MCP tools** with `browser_list_credentials` (redacted metadata only) and `browser_fill_credential` (decrypts strictly host-side, verifies HTTPS origin match, injects username + password + optional TOTP directly into Chrome DOM, returns `secrets_exposed: False` with zero secret values). Intentionally exposes **no** LLM `get_password`, `save_password`, `delete_credential`, or `export_vault` tools.
  - `src/agentoodle/desktop_host.py` & `src/agentoodle/api/routes/desktop.py` — mounted & proxied `/ai-browser/vault/{status,list,save,delete,generate}` (Bearer-token guarded on `desktop_host`; never returns raw passwords or TOTP secrets on GET/list).
  - `docker-compose.yml` — added optional self-hosted open-source **`vaultwarden/server:latest`** service under `profiles: ["vaultwarden"]` bound to `127.0.0.1:${VAULTWARDEN_PORT:-8222}:80`.
  - `src/agentoodle/static/overseer.js` & `index.html` (`?v=136`) — added **Zero-Knowledge Password Vault** card inside **Observability → Host & World → AI Browser** (encryption/backend/Bitwarden status banner, Add Login form with `Generate` & `Save login`, masked saved logins table + Delete).
  - `src/agentoodle/core/loop.py` — updated `HOW` login rule to check `browser_list_credentials` → `browser_fill_credential` before falling back to `browser_handover_to_user`.
  - `tests/test_ai_browser.py` — updated tool count check `55 → 57` and added `test_zero_knowledge_credential_vault_and_origin_binding`.
  - **Verified:** `node --check overseer.js` OK; `pytest -q tests/test_ai_browser.py` **`10 passed in 15.75s`**; `desktop_host` restarted cleanly; cached Docker rebuild + `up -d` for 6 containers healthy; `build_server()` confirmed **`57` MCP tools** with `BAD_LEAK=[]`; live API proxy `/vault/{status,list,generate}` returned `200` (`overseer.js?v=136`); Browser UI check on `http://localhost:8001/#/overseer` (`Host & World → AI Browser`) verified cleanly with **`0` console errors** and **`0` HTTP 4xx/5xx errors**.
- **Production AI Browser & Overseer Reliability Upgrades (Post-Blinkit RCA `d2dcdf6f`):**
  - `src/agentoodle/ai_browser/operations.py` —
    - **Layer 1 (`run_steps`):** Unwraps nested `params`/`args`/`arguments` step dicts while supporting both `op` and `action`; fails fast on empty selectors/targets instead of crashing inside Playwright with `Unexpected token ""`.
    - **Layer 2 (Smart `click` + `ref` handles):** `get_dom_snapshot()` stamps compact `data-ab-ref="eN"` handles on visible interactive elements **and** full-width clickable SPA cards (`cursor: pointer`, `height <= 420`, excluding `body`/`html`), skips redundant single-child pointer wrappers, and omits empty JSON keys to cut snapshot tokens. `_resolve_click_target()` targets `ref` handles directly (~20 ms), lowers primary CSS timeout from `15 s` to `5 s`, auto-escalates to `accessibility_fallback(button|link|tab)` / `text_fallback` (splitting concatenated ARIA strings on `•`/`·`/`|`/`\n`), and returns ranked `candidates` (with `ref` handles, extracting `:has-text(...)` label words and stripping CSS noise) when no element matches.
    - **Layer 3 (`scroll_info`):** Attached `scroll_info` (`at_bottom`, `container_scrollable`, `container_at_bottom`) to `get_dom_snapshot`, `get_accessibility_tree`, and `get_visible_text`, plus `total_found` / `truncated` on snapshots (`max_nodes` default `200`).
  - `src/agentoodle/ai_browser/interaction.py` & `server.py` — added `get_scroll_info()` and upgraded `scroll_to_load()` with **zero site-specific hardcoding**: scrolls both `window` and the largest scrollable inner container, enforces universal automatic stop guards (`reached_bottom` / `content_stabilized` after 2 unchanged rounds, `max_scrolls` default `15`, `max_seconds` default `20 s`), accepts optional caller-supplied hints (`stop_when_regex`, `stop_when_selector`, `target_count` + `item_selector`, `container_selector`), and always reports `stop_reason`, `at_bottom`, and `has_more_possible`.
  - `src/agentoodle/hitl/supervisor.py`, `src/agentoodle/core/gate.py`, `src/agentoodle/core/loop.py` — **Layer 4 (Execution Provenance Ledger):** Added `DONE_STEPS` `ContextVar` and `Job.done_steps` (last 24 compact secret-free completed tool calls) passed through `gate.call()` → `supervisor.judged()` → `supervisor.review()` as `COMPLETED STEPS ALREADY PERFORMED IN THIS JOB`, eliminating false-positive Overseer blocks when Python parses live browser/API output or converts job-saved CSVs to Excel while keeping all risk checks (`installs`, `sends`, `irreversible`, `outsiders`, `secrets`) strictly enforced.
  - `src/agentoodle/core/loop.py` — **Layer 5:** Updated `HOW` web guidance to click using `ref` handles from `browser_get_dom_snapshot`, call `browser_scroll_to_load` whenever `scroll_info.at_bottom` is `false` on list/history/orders/feed pages, and inspect `stop_reason` / `has_more_possible`.
  - `tests/test_ai_browser.py` — added live Chrome assertions for nested `params` in `run_steps`, empty-selector fail-fast, `ref` clicking on full-width `cursor: pointer` SPA `<div>` cards, Tier-3 `candidates`, `scroll_to_load` inner container + caller-supplied `stop_when_regex`, plus `test_supervisor_done_steps_provenance_and_no_site_hardcoding`.
  - **Verified:** `py_compile` OK; `pytest -q tests/test_ai_browser.py` **`11 passed in 14.60s`** (caught and fixed two real issues during live testing: full-width `div` card width filter `> 0.96 * innerWidth` and CSS-noise word extraction in `_find_click_candidates`).
- **Data-Plane Browser Extraction (`data_path`) & Generic Master→Detail Collector (`browser_collect_items`):**
  - `src/agentoodle/ai_browser/config.py` — added `default_workspace_dir()` and `AIBrowserConfig.data_dir` (`<workspace>/_browser_data`, mounted 1:1 between Windows/macOS/Linux host and Docker `/app/workspace` regardless of `AGENTOODLE_OUTPUT_DIR`).
  - `src/agentoodle/ai_browser/operations.py` — added `_write_data_file()` saving complete untruncated UTF-8 JSON directly to `_browser_data/<prefix>_<ts>_<id>.json`:
    - `get_visible_text(save_to_file=True)` and `get_dom_snapshot(save_to_file=True)` now auto-persist full live payloads and return `data_path` (keeping LLM prompts compact while eliminating re-typed inline dicts, dropped rows, and broken CSV quoting).
    - Added generic site-agnostic `collect_items(refs, item_selector, mode="detail"|"summary", max_items=30, max_seconds=60.0, wait_ms=500)` executing list→detail extraction deterministically in **one** Playwright call (handles both full-page navigation via `go_back()` and modals/drawers via `Escape`, safely skips destructive/payment controls via `requires_confirmation()`, writes all records to `data_path`, and returns compact `{ok, count, succeeded, failed, stop_reason, elapsed_ms, data_path, sample}`).
  - `src/agentoodle/ai_browser/server.py` — expanded **57 → 58 MCP tools** with `browser_collect_items` (plus `TOOL_ALIASES["browser.collect_items"]`).
  - `src/agentoodle/core/loop.py` — automatically registers any returned `data_path` under `_browser_data/` or `outputs/` in `self.job.made`, `self.job.born`, and `self.job.done_steps` (platform-verified provenance for Overseer so Python scripts reading `data_path` are never mistaken for hardcoded fake data). Updated `HOW` with one domain-agnostic Data-Plane principle.
  - `tests/test_ai_browser.py` — updated tool count check `57 → 58` and added live Chrome verification for `data_path` UTF-8 persistence plus `browser_collect_items` (`summary` mode + `detail` mode covering both modal/`Escape` and page-navigation/`go_back`).
  - **Verified:** `py_compile` OK; `pytest -q tests/test_ai_browser.py` **`11 passed in 17.35s`**.
- **AI Browser `ref` Aliases, Innermost `:has-text` Resolution & Playwright `.filter(visible=True)` Fix:**
  - `src/agentoodle/ai_browser/server.py` — added optional `ref: str = ""` alias (alongside optional `selector: str = ""`) across all 9 element-targeting MCP tools (`browser_click`, `browser_double_click`, `browser_fill`, `browser_type`, `browser_press_key`, `browser_select_option`, `browser_check`, `browser_uncheck`, `browser_hover`) via `_target(selector, ref)`, fixing MCP schema rejections when models pass `ref="e16"` directly.
  - `src/agentoodle/ai_browser/operations.py` —
    - Replaced all 5 broken `.and_(page.locator("visible=true"))` calls (which returned `0` matches in Playwright Python!) with `.filter(visible=True)` — fixing `_locate_best()`, Tier-2 `accessibility_fallback` / `text_fallback`, `collect_items()` fallback, and innermost matching!
    - Added **innermost (smallest-area) match selection** for `:has-text(...)` CSS selectors matching nested wrappers (`method="dom_innermost"`), so `div:has-text('Account')` clicks the real button instead of a giant outer container.
  - `tests/test_ai_browser.py` — added schema test asserting optional `ref` + non-required `selector` on all 8 interaction tools, plus live Chrome test asserting `div:has-text('ExactMenuLabel')` hits the inner button (`dom_innermost` → `RIGHT_INNER`), never the outer wrapper.
  - **Verified:** `py_compile` OK; `pytest -q tests/test_ai_browser.py` **`11 passed in 18.85s`**.
- **Task-Scoped Browser Progress Ledger, General Anti-Loop Guard & Batch Tool Auto-Discovery:**
  - `src/agentoodle/ai_browser/manager.py` & `operations.py` — added `_visited_by_job` URL ledger (`record_url()` + `clear_job_ledger()` cleaned up on `release_job()`):
    - `navigate()` short-circuits cleanly with `already_on_url: True, skipped_reload: True` when the tab is already at the exact normalized URL (saves redundant reloads).
    - `navigate()` and `click()` (on URL change) return `already_visited_in_task: True` and `already_read_in_task: True` whenever a URL was already opened/read earlier in the same task.
    - `get_visible_text()` and `collect_items()` mark every captured URL as `read=True`.
  - `src/agentoodle/core/loop.py` — added general within-task `Job.call_counts` anti-loop guard (works for **any** task/tool, not just browser): attaches `_loop_warning` whenever the exact same `(tool, args)` call repeats `>= 2` times in one task (excluding benign polls like `notes`, `find_tools`, `result_read`, `browser_scroll`, `browser_get_active_tab`, `browser_get_tabs`).
  - `src/agentoodle/core/tools.py` — `Tools.find()` auto-surfaces `browser_collect_items`, `browser_scroll_to_load`, and `browser_run_steps` on every `group="browser"` lookup so lazy tool loading never hides batch/ETL tools during manual exploration.
  - `tests/test_ai_browser.py` — added live Chrome ledger verification (`already_on_url`, `skipped_reload`, `already_visited_in_task` / `already_read_in_task` after `browser_collect_items`, fresh unvisited `/second`, and `clear_job_ledger`).
  - **Verified:** `py_compile` OK; `pytest -q tests/test_ai_browser.py` **`11 passed in 16.10s`**.
- **Self-Compiling Workflow Graphs ("Think Once, Run as Deterministic Code Forever"):**
  - `src/agentoodle/core/workflow_graph.py` — compiles verified multi-step winning runs into parameterized deterministic workflow graphs persisted in `platform_settings` (`key="compiled_workflow_graphs"`, zero DB migration):
    - Extracts typed parameters (`url`, `domain`, `month`, `year`) via canonical intent keys so parameterized repeats (e.g. swapping `https://example.com` → `https://iana.org`) match **deterministically with 0 LLM calls**.
    - Auto-links cross-step dataflow (`{{s1.tab_id}}`, `{{s2.data_path}}`), strips ephemeral fields (`agent_id`, `confirm_sensitive`), and **never** compiles unsafe/sensitive/credential/handover/destructive steps.
    - Generates deterministic post-condition assertions per step (`ok_true`, `key_exists`, `non_empty`, `status_eq`, `min_count`).
    - Executes natively through the normal tool gate (`execute_graph()`) and isolates drift to **only the single failed step `#k`**, preserving `s1..s_{k-1}` outputs and supporting `patch_step()` to repair only that node (`version++`, `stats.repairs++`).
  - `src/agentoodle/core/loop.py` — wired compiled graph replay/drift-recovery in `Loop._by_heart()` (ahead of single-step `known.by_heart`) and automatic post-verification compile / single-step repair patching in `_afterwards()`. Emits `workflow_graph.compiled`, `workflow_graph.replayed`, `workflow_graph.drifted`, and `workflow_graph.repaired`.
  - `src/agentoodle/api/routes/workflows.py` — exposed `GET /api/v1/workflows/compiled`, `GET /api/v1/workflows/compiled/{graph_id}`, and `DELETE /api/v1/workflows/compiled/{graph_id}` (mounted ahead of `/{wid}`).
  - `tests/test_workflow_graph.py` — added 4 tests covering dataflow compilation/assertions, unsafe-step refusal, 0-LLM parameterized replay + drift isolation, and single-node `patch_step()`.
  - **Verified:** `py_compile` OK; `pytest -q tests/test_workflow_graph.py` **`4 passed in 0.40s`**.
- **Self-Healing Right + Wrong Path Experience Graph, Aliases, `data_schema` & Hard Loop Breaker (Post-`f907960e` RCA):**
  - `src/agentoodle/core/experience_graph.py` — universal directed `(state -> action)` graph persisted in `platform_settings` (`key="experience_graph_v1"`, zero DB migration), scoped across **browser, SQL/data, desktop, Python, and any tool**:
    - Generalizes numeric URL IDs (`/orders/123` → `/orders/<id>`), strips secrets/tokens/ephemeral IDs (`password` → `<redacted>`).
    - Tracks `wins`, `fails`, `consecutive_fails`, `avg_ms`, `last_error`, and a recency-weighted sliding window (`DECAY=0.78`, last `10` outcomes).
    - **Self-healing drift reversal:** previously **RIGHT** edges that hit `consecutive_fails >= 2` (or `score < 0.35`) automatically flip `preferred → avoid` and surface proven backup alternatives; previously **WRONG** edges that succeed again automatically heal back `avoid → recovering → preferred`.
  - `src/agentoodle/ai_browser/server.py` — added `selector_or_ref` alias across all 9 element-targeting tools (`browser_click`, `browser_double_click`, `browser_fill`, `browser_type`, `browser_press_key`, `browser_select_option`, `browser_check`, `browser_uncheck`, `browser_hover`) and `selector` alias on `browser_collect_items`.
  - `src/agentoodle/ai_browser/operations.py` — added exact **`data_schema`** hints alongside every `data_path` (`get_dom_snapshot`, `get_visible_text`, `collect_items`) to eliminate Python `KeyError: 'steps'` / `AttributeError: 'str'` parse guesses.
  - `src/agentoodle/core/loop.py` — upgraded `Job.call_counts` from advisory warning to **hard circuit-breaker on repeat `#3+`** (`ok: False, blocked_by_loop_guard: True` across ANY tool, before invoking the tool); wired `experience_graph.record_outcome()` + `_experience_hint` (with `preferred_alternatives` and `avoid_edges`) on every tool call.
  - `src/agentoodle/core/workflow_graph.py` — records workflow step drift directly into `experience_graph` so drifted "right" edges flip automatically.
  - `src/agentoodle/api/routes/workflows.py` — exposed `GET /api/v1/workflows/experience` for live inspection.
  - `tests/test_experience_graph.py` — added alias checks, right→wrong→heal drift reversal tests, secret-stripping & non-browser scope tests, and quantitative A/B benchmark reproducing `f907960e`.
  - **Verified:** `py_compile` OK; `pytest -q -s tests/test_experience_graph.py tests/test_workflow_graph.py tests/test_ai_browser.py` **`19 passed in 18.46s`**; **`AB_BENCHMARK: failures 5->0 (100% reduction), wasted_calls 7->1 (86% reduction)`**.

### `2026-12-31` — Audit and repair of all entries above
- Every entry was checked and repaired where needed. What was kept, changed and removed, and why: `CONTEXT.md` section 15.35.
- **Removed again:** `core/workflow_graph.py`, `core/experience_graph.py`, `core/recovery.py`, `evomind/fast_path.py`, `evomind/situation.py` and their tests; `completed_with_warnings`; forced charts; word lists and the token limit in autonomous work.
- **Guards (owner: remove the unnecessary ones):** the supervisor asks only for risks, no longer whether a step is a good way; pages open without a yes; the links a page writes short are known; two screen rules that never met anything are gone (`supervisor.py`, `gate.py`, `taint.py`, `gateway.py`).

---

## Template for Future Entries
```markdown
### `YYYY-MM-DD` — <Short Title>
- **Added:** `path/to/file.py` — summary
- **Modified:** `path/to/file.py` — summary
- **Bugs caught & fixed:** ...
- **Verified:** `<X/X>` tests green; Docker rebuild/health status; live check summary
```
