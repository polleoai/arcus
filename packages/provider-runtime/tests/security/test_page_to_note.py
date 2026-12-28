"""A page can't put anything live into the note, whatever a later step takes out.

The text of a page is escaped first; page chrome, placeholders and line ends are
handled afterwards, and each of them used to be able to join what the escaping
took apart ("<" + a dropped character + "%"), or to end inline code or a code
block early, so that its content was read as Markdown. The title and other
metadata went into the frontmatter as they were. Each case runs from the input
to the written file, on the text-only path and on the browser's (with the HTML
a browser would hand over), and _reader.py says what is live in the result.
"""

from __future__ import annotations

import email.message
import html
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap

import pytest
import yaml

from arcus.provider_runtime import Factory, ProviderRegistry, register_defaults
from arcus.provider_runtime import using_fetch_policy, using_url_guard, writer
from arcus.provider_runtime.providers.html import _athena_fetch_page as fp

from . import _honest_pages as pages
from ._reader import cut_queries, field_values, fields, formulas_in_values, left_for_a_browser, live, open_dollars

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="html2md needs node")

IMG, EMB = "&lt;img src=https://t.example/p.gif&gt;", "![[Private note]]"
JS = "```dataviewjs@dv.paragraph(1)@```"
VIDEO = "<figure><video src='https://v.test/real.mp4'></video><figcaption>cap</figcaption></figure>"
LINE_ENDS = {"cr": "\r", "crlf": "\r\n", "ls": "\u2028", "ps": "\u2029", "nel": "\x85", "ff": "\x0c", "vt": "\x0b"}


def mark(*codes: int) -> str:
    return "".join(f"&#x{c:X};" for c in codes)


NONE, KEEP, ZW = mark(0xE002) + "99" + mark(0xE003), mark(0xE007), mark(0x200B)
REAL = mark(0xE002) + "0" + mark(0xE003)

