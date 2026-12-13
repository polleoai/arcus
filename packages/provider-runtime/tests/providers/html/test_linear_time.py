"""#22 (gauntlet F-AR-010): html2md converts in time linear in the page size.

Unclosed tags made rules rescan to the end of the page from every open tag:
the pair converters (<a>, <h1>, <b>, <em>, <strong>, <li>, <blockquote>), the
role= chrome scan, chrome removal (<nav>, <header>, <footer>, <aside>, role
regions) and the title lookup. One hostile or broken page stalled a capture
for minutes (an unclosed-<nav> page of 300 KB took 47 s). Each page below
converts in well under a second when the work is linear.
"""

from __future__ import annotations

import resource
import shutil
import subprocess
from pathlib import Path

import pytest

from arcus.provider_runtime.providers.html import _athena_fetch_page as fp

HTML2MD = Path(fp.__file__).with_name("html2md.mjs")
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="html2md needs node")
# CPU seconds of the converter process (user + system), node start-up included;
# linear code needs well under 0.2 s here, a quadratic case several seconds.
# CPU time, not wall time, so a loaded machine can't fail a linear case.
BUDGET_S = 1.0


def _child_cpu() -> float:
    ru = resource.getrusage(resource.RUSAGE_CHILDREN)
    return ru.ru_utime + ru.ru_stime


def _convert(html: str) -> tuple[str, float]:
    before = _child_cpu()
    r = subprocess.run(["node", str(HTML2MD), "--base-url", "https://ok.test/a"],
                       input=html, capture_output=True, text=True, timeout=600)
    took = _child_cpu() - before
    assert r.returncode == 0, r.stderr[-500:]
    return r.stdout, took


def _page(inner: str, article: bool = False) -> str:
    return "<html><body>" + (f"<article><p>{inner}</p></article>" if article else inner) + "</body></html>"


CASES = {
    "role-attr": _page("<div role=x " * 6000, article=True),          # ~70 KB
    "link-attr": _page('<a href="x" ' * 1000),                          # ~14 KB
    **{f"pair-{t}": _page(f"<{t}>x" * 50000) for t in ("a", "h1", "b", "em", "strong", "li", "blockquote")},
    **{f"chrome-{t}": _page(f"<{t}>x" * 10000) for t in ("nav", "header", "footer", "aside")},
    "chrome-role": _page("<div role=navigation>x" * 5000),
    "title": "<html><head>" + "<title>x" * 20000 + "</head><body><p>b</p></body></html>",
}

# Raw-text elements (their content is text, never markup). An unclosed one runs
# to the end of the page, so whatever follows is its text; nothing in that text
# may be read as a tag by a later rule: the chrome removal, role= scan and pair
# rules would rescan to the end from every "tag" in it.
RAW_TAGS = ("script", "style", "noscript", "textarea", "title", "xmp", "iframe", "noembed", "noframes")
for _t in RAW_TAGS:
    CASES[f"raw-{_t}-repeated"] = _page(f"<{_t}>x" * 10000)
    CASES[f"raw-{_t}-in-article"] = _page(f"<{_t}>x" * 5000, article=True)
    CASES[f"raw-{_t}-holding-role-chrome"] = _page(f"<{_t}>" + "<div role=navigation>x" * 10000)
    CASES[f"raw-{_t}-holding-nav"] = _page(f"<{_t}>" + "<nav>x" * 10000)
    CASES[f"raw-{_t}-holding-pairs"] = _page(f"<{_t}>" + "<a href=/y>x<h1>x" * 5000)


