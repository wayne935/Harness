"""Every English text on the dashboard has a Traditional Chinese one."""

import re
from pathlib import Path

STATIC = Path(__file__).parents[1] / "harness" / "static"
STRING = r'"((?:[^"\\]|\\.)*)"'


def test_every_text_is_translated():
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    page = (STATIC / "index.html").read_text(encoding="utf-8")
    zh = (STATIC / "zh.js").read_text(encoding="utf-8").split("const ZH_SERVER")[0]
    entries = re.findall(STRING + ": " + STRING, zh)
    known = dict(entries)
    assert len(known) == len(entries), "the same text is translated twice"

    used = set(re.findall(r"\bT\(" + STRING, app))
    for one, many in re.findall(r"\bN\([^\"]*?" + STRING + ", " + STRING, app):
        used |= {one, many}
    for name in ("STATUS_WORD", "WHO_NAME", "HIST", "EFFORT", "WHAT", "TRIED"):  # tables whose values go through T()
        used |= set(re.findall(STRING, re.search(rf"const {name} = \{{(.*?)\}};", app).group(1)))
    used |= set(re.findall(STRING, re.search(r'\[\["add".*?\]\]', app).group())) - {
        "add", "reinforce", "revise", "retire", "promote", "demote"}
    for tag, attrs, text in re.findall(r'(<[^>]*data-t="([^"]*)"[^>]*>)([^<]*)', page):
        for a in attrs.split():
            used.add(text if a == "text" else re.search(rf'\s{a}="([^"]*)"', tag).group(1))
    assert len(used) > 150  # the patterns above still find the texts
    assert not used - set(known)
    for en, text in entries:  # same placeholders on both sides
        assert set(re.findall(r"\{\w+\}", en)) == set(re.findall(r"\{\w+\}", text)), en