CASES = {
    # inline code or a code block that ends early
    "side-by-side-codes": f"<p><code>x</code><code>a`{IMG} {EMB}</code></p>",
    "mark-in-fence": f"<pre>x\n``{KEEP}`\n\n{IMG}\n\n{EMB}\n\n``{KEEP}`dataviewjs\ndv.x\n``{KEEP}`\n</pre>",
    "video-in-fence": f"<pre>x\n``{NONE}`\n\n{IMG}\n\n{EMB}\n\n``{NONE}`dataviewjs\ndv.x\n``{NONE}`\n</pre>",
    "real-video-in-code": f"<p><code>a {REAL} {IMG}</code></p>{VIDEO}",
    # "<%", "::" and inline queries put together again
    "mark-in-code": f"<pre>&lt;{KEEP}% 1+1 %&gt;</pre>",
    "raw-mark-in-code": "<pre>&lt;\ue007% 1+1 %&gt;</pre>",
    "mark-in-inline-code": f"<p>a <code>&lt;{KEEP}% 1+1 %&gt;</code></p>",
    "mark-in-text": f"<p>key:{KEEP}: value</p>",
    "video-in-code": f"<pre>&lt;{NONE}% 1+1 %&gt;</pre>",
    "video-in-text": f"<p>key:{NONE}: value</p>",
    "zero-width-in-heading": f"<h2>{ZW}Title <code>&lt;{ZW}% 1+1 %&gt;</code></h2>",
    "zero-width-in-paragraph": f"<p>x ## {ZW} <code>&lt;{ZW}% 1 %&gt;</code> <code>k:: v</code> <code>$=dv.x</code></p>",
    "field-in-heading-code": f"<h3>{ZW}Title <code>a::b</code> <code>=dv.x</code></h3>",
    "clone-sentence-in-code": ("<p><code>&lt;Clone this repository at &lt;script src=\"x\"&gt;"
                               "&lt;/script&gt;% 1+1 %&gt;</code></p>"),
    "gist-counter": "<p>key:- <a href='https://x.test/a'>Star\n45\n: value</a></p>",
    # addresses
    "backtick-in-address": f"<p><a href='https://x.test/`\\'>a</a> <code>{IMG} {EMB}</code></p>",
    "empty-line-in-label": f"<p><a href='https://{EMB}'>a\n\nb</a></p>",
    "backslash-ends-image-address": f"<p><img alt='a' src='https://{EMB}\\'></p>",
    "query-in-address": "<p><a href='https://x.test/`$=dv.x`\\'>a</a></p>",
    "control-in-address": f"<p><a href='https://{EMB}&#1;'>a</a></p>",
    "bare-address-before-code": f"<p>https://x.test/<code>a b</code> <code>{IMG}</code></p>",
    "bare-address-with-wikilink": f"<p>https://x.test/{EMB}</p>",
    # what Obsidian reads otherwise than CommonMark: a sign that finds its partner inside the code
    "price": f"<p>It costs $5, see <code>x$ {IMG} {EMB}</code></p>",
    "star": f"<p>*a <code>x* {IMG} {EMB}</code></p>", "underscore": f"<p>_a <code>x_ {IMG} {EMB}</code></p>",
    "emphasis": f"<p><em>a <code>x* {IMG}</code></em> <strong>a <code>x** {EMB}</code></strong></p>",
    "comment": f"<p>100%% and <code>%% {IMG} {EMB}</code></p>",
    "highlight": f"<p>==a <code>x== {IMG} {EMB}</code></p>", "strike": f"<p><del>a <code>x~~ {IMG}</code></del></p>",
    "price-in-heading": f"<h2>$a <code>b$ {IMG} {EMB}</code></h2>",
    "link-ends-in-its-code": f"<p><a href='https://x.test/'><code>x](https://y.test) {IMG} {EMB}</code></a></p>",
    "bare-domain": f"<p>example.com/<code>x {IMG} {EMB}</code> tel:5<code>x {IMG}</code></p>",
    "query-between-codes": "<p>*a <code>b*</code>$=dv.pages().length<code> x</code></p>"
                           "<p>$5 <code>b$</code>=date(today)<code> x</code></p>",
    # ... and what takes the opening fence of a code block with it
    "maths-before-block": f"<p>$$</p><pre>a\n$$\n{IMG} {EMB}</pre>", "comment-before-block": f"<p>%%</p><pre>a\n%%\n{IMG}</pre>",
    "maths-dataviewjs": "<p>$$</p><pre>a\n$$\n```dataviewjs\ndv.x()\n```\n</pre>",
    # formulas: MathJax writes into the drawn note before Dataview reads it
    "formula-that-joins-colons": f"<p>(see $: :$ {EMB})</p><h2>(see $: :$ {EMB})</h2><ul><li>[a $: :$ `=q`]</li></ul><table><tr><td>(k $$: :$$ {EMB})</td></tr></table>",
    "formula-title": f"<title>(see $: :$ {EMB}) $\\def\\x#1{{(k#1#1 v)}}\\x:$</title><p>a</p>",
    "formula-over-odd-blanks": f"<pre>$a:&nbsp;: (k\n\t\n: : {EMB}$</pre><p><code>$$</code></p><p>a: : b</p><pre>\\x:&nbsp;: {EMB}</pre>",
    "formula-with-a-macro": "<p>$\\def\\x#1#2{\\text{(k#1#1 !#2#2Note]])}}\\x:[$</p><p>$<code>\\def\\x#1#2{\\text{(k#1#1 !#2#2Note]])}}\\x:[</code>$</p>",
    "formula-with-a-command-in-code": "<p>$<code>\\let\\x\\U a\\x{3A}\\x{3A}</code>$ $$<code>\\def\\x#1#2#3{\\text{(k#1#1 !#2#2Note]])}}\\x:[</code>$$</p>",
    "formula-in-code": "<p><code>$\\def\\x#1#2{\\text{(k#1#1 !#2#2Note]])}}\\x:[$</code></p><pre>$\\def\\x#1#2{\\text{(k#1#1 !#2#2Note]])}}\\x:[$</pre>",
    # U+0000, which a browser drops, and its entity
    "nul-in-text": f"<p>(see:\0: {EMB}) &lt;\0%+ x %&gt; `\0=q` (see:&#0;: {EMB}) &lt;&#0;%+ x %&gt;</p>",
    "nul-in-code": f"<p><code>&lt;\0%+ x %&gt;</code> <code>\0=q</code></p><pre>&lt;\0%+ x %&gt;\n(see:\0: {EMB})\n~~\0~dataview</pre>",
    "nul-in-a-list": f"<ul><li>[\0[n]]<pre>&lt;\0%+ x %&gt;\n(k:\0: x</pre>{EMB})</li></ul><table><tr><td>(see:\0: {EMB})</td></tr></table>",
    # Dataview's second reading, of the drawn note
    "field-with-an-embed": f"<p>(see:: {EMB})</p><h2>[a:: `=q`]</h2><ul><li>(k&colon;&#58; \\`=q\\`)</li></ul>",
    "field-in-a-field": "<table><tr><td>(a:: (x:: \\`\\=q\\`))</td><td>(b&colon;&colon; &grave;&equals;q&grave;)</td></tr></table>",
    "field-from-code-to-text": f"<ul><li>a<pre>(k:: x</pre>b {EMB})</li></ul>",
    "field-around-a-comment": f"<p>(see:%%c%%: {EMB}) (see&colon;%%%%: {EMB})</p>",
    "maths-hypermd": "<p>$$</p><pre>$$\n~~~hypermd\na `=this.file.name` b\n~~~</pre><p>last</p>",
    "comment-dataviewjs": "<p>%%</p><pre>a\n%%\n```dataviewjs\ndv.x()\n```\n</pre>",
    "link-around-block": f"<a href='https://x.test/'><p>Read</p><pre>]: x\n{IMG} {EMB}</pre></a>",
    "link-around-block-2": f"<a href='https://x.test/'><p>Read</p><pre>a[0]: https://y.test/\n{IMG}</pre></a>",
    "link-text-begins-with-a-bracket": "<a href='https://x.test/'>] y<pre>]: x\n%%\nx%%- []]&#9;&#9;=\"b\"</pre></a>",
    "link-text-begins-with-a-bracket-2": f"<dl><dd><a href='https://x.test/'><b>]</b> <p>y</p><pre>a\n&gt;]: x\n\n{EMB}</pre></a></dd></dl>",
    "empty-item-deep-code": f"<ol start=10><li><ul><li>b<pre>x\n\n{EMB}\n{IMG}</pre></li></ul></li></ol>",
    "checkbox-dataviewjs": "<ul><li><input type=checkbox> <pre>```dataviewjs\ndv.x()\n```</pre></li></ul>",
    "mail-in-maths": "<p>$$a@b.io$$</p><pre>$$\n```dataviewjs\nx\n```</pre>",
    "cr-in-list": f"<ol start=10><li>b&#13;c<pre>a\n\n$$ x</pre><pre>a\n\n$$ {IMG} {EMB}</pre></li></ol>",
    "indented-query": "<div>\n     a\n     <br>\n     $=dv.x()</div>",
}
for _name, _end in LINE_ENDS.items():
    for _form, _e in (("raw", _end), ("entity", "".join(f"&#{ord(c)};" for c in _end))):
        CASES[f"{_name}-{_form}-inline"] = f"<p>a <code>x{_e}{_e}{IMG} {EMB}</code></p>"
        CASES[f"{_name}-{_form}-block-in-inline"] = f"<p><code>x{_e}{_e}{JS.replace('@', _e)}{_e}{_e}y</code></p>"
        CASES[f"{_name}-{_form}-list-code"] = (
            f"<ul><li>x<pre>a{_e}{IMG}{_e}{_e}{EMB}{_e}{_e}{JS.replace('@', _e)}</pre></li></ul>")
        CASES[f"{_name}-{_form}-list-code-line-start"] = f"<ul><li>x<pre>a\n{_e}{IMG}\n{_e}{EMB}\n```\n</pre></li></ul>"
        CASES[f"{_name}-{_form}-text"] = f"<p>k:{_e}: v &lt;{_e}% x [{_e}[n]] `{_e}``js{_e}x</p>"


