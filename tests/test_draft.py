"""A document is read before it is saved: only what its reader should see, only what the material says, nothing essential missing."""
import asyncio
import json

from agentoodle.llm import judge
from agentoodle.orchestration import draft

NOTES = """Anna Berg, gardener
Mail anna@berg.example, telephone 0471 5550
Planted 40 apple trees for the town of Kollam in 2024 and pruned them every winter since then
Looks after the roses, hedges and lawns of three hotels by the sea with two helpers
Knows soil tests, drip watering, grafting and compost
Built two greenhouses from old windows and heats them with compost through the cold months"""
OFFER = "The hotel Palm looks for somebody who knows bonsai and orchids, with a driving licence. Send papers to the hotel Palm by May. " * 3
BODY = "\n".join(f"- {x}" for x in NOTES.splitlines())
LONG = BODY + "\n" + BODY                       # long enough to be a document


class Model:
    """Says what the test wants of the lines it is shown, and confirms it with a kind."""

    def __init__(self, note=(), claim=(), kind=None, missing=()):
        self.note, self.claim, self.kind, self.missing, self.asked = note, claim, kind or {}, list(missing), []

    async def chat(self, messages, **k):
        user, shape = messages[1]["content"], k["response_format"]["properties"]
        self.asked.append(user)
        if "about_one_subject" in shape:
            return {"content": json.dumps({"about_the_work": True, "about_one_subject": "what was done" not in user})}
        if "missing" in shape:
            return {"content": json.dumps({"missing": self.missing})}
        out = {}
        for n in shape:
            line = user.split(f"{n}: ", 1)[1].split("\n")[0]
            if "enum" in shape[n]:
                out[n] = next((v for w, v in self.kind.items() if w in line), "credit")
            else:
                facts = [w for w in self.claim if w in line]
                out[n] = {"facts": facts, "own": bool(facts), "note": any(w in line for w in self.note)}
        return {"content": json.dumps(out)}


def look(text, model, sources=None):
    judge._known.clear()
    return asyncio.run(draft.look(text, sources or {"reader": NOTES, "finder": OFFER}, model))


def test_the_material_is_the_text_most_lines_come_from():
    name, other = draft.made_of(LONG + "\nLoves bonsai trees", {"reader": NOTES, "finder": OFFER})
    assert name == "reader" and other == {"Loves bonsai trees": ["Loves", "bonsai"]}
    assert draft.made_of("Something else altogether\nand another thing", {"reader": NOTES})[0] == ""


def test_a_document_that_keeps_to_its_material_asks_nothing_about_its_lines():
    m = Model()
    assert look(LONG, m) == [] and len(m.asked) == 2            # what it is for, and whether something is missing


def test_what_only_the_offer_says_is_not_the_persons():
    text = LONG.replace("grafting and compost", "grafting, bonsai and compost")
    [fault] = look(text, Model(claim=["bonsai"]))[:1]
    assert "bonsai" in fault and "does not hold" in fault


def test_a_number_that_was_changed_is_seen():
    _, other = draft.made_of(LONG.replace("40 apple", "2024 apple"), {"reader": NOTES})
    assert any("2024" in new for new in other.values())


def test_a_note_from_the_making_has_to_go_and_a_greeting_may_stay():
    text = LONG + "\nFit for this place: 85 of 100\nDear hotel Palm"
    faults = look(text, Model(note=["85 of 100", "Dear"], kind={"85 of": "remark", "Dear": "address"}))
    assert len(faults) == 1 and "85 of 100" in faults[0] and "Not for its reader" in faults[0]


def test_only_what_the_material_has_and_the_draft_has_not_is_missing():
    text = LONG.replace("telephone 0471 5550", "")
    assert look(text, Model(missing=["0471 5550", "0000 1111", "anna@berg.example"])) == ['Is missing, the material has it: "0471 5550"']


def _save(args, model, used=(), tool="document_write", given=None):
    judge._known.clear()
    return asyncio.run(draft.before_saving(tool, args, given or {"reader": NOTES}, list(used), model))


def test_it_is_sent_back_once_then_the_person_is_told():
    args = {"title": "Papers", "markdown": LONG.replace("grafting and compost", "grafting, bonsai and compost")}
    m = Model(claim=["bonsai"])
    back = {"name": "document_write", "arguments": args, "result": {"ok": False, "draft_faults": 1}}
    other = {**back, "arguments": {**args, "title": "Papers for Palm"}}
    assert _save(args, m)[0] and _save(args, m, [other, other])[0]        # another document's chance is not this one's: the telephone number stayed out of it (2026-12-23)
    faults, still, call, _ = _save(args, m, [back])
    assert faults == [] and "bonsai" in still and call == args


def test_a_line_that_only_has_to_go_is_taken_out_here():
    args = {"title": "Papers", "markdown": LONG + "\nFit for this place: 85 of 100"}
    faults, still, call, done = _save(args, Model(note=["85 of 100"], kind={"85 of": "remark"}))
    assert faults == [] and still == "" and call["markdown"].strip() == LONG and len(done) == 1 and "85 of 100" in args["markdown"]


