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

---

## Template for Future Entries
```markdown
### `YYYY-MM-DD` — <Short Title>
- **Added:** `path/to/file.py` — summary
- **Modified:** `path/to/file.py` — summary
- **Bugs caught & fixed:** ...
- **Verified:** `<X/X>` tests green; Docker rebuild/health status; live check summary
```