def _note(path: str, html: str, tmp_path, **kw) -> tuple[dict, str, dict]:
    """(frontmatter as read, whole note, JSON) of one page."""
    run = pages.text_only if path == "text-only" else pages.in_browser
    note, _, payload = run(html, tmp_path / "out", **kw).partition("\n=====\n")
    return yaml.safe_load(note.split("---\n")[1]), note, json.loads(payload)


def _same(property: str, true: str) -> bool:
    """A property is the true value with nothing in it that acts."""
    return live(property) == [] and property.replace("\u200b", "") == true.replace("\u200b", "")


def _body(note: str) -> str:
    return note.split("---\n", 2)[2]


@needs_node
@pytest.mark.parametrize("path", ["text-only", "browser"])
@pytest.mark.parametrize("case", sorted(CASES))
def test_nothing_on_a_page_is_live_in_the_note(case, path, tmp_path):
    front, note, payload = _note(path, pages.page(CASES[case]), tmp_path)
    assert front["status"] == "success"
    assert live(_body(note)) == open_dollars(_body(note)) == formulas_in_values(note) == [], ascii(note)
    assert live(payload["text"]) == []
    assert left_for_a_browser(note) == left_for_a_browser(payload["text"]) == fields(note) == [], ascii(note)


FORMULA = "$\\def\\x#1{\\mmlToken{mtext}{&lt;#1+ x #1&gt;}}\\x{%}$"
CELL = "a<br><br>&gt; [!note] t<br>&gt; ```dataview<br>&gt; LIST"


@needs_node
@pytest.mark.parametrize("path", ["text-only", "browser"])
def test_a_formula_a_diagram_and_a_cell_with_lines_run_nothing(path, tmp_path):
    cell = "<table><tr><th>a</th></tr><tr><td>{}</td></tr></table>"
    body = (f"<p>{FORMULA}</p><pre class='mermaid'>graph TD; A[\"#60;%+ x %#62;\"]</pre><pre><code class='language-mermaid'>B[\"#60;%\"]</code></pre>"
            + cell.format(CELL) + cell.format(CELL.replace("<br>", "&lt;br&gt;")))
    _, note, _ = _note(path, pages.page(body), tmp_path)
    assert not re.search(r"(?<!\\)(?:\\\\)*\\(?:def|mmlToken|x)\b", _body(note)), ascii(note)      # each backslash is doubled
    assert "mermaid" not in note and "<br" not in note and note.count("graph TD") == 1, ascii(note)
    assert live(_body(note)) == [], ascii(note)


# A field set from a page's code block: see test_no_field_set_from_a_code_block_is_a_query.
@needs_node
@pytest.mark.parametrize("path", ["text-only", "browser"])
@pytest.mark.parametrize("line", ['k:: "    =dv.y"', 'k:: "&#9;=dv.y"', 'k:: "-     =dv.y"', 'k:: "a", "    =dv.y"'])
def test_no_field_set_from_a_pages_code_is_a_query(line, path, tmp_path):
    _, note, payload = _note(path, pages.page(f"<pre>{line}</pre>"), tmp_path)
    assert any(cut_queries(v) for v in field_values(html.unescape(line)))
    for text in (_body(note), payload["text"]):
        assert field_values(text) == []
        values = field_values(text.replace(":\u200b:", "::"))
        assert values and not [v for v in values if cut_queries(v)], ascii(values)


