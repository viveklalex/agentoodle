"""A program that is proved to only read the job's own files and reckon runs without a look at it; everything else is looked at."""
import pytest

from agentoodle import fsguard
from agentoodle.programs import only_reads

FINE = [
    "print(1 + 1)",
    "import json, re\nwith open('_browser_data/x.json', encoding='utf-8') as f:\n    d = json.load(f)\nfor i in d['items']:\n    m = re.search(r'\\((\\d+)', i['detail_text'])\n    print(i['summary_text'].split('\\n')[0], m.group(1) if m else '')",
    "from datetime import date\nfrom collections import Counter\nimport statistics as s\nprint(date(2026, 1, 1), Counter('aab').most_common(1), s.mean([1, 2]))",
    "import csv\nrows = list(csv.DictReader(open('outputs/a.csv', 'r', newline='')))\nprint(sum(float(r['x']) for r in rows))",
    "import openpyxl\nws = openpyxl.load_workbook('outputs/a.xlsx', data_only=True).active\nfor r in ws.iter_rows(values_only=True):\n    print(r)",
    "from openpyxl import load_workbook as lw\nprint(lw('a.xlsx')['Orders'].max_row)",
    "from functools import reduce\nprint(reduce(lambda a, b: a * b, range(1, 6)))",
]
LOOKED_AT = [
    "import os\nprint(os.environ)", "import subprocess", "import pandas as pd\npd.read_csv('https://x.y/z')", "open('a.txt', 'w').write('x')", "open('a.txt', mode='a')",
    "open('/etc/passwd').read()", "open('../secret').read()", "open('.env').read()", "p = 'a'\nopen(p)", "open(f'{1}.txt')", "o = open\no('a', 'w')", "open('a', opener=print)",
    "__import__('os')", "eval('1')", "getattr(1, 'x')", "().__class__", "print(__builtins__)", "import json\njson.codecs.open('a', 'w')", "from json import codecs", "import html.parser", "from . import x",
    "import json\nj = json\nj.codecs", "(x for x in [1]).gi_frame.f_builtins", "f = open('a')\ntype(f.buffer.raw)('b', 'w')", "match 1:\n    case object(__class__=c):\n        print(c)",
    "import functools, json\nfunctools.update_wrapper(print, json.loads, updated=('__globals__',))", "from functools import wraps", "import string\nstring.Formatter().get_field('0.x', [1], {})",
    "import openpyxl\nw = openpyxl.load_workbook('a.xlsx')\nw.save('a.xlsx')", "import openpyxl\nopenpyxl.load_workbook('/etc/a.xlsx')", "import openpyxl\nopenpyxl.Workbook()",
    "from openpyxl import load_workbook\nf = load_workbook\nf('../a.xlsx')", "import openpyxl\nf = openpyxl.load_workbook\nf('../a')", "import openpyxl\nopenpyxl.utils", "from openpyxl import *",
    "import openpyxl\nopenpyxl.load_workbook('a.xlsx', keep_vba=True)", "import operator", "import datetime\ndatetime.sys", "not a program (",
]


@pytest.mark.parametrize("code", FINE)
def test_what_only_reads_and_reckons(code, tmp_path):
    assert only_reads(code, str(tmp_path))
    assert fsguard.effects("mcp__python__run_python", {"code": code}) == []


@pytest.mark.parametrize("code", LOOKED_AT)
def test_everything_else_is_looked_at(code, tmp_path):
    assert not only_reads(code, str(tmp_path))
    assert fsguard.effects("mcp__python__run_python", {"code": code})


def test_a_link_out_of_the_workspace_is_no_own_file(tmp_path):
    (tmp_path / "ws").mkdir()
    (tmp_path / "far.txt").write_text("x")
    try:
        (tmp_path / "ws" / "near.txt").symlink_to(tmp_path / "far.txt")
    except OSError:
        pytest.skip("links need a right this user does not have")
    assert not only_reads("open('near.txt').read()", str(tmp_path / "ws"))
