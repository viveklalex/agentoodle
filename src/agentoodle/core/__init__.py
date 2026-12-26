"""The one-loop core, the only engine (2026-12-26). One agent reads the request, uses general tools, looks at the real result and answers. Chat, jobs, schedules and
helpers all run this same loop (loop.py); every call goes through one gate (gate.py); there is one memory, files the agents write themselves (memory.py).

MODE marks the jobs it runs; "notify" marks a schedule that only reminds.
"""
MODE = "loop"