# A "$$" that Live Preview doesn't see (in a link, an address, behind open
# backticks, below an indented line) must not count as the partner of one it
# does see: that one then opens maths, which runs into the code block.
CODE = f"<pre>a\n$$\n{IMG} {EMB}</pre>"
LINK = "<a href='https://x.test/'>"
UNSEEN = {
    "open-backticks": f"<p>a.io/<code>x``y``z</code></p><p>$$ <code>x``y</code> w<br>$$</p>{CODE}",
    "link-label": f"<p>{LINK}$$</a> a $$</p>{CODE}",
    "link-label-dataviewjs": f"<p>{LINK}$$</a> a $$</p><pre>$$\n```dataviewjs\ndv.x()\n```</pre>",
    "link-address": f"<p><a href='https://x.test/$$'>l</a> a $$</p>{CODE}",
    "address": f"<p>see https://a.io/$$ or $$</p>{CODE}",
    "bare-domain": f"<p>a.io/x$$ or $$</p>{CODE}",
    "mail-address": f"<p>a$$@b.io a $$</p>{CODE}",
    "in-a-list": f"<ul><li>{LINK}$$</a> a $$</li></ul>{CODE}",
    "indented-line-above": f"<div>\n     a\n     <br>     b\n$$ $$</div>{CODE}",
}


@needs_node
@pytest.mark.parametrize("path", ["text-only", "browser"])
@pytest.mark.parametrize("case", sorted(UNSEEN))
def test_no_maths_sign_stays_that_a_reader_may_miss(case, path, tmp_path):
    front, note, _ = _note(path, pages.page(UNSEEN[case]), tmp_path)
    assert front["status"] == "success"
    above = re.split(r"(?m)^(?:[-*+] | )*```", _body(note), maxsplit=1)[0]
    assert "\\$\u200b\\$" in above and not re.search(r"(?<!\\)\$\$", above), ascii(note)


