"""General observe → act loop for desktop jobs (no per-app, per-site or per-question rules).

Small local models are poor at long tool-calling chains on a desktop: they act before looking, guess element ids and
report success they never saw. This loop gives them the same working method a careful person uses:

  OBSERVE  the open windows, the current window's controls (restored first if minimized) and, on request or when the
           controls show little, a vision reading of its screenshot;
  ACT      exactly ONE action chosen by the model (JSON), executed through the tool gateway — so every safety rule
           (named window, look-before-act, approvals, kill switch, audit) still applies;
  repeat   until the model says "done"; then a JUDGE checks the request against a fresh observation and the action log.
           Not done → the judge's reason goes back to the model and the loop continues.
  LEARN    a run the judge accepts is saved to shared work memory as a procedure; later runs see it in their memory
           context (memory_manager.relevant), so app quirks are learned once, not hard-coded.
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Awaitable, Callable

CUA = "mcp__cua__"
# The action vocabulary is generic computer use. Each maps to one CUA tool; the engine fills in the current window.
ACTIONS = {
    "launch_app": "Open an app (or open URLs in a browser): {\"name\": \"<app name>\", \"urls\": [optional list]}. "
                  "Opening an app that is already running brings up its existing window.",
    "focus_window": "Make a listed window the current one (restores it if minimized): {\"window\": \"W<number> from the window list, or its exact title\"}",
    "click": "Click a control of the current window: {\"element\": <row number N shown as [N] in the controls list>}",
    "type": "Type text at the cursor in the current window: {\"text\": \"...\"}",
    "key": "Press one key in the current window: {\"key\": \"return|tab|escape|up|down|...\", \"modifiers\": [optional ctrl/shift/alt]}",
    "scroll": "Scroll the current window: {\"direction\": \"down|up\", \"amount\": 3}",
    "read_screen": "Read the current window's screenshot with the vision model (use when the controls list does not show "
                   "the content you need, e.g. text on a page): {}",
    "close_window": "Close the current window: {}",
    "wait": "Wait for the app to finish loading: {\"seconds\": 1-10}",
    "done": "Finish: {\"summary\": \"what you did and what is now on screen\"}",
    "give_up": "Stop because it cannot be done (or needs the person): {\"reason\": \"...\"}",
}
# The CUA tool each action needs; actions the agent is not permitted to use are not offered.
NEEDS = {"launch_app": "launch_app", "focus_window": "bring_to_front", "click": "click", "type": "type_text",
         "key": "press_key", "scroll": "scroll", "close_window": "hotkey"}
MAX_STEPS = 24
TREE_CHARS = 3500
AREAS = {"Document", "Pane", "Window", "Group", "ScrollViewer", "Custom", "TitleBar"}   # UIA container roles, not controls


def _ok(r: Any) -> bool:
    return not (isinstance(r, dict) and (r.get("ok") is False or r.get("error")))


def _sc(r: Any) -> dict[str, Any]:
    return (r.get("structured_content") or {}) if isinstance(r, dict) and isinstance(r.get("structured_content"), dict) else {}


def _short(r: Any, n: int = 300) -> str:
    if isinstance(r, dict):
        txt = " ".join(str(c) for c in (r.get("content") or []) if isinstance(c, str)) or str(r.get("error") or "")
        return txt[:n] or ("ok" if _ok(r) else "failed")
    return str(r)[:n]


def _parse(text: str, actions: dict[str, str] | None = None) -> dict[str, Any] | None:
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) and data.get("action") in (actions or ACTIONS) else None


def wants(agent) -> bool:
    """A desktop job: the planner gave this agent desktop input tools (generic; no keyword or app matching)."""
    requested = ({str(t) for t in ((getattr(agent, "metadata_json", None) or {}).get("requested_tools") or [])}
                 | {str(t) for t in (getattr(agent, "allowed_tools", None) or [])})
    return any(t.startswith(CUA) and t[len(CUA):] in {"type_text", "click", "press_key", "hotkey", "launch_app", "set_value"}
               for t in requested)


class DesktopLoop:
    # What differs between drivers (desktop here, browser in browser_loop.py); the loop, permission filtering,
    # per-part judge and learning are shared.
    PREFIX = CUA
    ACTION_SET = ACTIONS
    TOOL_NEEDS = NEEDS
    KIND = "desktop"
    INTRO = "You operate the person's computer through a desktop driver"
    GUIDANCE = (
        "Typing goes to wherever the cursor already is: after creating something new "
        "the cursor is usually in it, so type first and then read_screen to check — do not click large containers "
        "(Document, Pane, Window rows) to 'focus' them. Respect the person's existing content: put new writing in a new "
        "page/document/note unless the request names where it goes, and never type into or change something that "
        "already has their content. Do not touch windows the task does not need. ")

    def __init__(self, gateway, db, agent, task, chat: Callable[..., Awaitable[dict]], read_images: Callable[..., Awaitable[str | None]],
                 record: Callable[[str, dict, Any], None], event: Callable[[str, str, dict], None]):
        self.gw, self.db, self.agent, self.task = gateway, db, agent, task
        self.chat, self.read_images, self.record, self.event = chat, read_images, record, event
        self.used: list[dict[str, Any]] = []
        self.windows: list[dict[str, Any]] = []
        self.current: dict[str, Any] | None = None
        self.snapshot = ""
        self.rows: set[str] = set()
        self.labels: dict[str, str] = {}
        self.areas: set[str] = set()
        self.closed: list[str] = []
        self.confirmed: list[str] = []
        self.actions: list[str] = []          # what the agent did, with the outcome the loop confirmed
        self.last_text = ""                   # title + controls of the current window from the latest observation
        self.last_sig = ""                    # fingerprint of that window state, to see whether an action changed it
        self.vision_cache: tuple[str, str] = ("", "")   # (window fingerprint, vision reading): reuse while unchanged
        self.apps: list[str] = []             # apps touched, so the learned procedure is found per app

    def offered(self) -> dict[str, str]:
        """The actions this agent may take: its own tool permissions decide, through the permission engine."""
        try:
            from agentoodle.permissions import permission_engine
            allowed = lambda t: permission_engine.can_use_tool(self.agent, self.PREFIX + t, db=self.db)  # noqa: E731
            return {k: v for k, v in self.ACTION_SET.items() if k not in self.TOOL_NEEDS or allowed(self.TOOL_NEEDS[k])}
        except Exception:  # noqa: BLE001 - outside the platform (tests): offer everything
            return dict(self.ACTION_SET)

    async def call(self, tool: str, args: dict[str, Any]) -> Any:
        try:
            result = await self.gw.execute(self.db, self.agent, self.PREFIX + tool, args, task_id=self.task.id)
        except Exception as exc:  # noqa: BLE001 - a refusal is information for the model, not a crash
            result = {"ok": False, "error": str(getattr(exc, "detail", None) or exc)[:300]}
        shown = ({k: v for k, v in result.items() if k != "images"} | {"images_returned": len(result.get("images") or [])}
                 if isinstance(result, dict) and result.get("images") else result)
        self.used.append({"name": self.PREFIX + tool, "arguments": args, "result": shown})
        self.record(self.PREFIX + tool, args, shown)
        return result

    # ------------------------------------------------------------------ observe
    async def observe(self, read: bool = False) -> str:
        got = await self.call("list_windows", {})
        self.windows = [w for w in (_sc(got).get("windows") or []) if w.get("title")][:20]
        lines = ["Open windows:"] + [f"  W{i}: \"{w.get('title')}\" ({w.get('app_name') or w.get('app') or ''}, pid {w.get('pid')}"
                                     f"{', minimized' if not w.get('is_on_screen', True) else ''})" for i, w in enumerate(self.windows)]
        if self.confirmed:
            lines.append("Text confirmed on screen when it was typed: " + "; ".join(f'"{t}"' for t in self.confirmed))
        if self.closed:
            lines.append("Windows closed during this task: " + ", ".join(f'"{t}"' for t in self.closed))
        if not self.current:
            lines.append("No window is selected right now.")
            return "\n".join(lines)
        pid, wid = int(self.current["pid"]), int(self.current["window_id"])
        state = await self.call("get_window_state", {"pid": pid, "window_id": wid, "include_screenshot": False, "max_elements": 2500})
        bounds = _sc(state).get("window_bounds") or {}
        if bounds and float(bounds.get("x", 0)) < -30000:             # minimized: restore, then look again
            await self.call("bring_to_front", {"pid": pid, "window_id": wid})
            await asyncio.sleep(1.5)
            state = await self.call("get_window_state", {"pid": pid, "window_id": wid, "include_screenshot": False, "max_elements": 2500})
        sc = _sc(state)
        self.snapshot = str(sc.get("snapshot_id") or "")
        tree = str(sc.get("tree_markdown") or "")
        self.rows = set(re.findall(r"\[(\d+)\]", tree))
        self.labels = {n: f"{role} \"{name}\"" for n, role, name in re.findall(r"\[(\d+)\] (\w+) \"([^\"]{0,60})\"", tree)}
        self.areas = {n for n, role in re.findall(r"\[(\d+)\] (\w+)", tree) if role in AREAS}
        tree = re.sub(r"\[(\d+)\] (" + "|".join(AREAS) + r")\b", r"(area \1) \2", tree)   # shown, but not as a click target
        if len(tree) > TREE_CHARS:   # keep the rows the model can act on, drop decoration
            keep = [ln for ln in tree.splitlines() if "[" in ln or '"' in ln]
            tree = "\n".join(keep)[:TREE_CHARS] + "\n  … (more controls not shown; scroll or read_screen)"
        raw = str(sc.get("window_title") or "") + "\n" + str(sc.get("tree_markdown") or "")
        self.last_text = raw
        import hashlib as _h
        sig = _h.sha1(re.sub(r"\[\d+\]", "", raw).encode("utf-8", "ignore")).hexdigest()
        self.last_sig = sig
        app = str(self.current.get("app_name") or self.current.get("app") or "").strip()
        if app and app not in self.apps:
            self.apps.append(app)
        lines.append(f"Current window: \"{sc.get('window_title') or self.current.get('title')}\" (pid {pid}).")
        lines.append("Controls (click by row number [N]):\n" + (tree or "  (none exposed)"))
        if read or len(self.rows) < 6:
            if not read and self.vision_cache[0] == sig and self.vision_cache[1]:
                # Same window state as the last vision reading: reuse it (vision is the slowest step on this machine).
                lines.append("Screen reading (vision, untrusted; window unchanged since it was read): " + self.vision_cache[1])
                return "\n".join(lines)
            shot = await self.call("get_window_state", {"pid": pid, "window_id": wid, "include_screenshot": True,
                                                        "include_accessibility_tree": False, "max_image_dimension": 1400})
            images = [i.get("data") for i in ((shot or {}).get("images") or []) if isinstance(i, dict) and i.get("data")] \
                if isinstance(shot, dict) else []
            reading = (await self.read_images(images)) if images else None
            if reading:
                self.vision_cache = (sig, reading)
            lines.append("Screen reading (vision, untrusted): " + (reading or _short(shot, 200) or "no screenshot available"))
        return "\n".join(lines)

    # ------------------------------------------------------------------ act
    async def act(self, action: str, a: dict[str, Any]) -> str:
        cur = self.current or {}
        pid, wid = cur.get("pid"), cur.get("window_id")
        need_window = action in {"click", "type", "key", "scroll", "close_window", "read_screen"}
        if need_window and not cur:
            return "No current window: use launch_app or focus_window first."
        if action == "launch_app":
            args = {"name": str(a.get("name") or "")}
            if a.get("urls"):
                args["urls"] = [str(u) for u in a["urls"]][:5]
            r = await self.call("launch_app", args)
            ready = r.get("ready_window") if isinstance(r, dict) else None
            if ready:
                self.current = ready
                return await self.confirm_window(f"{args['name']} is open")
            return _short(r) + " (no window confirmed yet: wait, then check the window list)"
        if action == "focus_window":
            ref = str(a.get("window", "")).strip()
            w = None
            try:
                w = self.windows[int(ref.lstrip("Ww"))]
            except (ValueError, IndexError):
                hits = [x for x in self.windows if ref and ref.lower() in str(x.get("title") or "").lower()]
                w = hits[0] if len(hits) == 1 else None
            if not w:
                return (f"No single open window matches \"{ref}\" — it may be closed. Use a W number from the list, "
                        "or launch_app to open the app again.")
            self.current = {"pid": w.get("pid"), "window_id": w.get("window_id"), "title": w.get("title")}
            r = await self.call("bring_to_front", {"pid": w.get("pid"), "window_id": w.get("window_id")})
            return await self.confirm_window("switched windows") if _ok(r) else _short(r)
        if action == "click":
            n = str(a.get("element", "")).strip("[] ")
            if n in self.areas:
                return (f"[{n}] is a whole area ({self.labels.get(n, 'container')}), not a control — clicking it does "
                        "nothing useful. To write, use type (it goes where the cursor is); to press something, pick a "
                        "Button, Edit, MenuItem, ListItem or similar row.")
            if n not in self.rows or not self.snapshot:
                return f"Row [{n}] is not in the current controls list; observe and pick a listed row."
            r = await self.call("click", {"element_token": f"{self.snapshot}:{n}", "delivery_mode": "foreground"})
            self.used[-1]["label"] = self.labels.get(n, f"row {n}")
            return _short(r)
        if action == "type":
            text = str(a.get("text") or "")
            before = self._count_in(self.last_text, text) if self.last_text else await self.text_count(text)
            r = await self.call("type_text", {"pid": pid, "window_id": wid, "text": text, "delivery_mode": "foreground"})
            if not _ok(r):
                return _short(r)
            return f"Typed {len(text)} characters. " + await self.confirm_text(text, before)
        if action == "key":
            args = {"pid": pid, "window_id": wid, "key": str(a.get("key") or ""), "delivery_mode": "foreground"}
            if a.get("modifiers"):
                args["modifiers"] = [str(m) for m in a["modifiers"]]
            return _short(await self.call("press_key", args))
        if action == "scroll":
            return _short(await self.call("scroll", {"pid": pid, "window_id": wid, "direction": str(a.get("direction") or "down"),
                                                     "amount": int(a.get("amount") or 3), "delivery_mode": "foreground"}))
        if action == "close_window":
            r = await self.call("hotkey", {"pid": pid, "window_id": wid, "keys": ["alt", "f4"], "delivery_mode": "foreground"})
            if not _ok(r):
                return _short(r)
            still = True
            for _ in range(5):                     # windows take a moment to go away: confirm before reporting
                await asyncio.sleep(1)
                got = await self.call("list_windows", {"pid": pid})
                still = any(int(w.get("window_id") or 0) == int(wid) and w.get("is_on_screen", True)
                            for w in (_sc(got).get("windows") or []))
                if not still:
                    break
            if still:
                return "Close was sent but the window is still open (an unsaved-changes dialog may be asking something)."
            self.current = None
            self.closed.append(str(cur.get("title") or wid))
            return f"Window \"{cur.get('title') or wid}\" closed: it is no longer on screen."
        if action == "wait":
            await asyncio.sleep(max(1, min(int(a.get("seconds") or 2), 10)))
            return "waited"
        return ""

    async def confirm_window(self, what: str) -> str:
        """State, as a checked fact, which window of which app is now current and on screen."""
        cur = self.current or {}
        got = await self.call("list_windows", {"pid": cur.get("pid")})
        mine = [w for w in (_sc(got).get("windows") or []) if int(w.get("window_id") or 0) == int(cur.get("window_id") or -1)]
        if not mine:
            return f"NOT CONFIRMED ({what}): the window is not in the window list yet; wait and look again."
        w = mine[0]
        app = w.get("app_name") or w.get("app") or "the app"
        return (f"CONFIRMED ({what}): window \"{w.get('title')}\" of {app} (pid {w.get('pid')}) is open"
                f"{' and on screen' if w.get('is_on_screen', True) else ' but minimized'} and is now the current window.")

    @staticmethod
    def _count_in(hay: str, text: str) -> int:
        needle = re.sub(r"\s+", " ", text.strip().lower())[:60]
        return re.sub(r"\s+", " ", hay.lower()).count(needle) if needle else 0

    async def text_count(self, text: str) -> int:
        """How many times the text already appears in the current window's title and controls."""
        cur = self.current or {}
        needle = re.sub(r"\s+", " ", text.strip().lower())[:60]
        if not needle or not cur:
            return 0
        state = await self.call("get_window_state", {"pid": cur.get("pid"), "window_id": cur.get("window_id"),
                                                     "include_screenshot": False, "max_elements": 2500})
        sc = _sc(state)
        return re.sub(r"\s+", " ", (str(sc.get("window_title") or "") + "\n" + str(sc.get("tree_markdown") or "")).lower()).count(needle)

    async def confirm_text(self, text: str, before: int = 0) -> str:
        """Confirm typed text where it is now (window title, controls, then the screen), so the evidence is recorded
        while it exists — a later close would remove it. Text that was already there before typing is not proof."""
        cur = self.current or {}
        want = [w for w in re.findall(r"[a-z0-9]{3,}", text.lower())][:8]
        if not want:
            return "Nothing to confirm."
        await asyncio.sleep(1)
        after = await self.text_count(text)
        if after > before:
            self.confirmed.append(text[:120])
            return f"CONFIRMED: the text now appears in the window \"{cur.get('title')}\" ({before} → {after} times)."
        if before:
            return (f"NOT CONFIRMED: this text was already in the window ({before} times) and no new copy appeared. "
                    "read_screen to see where the cursor is.")
        shot = await self.call("get_window_state", {"pid": cur.get("pid"), "window_id": cur.get("window_id"),
                                                    "include_screenshot": True, "include_accessibility_tree": False,
                                                    "max_image_dimension": 1400})
        images = [i.get("data") for i in ((shot or {}).get("images") or []) if isinstance(i, dict) and i.get("data")] \
            if isinstance(shot, dict) else []
        hay = ((await self.read_images(images)) or "").lower() if images else ""
        if sum(w in hay for w in want) >= max(2, (len(want) + 1) // 2):
            self.confirmed.append(text[:120])
            return f"CONFIRMED: the text is now visible on the screen (window \"{cur.get('title')}\")."
        return "NOT CONFIRMED: the text is not visible in the window — it may have gone elsewhere; read_screen and check."

    # ------------------------------------------------------------------ judge
    async def judge(self, goal: str) -> tuple[bool, str]:
        """Checklist judgement: split the request into its parts and require evidence for every part."""
        obs = await self.observe(read=True)
        log = "\n".join(f"{i}. {a}" for i, a in enumerate(self.actions[-30:], 1)) or "(no actions)"
        r = await self.chat([
            {"role": "system", "content": "You check whether a computer task was really completed. First list every part "
                                          "the request asks for. For each part, find evidence in the action log (each line "
                                          "ends with the confirmed outcome; CONFIRMED and 'closed: no longer on screen' are proof) or in the current "
                                          "screen. A part with no "
                                          "evidence is NOT done — a claim is not evidence. Reply JSON: {\"parts\": "
                                          "[{\"part\": \"...\", \"evidence\": \"... or none\", \"done\": true|false}], "
                                          "\"done\": true|false, \"missing\": \"the parts not done, or empty\"}."},
            {"role": "user", "content": f"Request: {goal}\n\nAction log (in order):\n{log}\n\nScreen now:\n{obs}"}], json_mode=True)
        try:
            v = json.loads(re.search(r"\{.*\}", re.sub(r"<think>.*?</think>", "", r.get("content") or "", flags=re.S), re.S).group(0))
        except (AttributeError, json.JSONDecodeError):
            return False, "The check could not read the result; observe and confirm the outcome."
        parts = [p for p in (v.get("parts") or []) if isinstance(p, dict)]
        undone = [str(p.get("part")) for p in parts if not p.get("done")]
        done = bool(v.get("done")) and not undone
        return done, str(v.get("missing") or "; ".join(undone) or ("" if done else "not confirmed"))

    # ------------------------------------------------------------------ run
    async def run(self, goal: str, context: str) -> dict[str, Any]:
        system = (
            self.INTRO + ", ONE action per turn. Each turn you get an "
            "observation of the screen; reply with ONLY a JSON object {\"thought\": \"short\", \"action\": \"<name>\", "
            "\"args\": {...}}.\nActions you may use (others are not permitted for this job):\n" +
            "\n".join(f"- {k}: {v}" for k, v in self.offered().items()) +
            "\nWork like a careful person: look at the observation before each action, act on what is actually there, "
            "check the result in the next observation, and fix mistakes (e.g. a menu that opened instead of a page → "
            "pick the right item or press escape). " + self.GUIDANCE + "When asked to write something, compose real content that fits "
            "the request (never type the request itself). An action result that says CONFIRMED is proof; do not redo it. If an action fails twice, choose a different approach. Never repeat typing without first checking whether the text is already "
            "there (read_screen) — repeating creates duplicates. If a step already succeeded, do not redo it. Never type passwords or personal data, never pay or send anything. "
            "Say done only when the observation shows the request is "
            "complete.\n\n" + context[:6000])
        messages: list[dict[str, Any]] = [{"role": "system", "content": system}]
        note, judged = "", 0
        self.pending_check = None
        for step in range(1, MAX_STEPS + 1):
            obs = await self.observe()
            if self.pending_check and self.current:
                act_name, before_sig = self.pending_check
                if before_sig and before_sig == self.last_sig:
                    # Verify every step as it happens: an action that changed nothing is reported at once.
                    note += (f"\nCHECK: the window looks exactly the same after your {act_name} — it probably had no "
                             "effect here. If a new window was expected, check the window list; otherwise pick a different control or approach (or wait if the app is still loading).")
                self.pending_check = None
            messages.append({"role": "user", "content": f"Task: {goal}\nStep {step}/{MAX_STEPS}.{note}\n\n{obs}"})
            messages = messages[:1] + messages[-8:]                     # system + recent turns: keeps the prompt small
            reply = await self.chat(messages, json_mode=True)
            text = reply.get("content") or ""
            choice = _parse(text, self.ACTION_SET)
            messages.append({"role": "assistant", "content": text[:1500]})
            if not choice:
                note = "\nYour last reply was not a valid action JSON. Reply with one action object."
                continue
            action, args = choice["action"], choice.get("args") or {}
            if action not in self.offered():
                note = f"\n'{action}' is not permitted for this job; use one of the listed actions."
                continue
            self.event(f"{self.KIND}.step", f"Step {step}: {action} {json.dumps(args, ensure_ascii=False)[:200]}",
                       {"step": step, "action": action, "args": args, "thought": str(choice.get("thought") or "")[:300]})
            if action == "give_up":
                return {"verified": False, "output": f"Stopped: {args.get('reason') or 'the agent could not continue'}.", "tools_used": self.used}
            if action == "done":
                ok, missing = await self.judge(goal)
                judged += 1
                self.event(f"{self.KIND}.judge", ("Verified: " if ok else "Not done: ") + (missing or str(args.get("summary") or ""))[:300],
                           {"done": ok, "missing": missing})
                if ok:
                    return {"verified": True, "output": str(args.get("summary") or "Done.") + " (Verified by the completion check.)", "tools_used": self.used}
                if judged >= 3:
                    return {"verified": False, "output": f"Not completed: {missing}", "tools_used": self.used}
                note = f"\nThe check says the task is NOT done yet: {missing}"
                continue
            if action == "read_screen":
                obs = await self.observe(read=True)
                note = "\n(Screen read on request — see 'Screen reading' below.)"
                messages.append({"role": "user", "content": obs[-3000:]})
                continue
            if action == "type" and str(args.get("text") or "").strip()[:120] in self.confirmed:
                # A confirmed action is never repeated: that is how duplicates and endless loops start.
                note = ("\nThat exact text was already typed and CONFIRMED. Do not type it again: say done if the "
                        "task is complete, or do the next part.")
                continue
            sig_before = self.last_sig
            outcome = await self.act(action, args)
            self.actions.append(f"{action} {json.dumps(args, ensure_ascii=False)[:160]} → {outcome[:200]}")
            note = f"\nResult of your last action ({action}): {outcome}"
            self.pending_check = (action, sig_before) if action in {"click", "key", "scroll"} else None
            if "CONFIRMED" in outcome and "NOT CONFIRMED" not in outcome and judged < 3:
                # The platform proved this action worked: check the goal now instead of waiting for the model to say
                # done (small models keep acting after the work is finished). Finished means finished.
                ok, missing = await self.judge(goal)
                judged += 1
                self.event(f"{self.KIND}.judge", ("Verified: " if ok else "Not done yet: ") + (missing or outcome)[:300],
                           {"done": ok, "missing": missing, "after": action})
                if ok:
                    # One last turn for the report: what was done and anything the person asked to be told.
                    proof = "; ".join(a.split(" → ")[-1] for a in self.actions if "CONFIRMED" in a and "NOT CONFIRMED" not in a)
                    messages.append({"role": "user", "content": (
                        f"The check confirms the task is complete.\n{note}\n\n{await self.observe()}\n\nReply with the done "
                        "action and a summary: what you did and what you saw, including anything the person asked to be told.")})
                    final = _parse((await self.chat(messages, json_mode=True)).get("content") or "", self.ACTION_SET) or {}
                    summary = str((final.get("args") or {}).get("summary") or "").strip() or f"Done: {proof}"
                    return {"verified": True, "tools_used": self.used,
                            "output": summary[:2000] + " (Verified by the completion check.)"}
                note += f"\nStill to do: {missing}"
            continue
        return {"verified": False, "output": f"Not completed within {MAX_STEPS} steps.", "tools_used": self.used}


def procedure_summary(goal: str, used: list[dict[str, Any]]) -> str:
    """What worked, as reusable steps (typed text left out — it belongs to that request)."""
    steps = []
    for u in used:
        name = u["name"].split("__")[-1]
        if name in {"list_windows", "get_window_state", "browser_snapshot"}:
            continue
        args = {k: v for k, v in (u.get("arguments") or {}).items() if k in {"name", "urls", "url", "key", "keys", "modifiers", "direction", "action", "site", "path"}}
        if u.get("label"):
            args["control"] = u["label"]
        steps.append(f"{name} {json.dumps(args, ensure_ascii=False)}" if args else name)
    apps = sorted({str((u.get("arguments") or {}).get("name")) for u in used
                   if u["name"].endswith("launch_app") and (u.get("arguments") or {}).get("name")})
    head = f"Procedure that worked for: {goal}" + (f"\nApps: {', '.join(apps)}" if apps else "")
    return head + "\n" + "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1))
