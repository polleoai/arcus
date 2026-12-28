"""Ordinary pages and files read as they did in 0.13.3.

fixtures/honest_pages.json is what 0.13.3 wrote for the sources in
_honest_pages.py (the note and the JSON). Two things may differ:

- invisible: zero-width spaces, only behind the signs in INVISIBLE, and
  in code blocks only in "<%", "::" and the like (which 0.13.3 wrote "&lt;%", in code too);
- visible: the lines in CHANGED, each with its reason. What 0.13.3 wrote there
  was live, or damaged.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from ._honest_pages import ZWSP, outputs

RECORDED = Path(__file__).with_name("fixtures") / "honest_pages.json"

# What stands before and after an added zero-width space: in inline code a tag,
# "[[", "![", "::", "%%", "$$", "](", "]:"; everywhere "<%"; between two "$" a TeX
# command; a query behind a
# backtick; two codes side by side; an empty list item.
INVISIBLE = [("<", "[A-Za-z/!?%]"), ("&lt;", "%"), (r"[\[!]", r"\[|" + ZWSP), (":", ":"), ("%", "%"), (r"\$", r"\\*\$"), (r"\\", "[A-Za-z]"),
             (r"\]", "[(:]"), ("`", r"\s*\$?" + ZWSP + "?=|`"), (r"(?:-|\d\.) ", r"\n|\\n"), (r"\$", "="),
             (r"(?:^|\n|\\n)[ \t>]*", r"\$?=")]     # no line begins a query

CHANGED: dict[str, list[tuple[str, str, str]]] = {
    "windows-line-ends": [("line\n\n\n```\none", "line\n\n```\none", "a CR LF left a blank line of its own"),
                          ("three\n```\n\n\n", "three\n```\n\n", "the same behind the block")],
    "icon-on-a-mark": [("a *\ue002* warning", "a  warning",
                        "U+E000 to U+E007 are arcus's marks: no page brings one, as an entity neither")],
    "maths": [("If $a &lt; b$ then $$\\\\sum", "If \\$a &lt; b\\$ then \\$\u200b\\$\\\\sum",
               "no formula from a source is drawn: MathJax would run it before Dataview reads the note"),
              ("{b}$$ and \\\\(x", "{b}\\$\u200b\\$ and \\\\(x", "the same formula's end")],
    "notes.txt": [("\n$$x$$", "\n\\$\u200b\\$x\\$\u200b\\$", "the same")],
    "odd-addresses": [("https://example.test/a\\_b", "https://example.test/a%5C_b", "\"\\_\" was read as \"_\""),
                      ("https://example.test/`q`", "https://example.test/%60q%60",
                       "a backtick could pair with one after the link"),
                      ("https://example.test/?q=[[a]]", "https://example.test/?q=%5B[a]]", "a wikilink")],
}


def _shown(s: str) -> str:
    """What is left without the invisible, "<%" and "::" in one spelling (0.13.3
    wrote ":\\:", in the JSON ":\\\\:")."""
    return re.sub(r":\\{1,2}(?=:)", ":", s.replace(ZWSP, "").replace("&lt;%", "<%"))


@pytest.mark.skipif(shutil.which("node") is None, reason="html2md needs node")
def test_honest_sources_read_as_before(tmp_path):
    recorded, now = json.loads(RECORDED.read_text(encoding="utf-8")), outputs(tmp_path)
    assert sorted(recorded) == sorted(now)
    used = set()
    for name, old in recorded.items():
        want = old
        for i, (before, after, _why) in enumerate(CHANGED.get(name.partition(",")[0], ())):
            for a, b in ((before, after), (json.dumps(before, ensure_ascii=False)[1:-1],
                                           json.dumps(after, ensure_ascii=False)[1:-1])):
                if a in want:
                    used.add((name.partition(",")[0], i))
                    want = want.replace(a, b)
        assert _shown(now[name]) == _shown(want), name
        if name.partition(",")[0] not in ("joiners", "zero-width-in-heading", "gist-like"):    # have their own
            for m in re.finditer(ZWSP, now[name]):
                before, after = now[name][:m.start()][-8:], now[name][m.end():][:8]
                assert any(re.search(b + "$", before) and re.match(a, after) for b, a in INVISIBLE), (name, before, after)
        note = now[name].partition("\n=====\n")[0]
        for block in re.findall(r"^ *(`{3,}).*?\n(.*?)^ *\1$", note, re.S | re.M):
            # in a code block: only between the two signs that would start a tag,
            # Templater or a picture, behind what could begin a query, and in "$$"
            body = re.sub(f"(?m)^([^\\S\\n]*+){ZWSP}(?=\\$?=)|(?<=\\$){ZWSP}(?=[=$])", lambda m: m[1] or "", block[1])
            assert ZWSP not in re.sub(f"<{ZWSP}(?=[A-Za-z/!?%])|!{ZWSP}(?=\\[)|:{ZWSP}(?=:)", "", body), name
    assert used == {(name, i) for name, changes in CHANGED.items() for i in range(len(changes))}