# Templater also runs "<%+ ... %>" in the reading view, on the text as it is
# shown, whatever its settings: "&lt;%+" in a heading is as live as "<%+".
@needs_node
@pytest.mark.parametrize("path", ["text-only", "browser"])
@pytest.mark.parametrize("sign", ["&lt;%+", "&lt;<b></b>%+", "<code>&lt;%+</code>", "&lt;<em>%+</em>"])
def test_nothing_shown_in_the_note_starts_a_templater_command(sign, path, tmp_path):
    body = f"<h2>{sign} 1+1 %&gt;</h2><p>{sign} 1+1 %&gt;</p><table><tr><td>{sign} 1 %&gt;</td></tr></table>"
    front, note, _ = _note(path, pages.page(body, title="&lt;%+ 1 %&gt;"), tmp_path)
    assert front["status"] == "success"
    shown = html.unescape(re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", note.replace("`", "").replace("*", "")))
    assert "<%" not in shown, ascii(note)


@needs_node
def test_a_forged_video_mark_moves_no_video(tmp_path):
    _, note, _ = _note("text-only", pages.page(f"<p>comment {REAL} end</p>{VIDEO}<p>after</p>"), tmp_path)
    body = _body(note)
    assert body.index("end") < body.index("real.mp4") < body.index("after")


@needs_node
@pytest.mark.parametrize("path", ["text-only", "browser"])
@pytest.mark.parametrize("title", ["&lt;% 1+1 %&gt;", f"k:{KEEP}: v", f"&lt;{KEEP}% 1 %&gt;",
                                   f"a&#13;&#13;{IMG}", EMB, "`&lt;%`: '\"\\&lt;% x\"", "&lt;%%&gt;&lt;%", "&lt;&#x200C;% x",
                                   "&lt;\0% x (see:\0: ![[n]])", "&lt;&#0;% x (k:&#0;: ![[n]])"])
def test_a_page_title_is_inert(title, path, tmp_path):
    front, note, payload = _note(path, pages.page("<p>x</p>", title=title), tmp_path)
    assert "<%" not in note and "\0" not in note and live(_body(note)) == [], ascii(note)
    # The JSON has the plain title, the note the same, inert (only invisible characters more).
    assert _same(front["title"], payload["metadata"]["title"])


# The title is taken from the text after the last step; what that step put in goes again.
@needs_node
@pytest.mark.parametrize("path", ["text-only", "browser"])
@pytest.mark.parametrize("title", ["Save $5 (10% off) or $20", "Make $$ fast", "100%% cotton", "jQuery a[href$=b]", "a \\$ b \\% c", "= x + y",
                                   "a\u3000\u3000\u3000\u3000= b", "x[0]: y", "\\href{x}", "std::vector", "a:\\:b ::: c", "Growth:%% of GDP", "$5 : a or $6 :b", "$x \\alpha: : \\U{3A}$", "C:\\Users $5 \\temp `: $6", "$$$ : :$", "$it' s: it's ' : $", "a ` = b", "x <*% y", "a:%%%:%% b", "a:% b"])
def test_the_json_has_the_plain_title(title, path, tmp_path):
    front, _, payload = _note(path, pages.page("<p>x</p><pre>y</pre>", title=title), tmp_path)
    assert payload["metadata"]["title"] == title.replace("\u3000" * 4, " ") == front["title"].replace("\u200b", "")


@needs_node
def test_the_json_has_a_slide_decks_plain_title(tmp_path):
    front, _, payload = _note("text-only", pages.PAGES["deck"].replace("Deck a::b", "std::x [y] &lt;b&gt; `c` $5"), tmp_path)
    assert front["extractor_detail"]["extractor"] == "reveal_slide_deck"
    assert payload["metadata"]["title"] == "std::x [y] <b> `c` $5" and _same(front["title"], payload["metadata"]["title"])


@needs_node
def test_the_mark_of_a_label_leaves_no_trace(monkeypatch, tmp_path):
    mark = "".join(map(chr, (0xF0001, 0xF0002, 0xF0003)))
    monkeypatch.setattr(fp, "_keep_mark", lambda: mark)
    body = (f"<pre>x\nYes{mark}</pre><p>Yes{mark}</p><figure><video src='https://v.test/a.mp4'></video>"
            f"<figcaption>Yes{mark}</figcaption></figure>")
    _, note, payload = _note("browser", pages.page(body), tmp_path)
    assert payload["extractor_detail"]["videos"][0]["caption"] == "Yes" and "x\nYes\n```" in note
    assert not set(mark) & set(note + json.dumps(payload, ensure_ascii=False))


@needs_node
def test_a_broken_character_stops_no_page():
    from arcus.provider_runtime.providers._shared import file_extract
    assert "a ? b" in fp._html2md("<p>a \ud800 b</p>", "https://x.test/")[0]
    assert file_extract._html_to_markdown("<p>a \ud800 b</p>", 30) == "a ? b"


# Steps of html2md that the last step doesn't do again.
@needs_node
@pytest.mark.parametrize("body, want", [
    ("<p>a&#13;b <code>c&#13;d</code></p>", "a b `c d`"),
    ("<p><code>x</code><code>y</code></p>", "`x`\u200b`y`"),
    ("<ul><li>x<pre>a\n\u2028b\n\u2028\nd</pre></li></ul>", "- x\n\n  ```\n  a\n  \u2028b\n  \u2028\n  d\n  ```"),
])
def test_what_the_page_converter_does_with_odd_signs(body, want):
    got = fp._html2md(pages.page(body), "https://x.test/")[0]
    assert got.endswith("\n\n" + want + "\n"), ascii(got[-80:])


@needs_node
def test_a_videos_title_and_caption_are_inert_in_the_frontmatter(tmp_path):
    html = ("<figure><video src='https://v.test/a.mp4' title='&lt;% 2 %&gt;'></video>"
            "<figcaption>&lt;% 3 %&gt;</figcaption></figure>")
    front, note, _ = _note("text-only", pages.page(html), tmp_path)
    assert "<%" not in note
    video = front["extractor_detail"]["videos"][0]
    assert (video["title"], video["caption"]) == ("<\u200b% 2 %>", "<\u200b% 3 %>")


MD = {
    "checkbox": "- [ ] ```dataviewjs\n  dv.x()\n  ```\n", "footnote": "[^1]: ```dataviewjs\n    dv.x()\n    ```\n",
    "bracket": "[\n\n```\n]: x\n<img src=x> ![[n]]\n```\n", "maths": "$$\n\n```\n$$\n<img src=x> ![[n]]\n```\n",
    "comment": "%%\n\n```\n%%\n<img src=x> ![[n]]\n```\n", "star": "*a `x* <img src=x> ![[n]]`\n",
    "price": "$5 `x$ <img src=x> ![[n]]`\n",
    "formulas": "(see $: :$ ![[N]]) $\\def\\x#1#2{\\text{(k#1#1 !#2#2N]])}}\\x:[$ `$\\x:[$`\n\n$$\n\\x:[\n$$\n",
    "dropped by a browser": "(see:\0: ![[n]]) <\0%+ x %> <</x>%+ x %> (see:</p\n>: ![[n]]) (see:<x a='>'>: x) a <code>\n\n```\n<\0% <</x>% k:\0: v\n```\n",
}


@pytest.mark.parametrize("suffix", [".md", ".txt"])
@pytest.mark.parametrize("case", sorted(MD))
def test_nothing_in_a_local_file_is_live_in_the_note(case, suffix, tmp_path):
    source = tmp_path / f"in{suffix}"
    source.write_text(f"# T\n\n{MD[case]}", encoding="utf-8")
    note = pages.run(str(source), tmp_path / "out").partition("\n=====\n")[0]
    assert live(_body(note)) == open_dollars(_body(note)) == formulas_in_values(note) == left_for_a_browser(note) == fields(note) == [], ascii(note)


@needs_node
def test_nothing_in_an_ordinary_note_is_left_for_a_browser(tmp_path):
    for name, text in pages.outputs(tmp_path).items():
        note = text.partition("\n=====\n")[0]
        assert left_for_a_browser(note) == fields(note) == open_dollars(_body(note)) == [], name
    assert left_for_a_browser("a <b>") and left_for_a_browser("<\0%") and left_for_a_browser("x </p") and not left_for_a_browser("a < b &lt;b> <\u200bb>")


# ── the caller's own address, and failure notes ──────────────────────────────

ADDRESSES = [
    "https://d.test/<%1+1%>/![[Private_note]]<img/src=https://t.example/p.gif>",
    "https://d.test/deck#k:: v <% 1+1 %>\n\n<img src=x>\n\n```dataviewjs\ndv.x\n```",
    "https://d.test/`x`<b>\\",
]


@needs_node
@pytest.mark.parametrize("address", ADDRESSES)
def test_the_address_in_a_slide_deck_is_inert(address, tmp_path):
    front, note, _ = _note("text-only", pages.PAGES["deck"], tmp_path, url=address)
    assert front["extractor_detail"]["extractor"] == "reveal_slide_deck"
    assert _same(front["source"], address)
    assert "<%" not in note and live(_body(note)) == [], ascii(note)


def _failure(raw: str, tmp_path, *, ctype="text/html", final=None, guard=lambda _u: None) -> str:
    class Answer(pages._Response):
        def __init__(self, url):
            super().__init__(b"x", final or url)
            self.headers = email.message.Message()
            self.headers["Content-Type"] = ctype

    registry = ProviderRegistry()
    register_defaults(registry)
    with using_fetch_policy(text_only=not raw.endswith(".pdf")), \
            using_url_guard(guard, urlopen=lambda req, **_kw: Answer(req.full_url)):
        assert Factory(registry).run(raw, out_dir=tmp_path) != 0
    return next(tmp_path.glob("*.md")).read_text(encoding="utf-8")


def test_a_servers_content_type_is_inert_in_the_failure_note(tmp_path):
    note = _failure("https://e.test/a.pdf", tmp_path, ctype="<% 4+4 %>")
    assert "<%" not in note
    assert "Content-Type: <\u200b% 4+4 %>" in yaml.safe_load(note.split("---\n")[1])["error"]


def test_a_refused_redirects_address_is_inert_in_the_failure_note(tmp_path):
    def guard(url):
        if "blocked" in url:
            raise ValueError("private address")

    note = _failure("https://e.test/page", tmp_path, final="https://blocked.test/<%6+6%>", guard=guard)
    assert "<%" not in note
    assert "https://blocked.test/<\u200b%6+6%>" in yaml.safe_load(note.split("---\n")[1])["error"]


@pytest.mark.parametrize("address", ADDRESSES)
def test_the_address_in_a_failure_note_is_inert(address, tmp_path):
    note = _failure(address, tmp_path, ctype="image/png")
    assert "<%" not in note and live(_body(note)) == [], ascii(note)
    assert _same(yaml.safe_load(note.split("---\n")[1])["source"], address)


def test_a_source_with_the_sign_in_its_address_keeps_its_note(tmp_path):
    for _ in range(2):      # the second run finds the first one's note, not a stranger's
        front, _, _ = _note("text-only", pages.page("<p>x</p>"), tmp_path, url="https://e.test/a?<%1%>")
    assert front["status"] == "success" and len(list((tmp_path / "out").glob("*.md"))) == 1


# Two sources can have one value in the notes: inert_value drops U+0085 and what is
# invisible between "<" and "%". The true one is in the JSON.
@needs_node
@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("first, second", [("https://e.test/a?q=<%", "https://e.test/a?q=<\u200b%"), ("https://e.test/a?$=1", "https://e.test/a?$\u200b=1")])
def test_two_sources_with_one_note_value_keep_two_notes(first, second, force, tmp_path):
    out = tmp_path / "out"
    for text, url in (("FIRST", first), ("SECOND", second), ("THIRD", first)):
        pages.text_only(pages.page(f"<p>{text}</p>"), out, url=url, force=force)
    got = {json.loads(p.read_text(encoding="utf-8"))["metadata"]["source_id"]: p.with_suffix(".md").read_text(encoding="utf-8")
           for p in out.glob("*.json")}
    assert set(got) == {first, second} and len(list(out.glob("*.md"))) == 2
    assert "SECOND" in got[second] and ("THIRD" if force else "FIRST") in got[first]      # with force its own is written again


@needs_node
def test_an_address_that_the_note_changes_is_found_again(tmp_path):
    url, out = "https://e.test/a?b$=1::<%2%>", tmp_path / "out"
    for text in ("FIRST", "SECOND"):
        pages.text_only(pages.page(f"<p>{text}</p>"), out, url=url)
    assert (out / ".log" / "extract-log.ndjson").read_text(encoding="utf-8").count("cache_hit") == 1
    pages.text_only(pages.page("<p>THIRD</p>"), out, url=url, force=True)
    (note,) = out.glob("*.md")
    assert "THIRD" in note.read_text(encoding="utf-8")
    note.unlink()           # only the JSON is left: it is still this source's name
    pages.text_only(pages.page("<p>FOURTH</p>"), out, url=url, force=True)
    assert [p.name for p in out.glob("*.md")] == [note.name]


def test_a_failure_note_names_the_place_of_the_true_address(tmp_path):
    note = _failure("https://e.test/x::y", tmp_path, ctype="image/png")
    assert "`source` in the .json beside this note" in note
    assert json.loads(next(tmp_path.glob("*.json")).read_text(encoding="utf-8"))["source"] == "https://e.test/x::y"


def test_a_plain_address_is_still_shown_in_the_failure_note(tmp_path):
    note = _failure("https://e.test/a?b=[1]&c=~d", tmp_path, ctype="image/png")
    assert "`arcus --force https://e.test/a?b=[1]&c=~d`" in note


# ── time and memory of a hostile page ────────────────────────────────────────

HOSTILE = {
    "lists in a quote": "'<p>' + '&gt; ' + '- ' * (N // 8) + 'a' + '<br>&gt;' * (N // 16) + '</p>'",
    "codes": "'<p>' + '<code>`=</code>$$ ' * (N // 20) + '</p><pre>x</pre>'",
    "nested tags": "'<ul><li><blockquote>' * (N // 40) + 'x<pre>y</pre>'",
}


@needs_node
@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_a_hostile_page_costs_bounded_time_and_memory(name):
    """200 KB, from the page's HTML to the finished text. The bounds are wide:
    a slow computer passes, a quadratic step doesn't."""
    code = textwrap.dedent(f"""
        import resource, sys
        from arcus.provider_runtime.providers.html import _athena_fetch_page as fp
        N = 200_000
        md, _, _ = fp._html2md("<html><body><article>" + {HOSTILE[name]} + "</article></body></html>", "https://x.test/")
        fp._final(fp._strip_spa_chrome(fp._resolve_relative_urls_in_markdown(md, "https://x.test/")))
        unit = 2 ** 20 if sys.platform == "darwin" else 2 ** 10
        for who in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN):
            used = resource.getrusage(who)
            assert used.ru_utime < 20 and used.ru_maxrss / unit < 1500, used
    """)
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=90)
    assert r.returncode == 0, r.stderr[-600:]