def test_a_draft_data_and_code_are_not_looked_at():
    m = Model(note=["85 of 100"], kind={"85 of": "remark"})
    for path in ("a.py", "draft.md", "notes.txt", "data.csv"):
        call = {"path": path, "content": LONG + "\nFit for this place: 85 of 100"}
        assert _save(call, m, tool="workspace_write") == ([], "", call, [])
    assert m.asked == [] and _save({"path": "a.pdf", "content": LONG + "\nFit for this place: 85 of 100"}, m, tool="workspace_write")[3]


def test_a_lost_link_is_put_back_where_it_belongs():
    links = "\nCertified Tree Expert (Proof) <https://proof.example/a> Certified Soil Expert (Proof) <https://proof.example/b>\nPhotos of the work <https://photos.example/anna>\nKollam by the sea | 0471 5550 | https://anna.example/me | https://trees.example/anna"
    args = {"title": "Papers", "markdown": LONG + "\n- Certified Tree Expert (Proof)\n- **Certified Soil Expert** | [Proof](https://proof.example/c)\nSee the photos of the work\nKollam by the sea | 0471 5550"}
    faults, still, call, done = _save(args, Model(), given={"reader": NOTES + links})
    got = call["markdown"]
    assert faults == [] and still == "" and len(done) == 5
    assert "Kollam by the sea | 0471 5550 | https://anna.example/me | https://trees.example/anna" in got       # an address that stands by itself is not laid under a telephone number
    assert "- [Certified Tree Expert (Proof)](https://proof.example/a)" in got and "[Certified Soil Expert](https://proof.example/b)" in got
    assert "[photos of the work](https://photos.example/anna)" in got and got.count("](") == 4
    assert _save(call, Model(), given={"reader": NOTES + links})[3] == []                              # there is nothing more to put back


def test_a_report_about_the_work_is_not_measured_against_one_text():
    note = "\nShortlisted: 2 of 9"
    assert look(LONG + note, Model(claim=["Shortlisted"])) and look(LONG + note + "\nwhat was done", Model(claim=["Shortlisted"], missing=["Mail anna@berg.example"])) == []


def test_nothing_is_held_back_when_the_model_does_not_answer():
    class Silent:
        async def chat(self, *a, **k):
            raise RuntimeError("away")
    assert look(LONG + "\nLoves bonsai trees", Silent()) == []


def test_text_never_goes_under_the_name_of_another_kind_of_file(tmp_path, monkeypatch):
    import asyncio

    from agentoodle.tools import gateway as gw

    for name in ("a.csv", "notes.md", "page.svg", "app.ts", "data.json", "x.sql", "list.m3u", "Makefile", "letter.rtf"):
        assert not gw._never_text(name), name
    made = {}

    async def real(self, path, text, kind, args):
        made[path] = kind
        return {"ok": True, "path": path}

    monkeypatch.setattr(type(gw.tool_gateway), "_document_file", real)
    assert asyncio.run(gw.tool_gateway._workspace_write({"path": "outputs/Resume.PDF", "content": "# Me"}))["ok"] and made == {"outputs/Resume.PDF": "pdf"}
    for name in ("table.xlsx", "photo.png", "all.zip", "talk.pptx"):
        got = asyncio.run(gw.tool_gateway._workspace_write({"path": name, "content": "text"}))
        assert got["ok"] is False and "not text" in got["error"]


def test_a_stand_in_is_never_saved(monkeypatch):
    seen = []

    async def which(question, kinds, texts, **k):
        seen.extend(texts)
        return ["stand_in" if "placeholder" in t else "real" for t in texts]
    monkeypatch.setattr(draft, "which", which)
    call = {"path": "Resume.pdf", "content": "placeholder", "overwrite": True}
    back = {"name": "workspace_write", "arguments": call, "result": {"ok": False, "draft_faults": 1}}
    assert "stand-in" in _save(call, Model(), [back] * 5, tool="workspace_write")[0][0]                  # not after five tries either
    assert _save({"title": "Sign", "format": "pdf", "markdown": "Please close the door"}, Model())[0] == [] and len(seen) == 2


def test_agent_and_checker_know_what_was_really_saved():
    from agentoodle.orchestration import proof

    used = [{"name": "document_write", "arguments": {"title": "Papers", "format": "pdf", "markdown": "The first text"}, "result": {"ok": True, "path_on_computer": "C:/x/Papers.pdf"}},
            {"name": "document_write", "arguments": {"title": "Papers", "format": "pdf", "markdown": "The second text"}, "result": {"ok": True, "path_on_computer": "C:/x/Papers.pdf"}},
            {"name": "workspace_write", "arguments": {"path": "draft.md", "content": "half"}, "result": {"ok": True}},
            {"name": "document_write", "arguments": {"title": "Lost", "format": "pdf", "markdown": "x"}, "result": {"ok": False}}]
    record = proof.record_of_files(used)
    assert "C:/x/Papers.pdf: 4 words" in record and "second" in record and "first" not in record and "Lost" not in record and "draft.md: 1 words" in record
    assert proof.with_files("I could not save it.", used).endswith("Also saved here:\n- C:/x/Papers.pdf")
    assert proof.with_files("It is in Papers.pdf", used) == "It is in Papers.pdf" and proof.with_files("", used) == ""
