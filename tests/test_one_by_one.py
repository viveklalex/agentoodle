"""A step that judges many found things: the model says yes or no, code carries every thing with its link."""

from agentoodle.tools import documents

ROWS = [{"url": f"https://p.test/{i}", "title": f"Pump number {i}", "date": "2026-12-23T10:00", "facts": {"title": f"Pump number {i}", "by": f"Maker {i}", "page": "https://x.test"}, "text": f"Pump {i}, {i * 10} bar"} for i in range(1, 11)]
FOUND = {"finder": {"output": "Ten pumps, two of them written down.", "tools_used": [{"name": "web_collect", "result": {"ok": True, "items": [*ROWS, {**ROWS[0], "url": "https://q.test/same"}]}}]},
         "needs": {"output": "The plant needs at least 50 bar."}}
NODE = {"key": "chooser", "name": "Chooser", "role": "analyst", "description": "Shortlists the pumps against the needs.", "requested_tools": []}


def test_lines_stay_lines_and_wrapped_prose_flows():
    text = "**Skills:** a, b\n**Tools:** c\n\n- one\n- two\n\n```\nx\ny\n```\n\n" + ("w" * 75 + "\n") * 2 + "end"
    out = documents.with_lines(text)
    assert "a, b  \n**Tools:**" in out and "- one\n- two" in out and "x\ny" in out and "w\nw" in out