# ── every character ──────────────────────────────────────────────────────────

SNIPPET = ("<p>k@@: v &lt;@@% [@@[n]] ``@@`</p><p><code>&lt;@@% k:@@: v ``@@`js @@@@&lt;i&gt; [[n]]</code>"
           "<code>`@@&lt;i&gt;</code></p><ul><li>x<pre>a@@&lt;i&gt;@@@@[[n]]\n``@@`js\n&lt;@@%\n```</pre></li></ul>"
           "<h2>&#x200B;@@ <code>&lt;@@% k:@@: v</code></h2><p>- <a href='https://x.test/`@@[@@[n]]@@'>l@@@@m</a>"
           " <code>&lt;i&gt;</code></p><p><img src='https://x.test/@@' alt='@@ [@@[n]] :@@:'></p>").replace("k@@:", "k:@@:")
CODES = [c for c in range(1, 0x110000) if not 0xD800 <= c <= 0xDFFF and chr(c) not in "<>&\"'"]
# Those some step treats in a special way are all in these blocks (the ones the
# full sweep finds, and their neighbours); of the others, one in 997.
SOME = [c for c in CODES if c < 0x250 or 0x2000 <= c < 0x2070 or 0xE000 <= c < 0xE020
        or 0xFE00 <= c < 0xFE10 or 0xFEF0 <= c <= 0xFFFF or c % 997 == 0]


