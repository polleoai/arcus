"""Nested and ordered lists keep their structure.

A nested list used to merge its parent item with the first child ("- onea")
and lose its depth, and an <ol> came out as "-" bullets. Now a child list is
indented under its parent item (by the parent marker's width), an <ol> is
numbered ("1.", honouring start, value and reversed), and mixed ul/ol nesting
is kept. Every path that reads a web list as text is covered: html2md, the
plain-text fallback, reveal.js slide decks and the EPUB fallback without pandoc.
"""

from __future__ import annotations

import resource
import shutil
import subprocess
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from arcus.provider_runtime.providers._shared import file_extract as fe
from arcus.provider_runtime.providers.html import _athena_fetch_page as fp
from arcus.provider_runtime.providers.html import slide_deck as sd

HTML2MD = Path(fp.__file__).with_name("html2md.mjs")
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="html2md needs node")
BASE = "https://ex.test/page"

NESTED = "<ul><li>one<ul><li>a</li><li>b</li></ul></li><li>two</li></ul>"
NESTED_MD = "- one\n  - a\n  - b\n- two"
MIXED = "<ol start=\"2\"><li>Step<ul><li>detail</li></ul></li><li>Next</li></ol>"
MIXED_MD = "2. Step\n   - detail\n3. Next"


def _page(middle: str) -> str:
    return ("<html><head><title>T</title></head><body><main><h1>Heading</h1>"
            "<p>Intro paragraph.</p>" + middle + "<p>After paragraph.</p></main></body></html>")


