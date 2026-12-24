"""A step that judges many found things: the model says yes or no, code carries every thing with its link."""
import asyncio
import json

from agentoodle.llm import judge
from agentoodle.orchestration import draft, handoff, one_by_one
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


def go(model, node=NODE, found=FOUND):
    judge._known.clear()
    return asyncio.run(one_by_one.run(node, found, model))


def test_every_thing_is_judged_and_its_link_never_typed_by_the_model():
    m = Model(missing=["10 bar", "20 bar", "30 bar", "40 bar"])
    out = go(m)
    text = out["output"]
    assert "10 one by one: 6 taken, 4 perhaps, 0 left out" in text and all(r["url"] in text for r in ROWS) and "Maker 7" in text and "x.test" not in text
    assert text.index("https://p.test/5") < text.index("## PERHAPS") < text.index("https://p.test/3") and "https://p.test/2: its page does not say" in text
    assert [r["url"] for r in handoff.entries(out)] == [r["url"] for r in ROWS[4:]]              # only what was taken goes on, whole
    assert len(out["one_by_one"]["items"]) == 6 and "https://p.test/5" in out["one_by_one"]["items"][0]
    assert len(m.asked) == 8 and all("at least 50 bar" in a for a in m.asked)


def test_one_demand_is_measured_once_for_all():
    m = Model(missing=["steel"])
    text = go(m)["output"]
    assert m.measured.count("steel") == 1 and len(m.measured) == 11                               # nine pressures, steel, the supply
    assert "Not met: steel" in text and "9 taken" in text                                         # one of three, and not the first: all alike


def test_a_broken_condition_is_not_outweighed():
    said = {"demands": [{"what": "steel", "must": True}], "breaks": "needs twelve years, there are four", "verdict": "partly", "why": ""}
    assert one_by_one._settled([said, said], {"steel": "met"})["verdict"] == "partly"
    assert one_by_one._settled([said, {**said, "breaks": ""}], {"steel": "met"})["verdict"] == "fits"         # only one reading saw it


def test_things_that_ask_nothing_are_judged_by_the_model():
    m = Model(asks=False)
    assert "6 taken, 4 left out" in go(m)["output"] and not m.measured


def test_what_could_not_be_judged_is_named():
    text = go(Model(silent=[3]))["output"]
    assert "NOT JUDGED (1)" in text and "https://p.test/3" in text.split("NOT JUDGED")[1]
    assert go(Model(silent=range(1, 9))) is None                                                  # most without an answer: the agent does it


def test_other_steps_stay_with_their_agent():
    assert go(Model("together")) is None and go(Model(), {**NODE, "requested_tools": ["document_write"]}) is None
    assert go(Model(), {**NODE, "role": "coordinator"}) is None and go(Model(), found={"needs": FOUND["needs"]}) is None


def test_a_copy_is_no_version_made_for_something(monkeypatch):
    text = "\n".join(f"Point {i} about the work of Ann with subject {i} and its result {i * 7}" for i in range(30))
    said = ["adapted"]

    async def which(question, kinds, texts, **k):
        return said * len(texts)
    monkeypatch.setattr(draft, "which", which)
    check = lambda t: asyncio.run(draft.copied(t, {"reader": "Read:\n" + text}, "Make a version for each firm"))  # noqa: E731
    assert "word for word" in check(text)[0]
    lines = text.splitlines()
    assert check("\n".join(f"For Mill Ltd: {x.replace('about the work of Ann with', 'shows')}" for x in lines[::-1])) == []
    said[0] = "as_is"
    assert check(text) == []


def test_lines_stay_lines_and_wrapped_prose_flows():
    text = "**Skills:** a, b\n**Tools:** c\n\n- one\n- two\n\n```\nx\ny\n```\n\n" + ("w" * 75 + "\n") * 2 + "end"
    out = documents.with_lines(text)
    assert "a, b  \n**Tools:**" in out and "- one\n- two" in out and "x\ny" in out and "w\nw" in out


def test_ads_of_one_firm_that_begin_alike_are_not_one_job():
    standard = "Project Role: Data Engineer. " + " ".join(f"standard{i}" for i in range(60))
    ad = lambda n, own: {"title": "Data Engineer", "url": f"https://jobs.example/{n}", "text": f"{standard} {' '.join(f'{own}{i}' for i in range(60))}"}  # noqa: E731
    copy = {**ad(9, "databricks"), "text": ad(9, "databricks")["text"] + " in Pune"}
    rows, also = one_by_one._different([ad(1, "databricks"), ad(2, "snowflake"), copy, {**ad(4, "x"), "text": "short"}, {**ad(5, "y"), "text": "another"}])
    assert [r["url"][-1] for r in rows] == ["1", "2", "4", "5"] and also == {"https://jobs.example/1": ["https://jobs.example/9"]}
    text = one_by_one.written(rows, {r["url"]: {"verdict": "no", "why": "w"} for r in rows}, also)
    assert "https://jobs.example/9" in text                                    # a copy is named, never dropped without a word


def test_how_strict_it_is_comes_from_the_persons_words(monkeypatch):
    said = {"demands": [{"what": w, "must": True} for w in ("steel", "pump", "valve", "motor")], "breaks": "", "verdict": "fits", "why": ""}
    how = {"steel": "met", "pump": "met", "valve": "met", "motor": "missing"}
    of = lambda enough: one_by_one._settled([said, said], how, enough)["verdict"]  # noqa: E731
    assert of(0.65) == "fits" and of(0.9) == "partly" and of(0.45) == "fits"
    kinds = {"only perfect": "fully", "as many": "loosely", "90 % in": "measure", "20 % in": "other"}

    async def which(question, options, texts, **k):
        return [next((v for w, v in kinds.items() if w in t and v in options), next(iter(options)) if "measure" in options else "mostly") for t in texts]
    monkeypatch.setattr(one_by_one, "which", which)
    ask = lambda words: asyncio.run(one_by_one.least(words, "shortlist"))  # noqa: E731
    assert ask("find pumps") == 0.65 and ask("only perfect ones") == 0.9 and ask("as many as you can") == 0.45
    assert ask("pumps that match at least 90 %") == 0.9 and ask("pumps with 20 % off, only perfect ones") == 0.9