# ReDoS scan (gauntlet): a run of one open tag with no ">" anywhere after it
# ("<h1<h1<h1...") made the tag reader rescan the rest of the page from every
# "<" (its name ran on to the end each time). Each run below reached every
# rule the scan flagged with it (the title heading, link, tag, video, figure,
# caption, heading, image, emphasis, quote, line break, rule, table, list and
# item rules, the body lookup); "<" and "<!--" runs are guarded as well.
def _run(unit: str, size: int) -> str:
    return unit * (size // len(unit))


OPEN_RUNS = ("<h1", "<a", "<p", "<body", "<source", "<video", "<figure", "<figcaption", "<img",
             "<strong", "<b", "<em", "<i", "<blockquote", "<br", "<hr", "<table", "<ul", "<", "<!--")
for _u in OPEN_RUNS:
    CASES[f"open-run-{_u[1:] or 'lt'}"] = _page(_run(_u, int(75000 * len(_u) ** 0.5)))  # 100-250 KB

# The paired rules (link, heading, emphasis, quote, figure, caption, video,
# aria-hidden part, the title heading's links) searched to the end of the page
# from every open with no close after it: a self-closed "<b />" is one (a
# browser reads it as an open tag; balanceMarkup keeps it as written).
SELF_CLOSED = ("<a />x", '<a href="/y" />x', "<b />x", "<strong />x", "<em />x", "<i />x", "<h1 />x",
               "<h3 />x", "<blockquote />x", "<figure />x", "<video />x", "<audio />x", "<iframe />x",
               "<mux-player />x")
for _u in SELF_CLOSED:
    CASES[f"self-closed-{_u[1:_u.index(' ')]}{'-href' if 'href' in _u else ''}"] = _page(_run(_u, int(160000 * len(_u) ** 0.5)))
CASES["self-closed-figcaption"] = _page("<figure>" + _run("<figcaption />x", 600000) + "</figure>")
CASES["self-closed-aria-hidden"] = _page("<figure><figcaption>" + _run('<span aria-hidden="true" />x', 800000)
                                         + "</figcaption></figure>")
CASES["self-closed-title-link"] = _page("<h1>" + _run("<a />x", 400000) + "</h1>")

# Whitespace rules: a long run of spaces (or newlines in code) not at the end
# of its line or block was rescanned from each of its characters.
CASES["spaces-before-line-end"] = _page("<p>x" + " " * 48000 + "y</p>")
CASES["spaces-in-inline-code"] = _page("<p><code>x" + " " * 40000 + "y</code></p>")
CASES["spaces-in-code-block"] = _page("<pre>x" + " " * 40000 + "y</pre>")
CASES["newlines-in-code-block"] = _page("<pre>x" + "\n" * 48000 + "y</pre>")
CASES["newlines-in-list-code-block"] = _page("<ul><li><pre>x" + "\n" * 36000 + "y</pre></li></ul>")


# Real markup through the rules made linear converts exactly as before.
CONSTRUCTS = [
    ("attr-lt", "<p><a href=\"/x\" title=\"a<b>c\">link</a> and <img src=\"/i.png\" alt=\"1 < 2 > 0\"></p>",
     "[link](https://ok.test/x) and ![1 &lt; 2 > 0](https://ok.test/i.png)"),
    ("comment-tags", "<p>before<!-- <b>hidden</b> <a href=\"/h\">x</a> -->after</p>",
     "beforeafter"),
    ("text-lt", "<p>a < b and c<d, x <= y <3</p>",
     "a &lt; b and c&lt;d, x &lt;= y &lt;3"),
    ("nested-emphasis", "<p><strong>bold <b>inner</b> rest</strong> <em>it <i>x</i> y</em></p>",
     "**bold inner rest** *it x y*"),
    ("figure-video-aria", "<figure><video src=\"https://v.test/a.mp4\" title=\"Demo\"></video><figcaption><span aria-hidden=\"true\">FIG. 01</span> A caption</figcaption></figure><p>after</p>",
     "[Video: Demo](https://v.test/a.mp4)\n\n*A caption*\n\nafter"),
    ("figure-img", "<figure><img src=\"/f.png\" alt=\"F\"><figcaption>Fig <b>text</b></figcaption></figure>",
     "![F](https://ok.test/f.png)Fig **text**"),
    ("table", "<table><caption>Cap</caption><tr><th>A</th><th>B</th></tr><tr><td>1 <b>x</b></td><td><a href=\"/t\">t</a></td></tr></table>",
     "Cap\n\n| A | B |\n| --- | --- |\n| 1 **x** | [t](https://ok.test/t) |"),
    ("lists", "<ul><li>one<li>two<ol start=\"3\"><li>three<li>four</ol></ul>",
     "- one\n- two\n\n  3. three\n  4. four"),
    ("headings", "<h1><a href=\"/\">Logo</a></h1><h2>Sub <em>it</em></h2><h3 id=\"x\">Third</h3>",
     "# Logo\n\n## Sub it\n\n### Third"),
    ("blockquote", "<blockquote><p>q1</p><p>q2 <b>b</b></p></blockquote>",
     "> q1q2 **b**"),
    ("code-whitespace", "<pre>\n\n  code  \n\n</pre><p><code>a \n b</code> tail   \t</p>",
     "```\n  code\n```\n\n`a b` tail"),
    ("self-closed", "<p><b/>x</b> <a href=\"/s\"/>y</a></p>",
     "x y"),
]


@pytest.mark.parametrize(("name", "html", "md"), CONSTRUCTS, ids=[c[0] for c in CONSTRUCTS])
def test_constructs_convert_as_before(name, html, md):
    out, _ = _convert(_page(html))
    assert out.rstrip("\n") == md


@pytest.mark.parametrize("name", list(CASES))
def test_unclosed_tags_convert_in_linear_time(name):
    _, took = _convert(CASES[name])
    assert took < BUDGET_S, f"{name}: {took:.2f} CPU s for {len(CASES[name]) // 1024} KB"


def test_control_large_well_formed_page_is_fast_and_whole():
    para = '<p>Some text with <a href="/l">a link</a> and <b>bold</b>.</p>'
    md, took = _convert(_page(para * 3000, article=True))  # ~190 KB
    assert took < BUDGET_S
    assert md.count("[a link](https://ok.test/l)") == 3000 and md.count("**bold**") == 3000


def test_unclosed_elements_keep_their_text():
    md, _ = _convert(_page("<ul><li>one<li>two</ul><p>tail <b>bold <a href='/x'>link"))
    for word in ("one", "two", "tail", "bold", "link"):
        assert word in md, md


def test_raw_text_keeps_its_text_and_drops_tag_lookalikes():
    # RCDATA text (here a textarea) stays text, "<" and entities included;
    # what looks like a tag inside it is text, not an element; the page after
    # the closed element converts as usual.
    md, _ = _convert(_page("<article><p>before</p><textarea>a &amp; b <nav>keep</nav> 1 &lt; 2</textarea>"
                           "<p>after <b>bold</b></p></article>"))
    assert "before" in md and "**bold**" in md, md
    assert "keep" in md and "a & b" in md, md


def test_unclosed_chrome_runs_to_its_parent_like_a_browser():
    # A browser keeps an unclosed <nav> open until its parent closes, so what
    # follows inside that parent is chrome, as in the rendered DOM html2md
    # normally converts; content after the parent stays.
    md, _ = _convert("<html><body><div><nav>menu<p>nav text</p></div>"
                     "<article><h1>T</h1><p>" + "Body text. " * 30 + "</p></article></body></html>")
    assert "Body text." in md and "menu" not in md, md
