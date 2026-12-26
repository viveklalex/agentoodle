"""A report is judged by what is found in it, never by the model's own verdict."""
from __future__ import annotations



REPORT = "1) Services\napi, db\n\n2) Ports\napi listens on 9999"
REQUEST = "Read the compose file and tell me which services it starts, which ports are open and which volumes keep data"


def test_the_web_tool_says_how_to_look_for_words_on_a_page():
    from agentoodle.tools.gateway import tool_gateway

    assert {"find", "start"} <= set(tool_gateway._schemas["web"]["function"]["parameters"]["properties"])


SEND = {"step": "Send the owner one short report", "wanted": "do_it", "kind": "deliver"}
GOAL = "Look at the record, tell me the causes. Send the owner one short report. Do not save the file."


def call(name, ok=True):
    return {"name": name, "arguments": {}, "result": {"ok": ok}}


PAGE = [{"name": "web_fetch", "arguments": {"url": "https://docs.example/3.14.html"},
         "result": {"ok": True, "text": "Template strings use t\"...\" and\nlive in string.templatelib", "links": [{"url": "https://docs.example/pep-750/"}]}}]


DOCS = ('<main><p>Now <em>gen</em>eric:</p><div class="highlight"><pre><span class="k">def</span> <span class="nf">max</span><span class="p">[</span>'
        '<span class="n">T</span><span class="p">](</span>args<span class="p">:</span> Iterable<span class="p">[</span>T<span class="p">])</span> -&gt; T:\n'
        '    <span class="o">...</span>\n</pre></div><p>See <code class="x"><span class="pre">typing.</span><span class="pre">override()</span></code>, <a>new</a><a>old</a></p></main>')


def test_the_output_folder_is_not_made_once_more_inside_itself(monkeypatch, tmp_path):
    from agentoodle.config import get_settings
    from agentoodle.tools import gateway

    monkeypatch.setenv("AGENTOODLE_OUTPUT_DIR", "C:/Users/a/Agentoodle")
    monkeypatch.setattr(get_settings(), "workspace_dir", str(tmp_path))
    said = "C:/Users/a/Agentoodle/outputs/r.md"
    assert gateway._map_computer_path(said) == gateway._map_computer_path("C:/Users/a/Agentoodle/r.md") == "outputs/r.md"
    (tmp_path / "outputs" / "outputs").mkdir(parents=True)
    assert gateway._map_computer_path(said) == "outputs/r.md"
    (tmp_path / "outputs" / "outputs" / "r.md").write_text("x")                  # a file that is really there is meant
    assert gateway._map_computer_path(said) == "outputs/outputs/r.md"


def test_a_file_saved_twice_with_one_text_keeps_its_place(monkeypatch, tmp_path):
    from agentoodle import fsguard

    monkeypatch.setenv("AGENTOODLE_OUTPUT_DIR", "C:/Users/a/Agentoodle")
    file = tmp_path / "r.md"
    file.write_text("hello", encoding="utf-8")
    monkeypatch.setattr(fsguard, "_workspace_target", lambda _raw: str(file))
    out = fsguard.nothing_to_ask("workspace_write", {"path": "outputs/r.md", "content": "hello"})
    assert out["unchanged"] and out["path_on_computer"] == "C:/Users/a/Agentoodle/r.md"