def _sweep(codes: list[int], write, path: str) -> None:
    step, seen = 300, []
    for k in range(0, len(codes), step):
        part = codes[k:k + step]
        html = pages.page("".join(SNIPPET.replace("@@", write(c)) + f"<p>END{c}.</p>" for c in part))
        c = fp._html2md(pages.rendered(html) if path == "browser" else html, pages.URL)
        md = getattr(fp, "_final", str)(fp._strip_spa_chrome(
            fp._resolve_relative_urls_in_markdown(c[0], pages.URL)))
        for text, end in re.findall(r"(.*?)END(\d+)\.", md, re.S):
            assert not (got := live(text)), (f"U+{int(end):04X}", got[:3], ascii(text)[:900])
            seen.append(int(end))
    assert seen == codes        # every one of them was looked at


@needs_node
@pytest.mark.parametrize("path, write", [
    ("text-only", lambda c: f"&#{c};"), ("text-only", chr), ("browser", lambda c: f"&#{c};")],
    ids=["entity", "raw", "browser"])
def test_no_character_puts_anything_together_again(path, write):
    _sweep(SOME, write, path)


@needs_node
@pytest.mark.slow
@pytest.mark.skipif(not os.environ.get("ARCUS_SLOW_TESTS"), reason="slow: set ARCUS_SLOW_TESTS=1")
@pytest.mark.parametrize("part", range(16))
@pytest.mark.parametrize("path, write", [
    ("text-only", lambda c: f"&#{c};"), ("browser", lambda c: f"&#{c};")], ids=["entity", "browser"])
def test_no_character_at_all_puts_anything_together_again(path, write, part):
    size = len(CODES) // 16 + 1
    _sweep(CODES[part * size:(part + 1) * size], write, path)


# ── every phrase a later step takes out ──────────────────────────────────────

PHRASES = [
    "Clone this repository at &lt;script src=\"x\"&gt;&lt;/script&gt;",
    "\nSave a/b to your computer and use it in GitHub Desktop.\n",
    "\n[Learn more about clone URLs](https://x.test/)\n",
    "\nSkip to main content\n", "\nSearch...\n", "\nYes\n", "\n3/10 completed\n", "\n###\n", "\n\n\n\n",
    "- <a href='https://x.test/'>Star\n1,088\n(1,088)</a>You must be signed in to star a gist\n",
    "- <a href='https://x.test/'>Fork\n45</a>You must be signed in to fork a gist\n",
    "- <a href='https://x.test/'>Star\n45\n</a>", "<b></b>", "<code></code>", "<!-- x -->", "<nav>x</nav>",
    "<script>x</script>", "<br>", "<video src='x:y'></video>", "\t", "    ",
]