def _md(html: str) -> str:
    r = subprocess.run(["node", str(HTML2MD), "--base-url", BASE], input=html,
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout


# ── html2md ─────────────────────────────────────────────────────────────────


@needs_node
def test_a_child_list_is_indented_under_its_parent_item():
    md = _md(_page(NESTED))
    assert "Intro paragraph.\n\n" + NESTED_MD + "\n\nAfter paragraph." in md, md


@needs_node
def test_an_ordered_list_is_numbered():
    md = _md(_page("<ol><li>first</li><li>second</li></ol>"))
    assert "1. first\n2. second" in md, md


@needs_node
def test_mixed_nesting_and_start():
    md = _md(_page(MIXED))
    assert MIXED_MD in md, md


@needs_node
def test_value_and_reversed():
    md = _md(_page('<ol><li value="10">a</li><li>b</li></ol><ol reversed><li>x</li><li>y</li><li>z</li></ol>'))
    assert "10. a\n11. b" in md, md
    assert "3. x\n2. y\n1. z" in md, md


@needs_node
def test_server_html_with_implied_end_tags():
    md = _md(_page("<ul><li>one<li>two<ul><li>a<li>b</ul><li>three</ul>"))
    assert "- one\n- two\n  - a\n  - b\n- three" in md, md


@needs_node
def test_deep_ordered_parents_indent_by_marker_width():
    md = _md(_page('<ol start="9"><li>nine</li><li>ten<ol><li>inner<ul><li>leaf</li></ul></li></ol></li></ol>'))
    assert "9. nine\n10. ten\n    1. inner\n       - leaf" in md, md


@needs_node
def test_paragraphs_and_text_after_a_child_list_stay_in_the_item():
    md = _md(_page("<ul><li><p>first para</p><p>second para</p></li>"
                   "<li>one<ul><li>a</li></ul>tail</li><li>next</li></ul>"))
    assert "- first para\n\n  second para\n- one\n  - a\n\n  tail\n- next" in md, md


@needs_node
def test_source_line_breaks_do_not_loosen_a_nested_list():
    md = _md(_page("<ol>\n<li>fruits\n<ul>\n<li>apple</li>\n<li>banana</li>\n</ul>\n</li>\n<li>veg</li>\n</ol>"))
    assert "1. fruits\n   - apple\n   - banana\n2. veg" in md, md


@needs_node
def test_a_code_block_in_an_item_is_indented_with_it():
    md = _md(_page("<ol><li>Run:<pre>make\n  test</pre>then check.</li><li><pre>only code</pre></li></ol>"))
    assert "1. Run:\n\n   ```\n   make\n     test\n   ```\n\n   then check.\n2.\n   ```\n   only code\n   ```" in md, md


@needs_node
def test_inline_markup_in_items_is_kept():
    md = _md(_page('<ul><li><a href="/x">site</a> <b>bold</b><ul><li><code>x</code> [y]</li></ul></li></ul>'))
    assert "- [site](https://ex.test/x) **bold**\n  - `x` \\[y\\]" in md, md


@needs_node
def test_an_item_holding_only_a_list():
    md = _md(_page("<ul><li><ul><li>a</li></ul></li><li></li><li>b</li></ul>"))
    assert "-\n  - a\n- b" in md, md


@needs_node
def test_a_list_inside_a_quote_keeps_its_nesting():
    md = _md(_page("<blockquote>" + NESTED + "</blockquote>"))
    assert "> - one\n>   - a\n>   - b\n> - two" in md, md


@needs_node
def test_page_text_cannot_forge_list_indentation():
    md = _md(_page("<ul><li>a" + chr(0xE005) * 6 + "b</li></ul><p>" + chr(0xE005) * 4 + "x</p>"))
    assert "- ab" in md and chr(0xE005) not in md, md


@needs_node
def test_depth_is_capped():
    md = _md(_page("<ul><li>x" * 30 + "</li></ul>" * 30))
    lines = [ln for ln in md.splitlines() if ln.lstrip().startswith("- x")]
    assert len(lines) == 30, md
    assert max(len(ln) - len(ln.lstrip()) for ln in lines) <= 2 * 9, md


@needs_node
def test_a_child_list_not_starting_at_1_gets_a_blank_line():
    # CommonMark: only a list starting at 1 can interrupt a paragraph.
    md = _md(_page('<ul><li>Steps<ol start="3"><li>three</li><li>four</li></ol></li></ul>'))
    assert "- Steps\n\n  3. three\n  4. four" in md, md


@needs_node
def test_a_child_item_starting_with_code_does_not_underline_the_parent():
    md = _md(_page("<ul><li>a<ul><li><pre><code>x\ny</code></pre></li></ul></li></ul>"))
    assert "- a\n\n  -\n    ```\n    x\n    y\n    ```" in md, md


@needs_node
def test_text_between_items_and_items_outside_a_list():
    md = _md(_page("<ul><li>a</li>between<li>b</li></ul><li>orphan</li><li>two</li><p>after</p>"))
    assert "- a\n\n  between\n- b" in md, md
    assert "- orphan\n- two\n\nafter" in md, md


# ── linear time on hostile lists ──────────────────────────────────────

BUDGET_S = 1.0


def _cpu_md(html: str) -> float:
    ru = resource.getrusage(resource.RUSAGE_CHILDREN)
    before = ru.ru_utime + ru.ru_stime
    r = subprocess.run(["node", str(HTML2MD), "--base-url", BASE], input=html,
                       capture_output=True, text=True, timeout=600)
    ru = resource.getrusage(resource.RUSAGE_CHILDREN)
    assert r.returncode == 0, r.stderr[-500:]
    return ru.ru_utime + ru.ru_stime - before


HOSTILE = {
    "nested-unclosed": _page("<ul><li>x" * 5000),
    "wide": _page("<ol>" + "<li>c" * 30000 + "</ol>"),
    "many-lists": _page(NESTED * 5000),
    "deep-closed": _page("<ol><li>x" * 3000 + "</li></ol>" * 3000),
}


@needs_node
@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_hostile_lists_convert_in_linear_time(name):
    assert _cpu_md(HOSTILE[name]) < BUDGET_S


# ── the plain-text fallback, on a real DOM ──────────────────────────────────


def _launch_ok():
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            p.chromium.launch(headless=True).close()
        return True
    except Exception:
        return False


needs_chromium = pytest.mark.skipif(shutil.which("node") is None or not _launch_ok(),
                                    reason="needs Chromium for Playwright and node")

FILLER = "<p>" + "Long enough paragraph of body text for the picker. " * 4 + "</p>"


@needs_chromium
def test_fallback_keeps_nesting_and_numbers():
    from playwright.sync_api import sync_playwright

    html = ("<html><body><article><h1>Heading</h1>" + FILLER + MIXED
            + '<ul><li>kept</li><li style="display:none">hidden item</li><li>also [kept]</li></ul>'
            + "<ul><li>one<ul><li>a</li></ul>tail</li><li>two</li></ul>after the list"
            + FILLER + "</article></body></html>")
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        try:
            pg = b.new_page()
            pg.set_content(html)
            md = fp._fallback_markdown(pg, BASE)
        finally:
            b.close()
    assert MIXED_MD in md, md
    assert "- kept\n- also \\[kept\\]" in md and "hidden item" not in md, md
    assert "- one\n  - a\n\n  tail\n- two\n\nafter the list" in md, md


def test_fallback_list_tokens_convert_in_linear_time():
    # A long run of spaces (a <pre> of blanks) must not make the token pass quadratic.
    item = chr(0xE012) + "ab12-0--" + chr(0xE013)
    end = chr(0xE014) + "ab12-0" + chr(0xE015)
    s = " " * 200000 + "x\n" + item + "y" + " " * 200000 + "\n" + end + " " * 200000 + "z"
    before = resource.getrusage(resource.RUSAGE_SELF)
    out = fp._put_lists(s, "ab12")
    after = resource.getrusage(resource.RUSAGE_SELF)
    assert out.endswith("x\n- y\n\nz")
    assert (after.ru_utime + after.ru_stime) - (before.ru_utime + before.ru_stime) < BUDGET_S


@needs_chromium
def test_fallback_nesting_edge_cases():
    from playwright.sync_api import sync_playwright

    html = ("<html><body><article><h1>Heading</h1>" + FILLER
            + '<ul><li>Steps<ol start="3"><li>three</li><li>four</li></ol></li></ul>'
            + "<ul><li><ul><li>c</li></ul>p</li><li>x</li></ul>" + FILLER + "</article></body></html>")
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        try:
            pg = b.new_page()
            pg.set_content(html)
            md = fp._fallback_markdown(pg, BASE)
        finally:
            b.close()
    assert "- Steps\n\n  3. three\n  4. four" in md, md
    assert "- - c\n\n  p\n- x" in md, md


# ── reveal.js slide decks ───────────────────────────────────────────────────

REVERSED = '<ol reversed><li>x</li><li value="7">y</li><li>z</li></ol>'
DECK = """<html><head><title>Deck</title></head><body><div class="reveal"><div class="slides">
<section><h2>One</h2><p>first</p></section>
<section><h2>Two</h2>""" + MIXED + NESTED + """</section>
<section><h2>Three</h2><ul><li>flat</li><li>list</li></ul>""" + REVERSED + """</section>
</div></div></body></html>"""


def test_slide_deck_keeps_nesting_and_numbers():
    slides = sd.parse_slides(DECK)
    assert len(slides) == 3
    assert slides[1] == "Two\n\n" + MIXED_MD + "\n\n" + NESTED_MD, slides[1]
    assert slides[2] == "Three\n\n- flat\n- list\n\n3. x\n7. y\n6. z", slides[2]


def _deck(slide: str) -> str:
    return ('<div class="reveal"><div class="slides"><section><p>one</p></section><section>'
            + slide + "</section><section><p>t</p></section></div></div>")


@pytest.mark.parametrize("slide,text", [
    ("<ul><li>a<ul><li>b</li></ul>c</li><li>e</li></ul>", "- a\n  - b\n\n  c\n- e"),
    ("<ul><li><ul><li>c</li></ul>p</li></ul>", "- - c\n\n  p"),
    ('<ul><li>Steps<ol start="3"><li>three</li><li>four</li></ol></li></ul>', "- Steps\n\n  3. three\n  4. four"),
    ("<ol><li>a<ol reversed><li>x</li><li>y</li></ol></li></ol>", "1. a\n\n   2. x\n   1. y"),
])
def test_slide_deck_nesting_edge_cases(slide, text):
    assert sd.parse_slides(_deck(slide))[1] == text


# ── EPUB without pandoc ─────────────────────────────────────────────────────


def _epub(path: Path, chapter: str) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", '<?xml version="1.0"?><container/>')
        zf.writestr("OEBPS/ch1.xhtml", chapter)
    return path


@needs_node
def test_epub_fallback_keeps_nesting(tmp_path):
    book = _epub(tmp_path / "b.epub",
                 '<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>C</title></head>'
                 "<body><h1>Chapter</h1><p>Before.</p>" + MIXED + "<p>After.</p></body></html>")
    with patch.object(fe, "_pandoc_to_markdown", return_value=""):
        out = fe._extract_epub(str(book))
    assert MIXED_MD in out["text"], out["text"]


# ── the real fetch path ─────────────────────────────────────────────────────
# fetch_page renders the page in Chromium, converts it with html2md, then runs
# its own cleanup over the markdown. These go through all of it, so nothing
# after the converter can undo the structure.

FETCH_PAGE = ("<html><head><title>T</title></head><body><article><h1>Heading</h1>" + FILLER
              + "<ul><li>one</li><li>two<ul><li>a</li><li>b<ul><li>deep</li></ul>"
                "<p>more about b</p></li></ul></li><li>three</li></ul>" + FILLER
              + "<ol><li>fruits<ul><li>apple</li><li>banana</li></ul></li>"
                "<li>veg<ol><li>x<ol><li>y</li></ol></li></ol></li></ol>" + FILLER
              + "<pre><code>def f(x):\n    if x:\n        return 1\n#\nYes\nNext\n</code></pre>" + FILLER
              + "<ul><li>step<ul><li>sub<pre><code>if a:\n    b()\n</code></pre></li></ul></li>"
                "<li>video<iframe src='https://www.youtube.com/embed/dQw4w9WgXcQ' title='Clip'></iframe></li></ul>"
              + "<pre><code>![i](./a.png)\n[l](./doc/x)\n</code></pre>"
              + FILLER + "<table><tr><th>Name</th><th>Score</th></tr><tr><td>A</td><td>1</td></tr></table>"
              + FILLER + "</article></body></html>")


@pytest.fixture(scope="module")
def fetched():
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = FETCH_PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        return str(fp.fetch_page(f"http://127.0.0.1:{server.server_address[1]}/page"))
    finally:
        server.shutdown()
        server.server_close()


@needs_chromium
def test_fetch_page_keeps_nested_lists(fetched):
    assert "- one\n- two\n  - a\n  - b\n    - deep\n\n    more about b\n- three" in fetched, fetched
    assert "1. fruits\n   - apple\n   - banana\n2. veg\n   1. x\n      1. y" in fetched, fetched


@needs_chromium
def test_fetch_page_keeps_code_blocks_tables_and_media(fetched):
    # Code keeps its indentation and every line, even ones that read like page chrome.
    assert "```\ndef f(x):\n    if x:\n        return 1\n#\nYes\nNext\n```" in fetched, fetched
    assert "- step\n  - sub\n\n    ```\n    if a:\n        b()\n    ```" in fetched, fetched
    # Links in code are shown as written, not resolved against the page; "![" is
    # split by U+200B (see the integration guide).
    assert "```\n!\u200b[i](./a.png)\n[l](./doc/x)\n```" in fetched, fetched
    assert "- video\n\n  [Video: Clip](https://www.youtube.com/watch?v=dQw4w9WgXcQ)" in fetched, fetched
    assert "| Name | Score |\n| --- | --- |\n| A | 1 |" in fetched, fetched


def test_cleanup_reads_code_fences_and_item_columns_as_commonmark():
    # A fence line indented past the opener's indent + 3 doesn't close the block.
    md = "```md\n- item\n    ```\n    Next\n    ```\n```\nafter"
    assert fp._strip_spa_chrome(md) == md
    # An item's content column counts the spaces after its marker.
    assert fp._strip_spa_chrome("1.  a\n    - b") == "1.  a\n    - b"
    # Code that reads like gist page chrome is still code.
    gist = "```\nSave a/b to your computer and use it in GitHub Desktop.\n```"
    assert fp._strip_spa_chrome(gist) == gist
