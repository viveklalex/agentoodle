import json

from agentoodle.core import table


def _back(t):
    if isinstance(t, dict) and "columns" in t:
        same = next((v for k, v in t.items() if k.startswith("the same in all")), {})
        return [{**same, **dict(zip(t["columns"], row))} for row in t["rows"]]
    return {k: _back(v) for k, v in t.items()} if isinstance(t, dict) else t


def test_a_long_list_is_told_once_by_its_names_and_nothing_is_lost():
    apps = {"ok": True, "apps": [{"name": f"App {n}", "running": n == 3, "kind": "desktop", "windows": []} for n in range(300)]}
    short = table.told(apps)
    assert _back(short) == apps and len(json.dumps(short)) < len(json.dumps(apps)) / 2
    assert short["apps"]["the same in all 300"] == {"kind": "desktop", "windows": []}


def test_what_is_no_table_stays_as_it_is():
    for value in ([1, 2, 3, 4, 5, 6], [{"a": 1}] * 3, [{"a": 1}, {"b": 2}] * 4, [{"a": 1}] * 6, "text", None, {"rows": []}):
        assert table.told(value) == value
