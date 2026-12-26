"""A step that judges many found things: the model says yes or no, code carries every thing with its link."""
import json

from agentoodle.tools import documents

ROWS = [{"url": f"https://p.test/{i}", "title": f"Pump number {i}", "date": "2026-12-23T10:00", "facts": {"title": f"Pump number {i}", "by": f"Maker {i}", "page": "https://x.test"}, "text": f"Pump {i}, {i * 10} bar"} for i in range(1, 11)]
FOUND = {"finder": {"output": "Ten pumps, two of them written down.", "tools_used": [{"name": "web_collect", "result": {"ok": True, "items": [*ROWS, {**ROWS[0], "url": "https://q.test/same"}]}}]},
         "needs": {"output": "The plant needs at least 50 bar."}}
NODE = {"key": "chooser", "name": "Chooser", "role": "analyst", "description": "Shortlists the pumps against the needs.", "requested_tools": []}


class Model:
    """Answers like the model: `missing` are the demands that the material does not meet."""

    def __init__(self, way="each", silent=(), missing=(), asks=True):
        self.way, self.silent, self.missing, self.asks, self.asked, self.measured = way, set(silent), missing, asks, [], []

    async def chat(self, messages, response_format=None, **kw):
        user, props = messages[1]["content"], response_format["properties"]
        if "t0" in props:
            if "met" in props["t0"]["enum"]:
                texts = dict(x.split(": ", 1) for x in user.split("\n\n"))
                self.measured += texts.values()
                return {"content": json.dumps({n: "missing" if any(m in t for m in self.missing) else "met" for n, t in texts.items()})}
            return {"content": json.dumps({n: self.way for n in props})}
        self.asked.append(user)
        out = {}
        for n in props:
            i = int(user.split(f"{n}: Pump number ")[1].split("\n")[0])
            if i not in self.silent:
                what = [f"{i * 10} bar", "steel", "a mains supply"] if self.asks and i != 2 else []
                out[n] = {"demands": [{"what": w, "must": True} for w in what], "breaks": "", "verdict": "fits" if i >= 5 else "no", "why": f"{i * 10} bar"}
        return {"content": json.dumps(out)}


def test_lines_stay_lines_and_wrapped_prose_flows():
    text = "**Skills:** a, b\n**Tools:** c\n\n- one\n- two\n\n```\nx\ny\n```\n\n" + ("w" * 75 + "\n") * 2 + "end"
    out = documents.with_lines(text)
    assert "a, b  \n**Tools:**" in out and "- one\n- two" in out and "x\ny" in out and "w\nw" in out
