"""Skill specs, one module per area. Tool names are Agentoodle's real ones (see build.py for the format)."""
C = "mcp__cua__"            # desktop (Agentoodle's own driver, on the host; the name is older)
T = "mcp__terminal__"       # host terminal
PW = "mcp__ai_browser__"    # dedicated AI Browser (Google Chrome Stable + Playwright)
FS = "mcp__filesystem__"    # workspace files
PY = "mcp__python__"        # isolated Python sandbox
CF = "mcp__computer_files__files"   # the person's own folders (allowed folders only)

DESKTOP_LOOK = [f"{C}list_apps", f"{C}list_windows", f"{C}get_window_state"]
DESKTOP_ACT = [f"{C}click", f"{C}type_text", f"{C}press_key", f"{C}hotkey", f"{C}set_value"]
WEB = ["web", "web", "web"]
MEMORY = ["work_memory_search", "work_memory_record", "workspace_query"]