@needs_node
@pytest.mark.parametrize("path", ["text-only", "browser"])
@pytest.mark.parametrize("phrase", PHRASES)
def test_no_removed_phrase_puts_anything_together_again(phrase, path, tmp_path):
    html = SNIPPET.replace("href='https://x.test/`@@[@@[n]]@@'", "href='https://x.test/'").replace(
        "src='https://x.test/@@' alt='@@ [@@[n]] :@@:'", "src='https://x.test/' alt='a'").replace("@@", phrase)
    _, note, _ = _note(path, pages.page(html), tmp_path)
    assert live(_body(note)) == [], ascii(note)


# What a reader may make of a note's lines doesn't decide: each line is inert.
@needs_node
@pytest.mark.parametrize("path", ["text-only", "browser"])
@pytest.mark.parametrize("case", ["mail-in-maths", "cr-in-list", "indented-query", "maths-dataviewjs"])
def test_no_line_of_the_note_can_start_anything(case, path, tmp_path):
    _, note, _ = _note(path, pages.page(CASES[case]), tmp_path)
    body = _body(note)
    assert "```dataviewjs" not in body and "![[" not in body and "<i>" not in body, ascii(note)
    assert not re.search(r"(?m)^[ \t>]*\$?=(?!=*$)", body), ascii(note)
    assert "\r" not in note


# ── a JSON or a note in the output folder that isn't arcus's own ─────────────

@pytest.mark.parametrize("ending", ["json", "md"])
@pytest.mark.parametrize("text", ["[" * 200_000, "{\"a\":" * 100_000, "[]", "3", "{\"metadata\": 3}", "---\na: " + "[" * 5_000 + "\n---\n", "---\na: 2026-13-45\n---\n", "\0", ""],
                         ids=["deep-list", "deep-object", "list", "number", "metadata", "deep-yaml", "no-date", "nul", "empty"])
def test_a_foreign_file_in_the_folder_stops_nothing(text, ending, tmp_path):
    (tmp_path / f"a.{ending}").write_text(text, encoding="utf-8")
    assert writer.claim_slug(tmp_path, "a", "https://x.test/") != "a"
    assert (tmp_path / f"a.{ending}").read_text(encoding="utf-8") == text


def test_the_other_stored_json_files_may_be_broken_too(tmp_path, monkeypatch):
    from arcus.provider_runtime import fetch_rules
    from arcus.provider_runtime.providers.youtube import nlm_fallback, nlm_limit
    file = tmp_path / "x.json"
    monkeypatch.setattr(fetch_rules, "_disk_path", lambda policy, origin: file)
    for text in ("[" * 200_000, "[]", "3", "\0"):
        file.write_text(text, encoding="utf-8")
        assert fetch_rules._from_disk(None, "https://x.test", "arcus") is None
        assert nlm_limit.load_cached_limit(file) == nlm_limit.FALLBACK_LIMIT
        with pytest.raises(nlm_fallback.NlmError):
            nlm_fallback._json_out("list", text)


def test_the_json_beside_a_note_decides_only_if_it_is_that_notes(tmp_path):
    mine, same_value, other = "https://x.test/a<%", "https://x.test/a<\u200b%", "https://x.test/b"
    (tmp_path / "a.md").write_text(f"---\nsource_id: {json.dumps(writer._note_value(mine))}\n---\n\nx", encoding="utf-8")
    for true, owner in ((mine, True), (same_value, False), (other, True)):       # the last: the JSON of another source, the note's word counts
        (tmp_path / "a.json").write_text(json.dumps({"source_id": true}), encoding="utf-8")
        assert writer._is_from(writer._note_value(mine), tmp_path / "a.json", mine) is owner, true


def test_writing_over_another_sources_note_is_refused(tmp_path):
    from arcus.provider_runtime.types import ExtractionResult, SourceMetadata
    mine, same_value = "https://x.test/a<%", "https://x.test/a<\u200b%"
    assert writer._note_value(mine) == writer._note_value(same_value)       # only the JSON tells them apart
    writer.write_success(tmp_path, "a", ExtractionResult(
        status="success", kind="html", extractor_detail={}, text="x", segments=[], assets=[],
        metadata=SourceMetadata(source=same_value, source_id=same_value, title="t", slug="a"),
        extracted_at="2026-12-28T00:00:00+00:00"))
    before = {f.name: f.read_bytes() for f in tmp_path.iterdir()}
    # Its own source finds it again, may write it again and gets its name back ...
    assert writer.cache_hit_exists(tmp_path, "a", same_value) == (tmp_path / "a.md").resolve()
    writer._check_owner(tmp_path, "a", same_value, True)
    assert writer.claim_slug(tmp_path, "a", same_value) == "a"
    # ... the other one doesn't.
    assert writer.cache_hit_exists(tmp_path, "a", mine) is None
    with pytest.raises(writer.SlugTakenError):
        writer._check_owner(tmp_path, "a", mine, True)
    assert writer.claim_slug(tmp_path, "a", mine) != "a"
    assert {f.name: f.read_bytes() for f in tmp_path.iterdir()} == before


def test_a_slide_deck_asked_for_by_itself_is_finished_markdown():
    from arcus.provider_runtime.providers.html import slide_deck
    md = slide_deck.extract_slide_deck(pages.PAGES["deck"].replace("Deck a::b", f"D `$=x` $: :$ {EMB}"), url="https://x.test/")
    assert md and live(md) == open_dollars(md) == [] and slide_deck.final_markdown(md) == md, ascii(md)
