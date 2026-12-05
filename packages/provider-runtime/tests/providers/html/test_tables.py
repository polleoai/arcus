"""#30: HTML tables keep their rows and columns.

A <table> used to come out as its cells run together ("NameScoreA1B2"): the
data was in the capture but unreadable. A data table now becomes a GFM pipe
table: the header is the thead/th row, else the first row; pipes in a cell are
escaped and its line breaks become spaces; a colspan/rowspan leaves blank
cells; a <caption> is a paragraph before the table. A layout table (one
column, a table inside it, or a code block in a cell) becomes text blocks, one
per cell. Every path that reads a web table as text is covered: html2md, the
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

SCORES = ("<table><thead><tr><th>Name</th><th>Score</th></tr></thead>"
          "<tbody><tr><td>A</td><td>1</td></tr><tr><td>B</td><td>2</td></tr></tbody></table>")
SCORES_MD = "| Name | Score |\n| --- | --- |\n| A | 1 |\n| B | 2 |"


def _page(middle: str) -> str:
    return ("<html><head><title>T</title></head><body><main><h1>Heading</h1>"
            "<p>Intro paragraph.</p>" + middle + "<p>After paragraph.</p></main></body></html>")


def _md(html: str) -> str:
    r = subprocess.run(["node", str(HTML2MD), "--base-url", BASE], input=html,
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout


def _no_table_lines(md: str) -> bool:
    return not any(ln.startswith("|") for ln in md.splitlines())


# ── html2md ─────────────────────────────────────────────────────────────────


@needs_node
def test_a_data_table_becomes_a_gfm_table_in_place():
    md = _md(_page(SCORES))
    assert "Intro paragraph.\n\n" + SCORES_MD + "\n\nAfter paragraph." in md, md


@needs_node
def test_without_th_the_first_row_is_the_header():
    md = _md(_page("<table><tr><td>k</td><td>v</td></tr><tr><td>1</td><td>2</td></tr></table>"))
    assert "| k | v |\n| --- | --- |\n| 1 | 2 |" in md, md


@needs_node
def test_server_html_with_implied_end_tags():
    md = _md(_page("<table><tr><th>Name<th>Score<tr><td>A<td>1<tr><td>B<td>2</table>"))
    assert SCORES_MD in md, md


@needs_node
def test_spans_leave_blank_cells():
    md = _md(_page("<table><tr><th>A</th><th>B</th><th>C</th></tr>"
                   '<tr><td colspan="2">wide</td><td>c</td></tr>'
                   '<tr><td rowspan="2">tall</td><td>x</td><td>y</td></tr>'
                   "<tr><td>p</td><td>q</td></tr></table>"))
    assert ("| A | B | C |\n| --- | --- | --- |\n| wide |  | c |\n| tall | x | y |\n|  | p | q |") in md, md


@needs_node
def test_cell_content_stays_on_one_line_and_cannot_break_the_table():
    md = _md(_page("<table><tr><th>Col</th><th>Other</th></tr><tr>"
                   "<td>a|b</td><td><p>one</p><p>two<br>three</p></td></tr><tr>"
                   '<td><a href="/x">site</a> <b>bold</b></td><td><code>x|y</code> [[Note]]</td></tr></table>'))
    assert "| a\\|b | one two three |" in md, md
    assert "| [site](https://ex.test/x) **bold** | `x\\|y` \\[\\[Note\\]\\] |" in md, md


@needs_node
def test_caption_is_a_paragraph_before_the_table():
    md = _md(_page("<table><caption>Table 1: scores</caption>" + SCORES[len("<table>"):]))
    assert "Table 1: scores\n\n" + SCORES_MD in md, md


@needs_node
def test_one_column_layout_table_becomes_text_blocks():
    md = _md(_page("<table><tr><td><p>Alpha paragraph.</p></td></tr><tr><td>Beta block.</td></tr></table>"))
    assert "Alpha paragraph.\n\nBeta block." in md, md
    assert _no_table_lines(md), md


@needs_node
def test_nested_table_outer_is_layout_inner_is_data():
    md = _md(_page("<table><tr><td><p>Left text.</p></td><td>"
                   "<table><tr><th>k</th><th>v</th></tr><tr><td>1</td><td>2</td></tr></table>"
                   "</td></tr></table>"))
    assert "Left text.\n\n| k | v |\n| --- | --- |\n| 1 | 2 |" in md, md
    assert "| Left" not in md, md


@needs_node
def test_code_block_in_a_cell_makes_it_layout():
    md = _md(_page("<table><tr><td><pre>line1\nline2</pre></td><td>note</td></tr></table>"))
    assert "```\nline1\nline2\n```" in md, md
    assert "note" in md and _no_table_lines(md), md


@needs_node
def test_empty_table_leaves_nothing():
    md = _md(_page("<table><tr><td></td><td> </td></tr></table>"))
    assert "Intro paragraph.\n\nAfter paragraph." in md and _no_table_lines(md), md


@needs_node
def test_table_inside_a_quote_stays_a_table():
    md = _md(_page("<blockquote>" + SCORES + "</blockquote>"))
    assert "> | Name | Score |\n> | --- | --- |\n> | A | 1 |" in md, md



@needs_node
def test_hash_at_the_start_of_a_cell_is_kept():
    md = _md(_page("<table><tr><th># of users</th><th>Plan</th></tr><tr><td><h3>Big</h3> 5</td><td>Pro</td></tr></table>"))
    assert "| # of users | Plan |\n| --- | --- |\n| Big 5 | Pro |" in md, md


@needs_node
def test_inline_code_in_a_layout_table_shows_as_written():
    md = _md(_page("<table><tr><td><code>a|b</code></td></tr></table>"))
    assert "`a|b`" in md and "\\|" not in md, md


@needs_node
def test_a_notice_beside_an_icon_is_layout():
    md = _md(_page('<table><tr><td><span class="icon"></span></td><td>This article needs sources.</td></tr></table>'))
    assert "This article needs sources." in md and _no_table_lines(md), md


# ── linear time (#22) on hostile tables ─────────────────────────────────────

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
    "nested-unclosed": _page("<table><tr><td>x" * 5000),
    "huge-spans": _page("<table>" + '<tr><td colspan="99999" rowspan="99999">x</td><td>y</td></tr>' * 3000 + "</table>"),
    "wide": _page("<table><tr>" + "<td>c</td>" * 30000 + "</tr><tr><td>d</td></tr></table>"),
    "many-tables": _page("<table><tr><th>a</th><th>b</th></tr><tr><td>1</td><td>2</td></tr></table>" * 5000),
}


@needs_node
@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_hostile_tables_convert_in_linear_time(name):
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
def test_fallback_keeps_a_table():
    from playwright.sync_api import sync_playwright

    html = ("<html><body><article><h1>Heading</h1>" + FILLER
            + "<table><tr><th>Name</th><th>Note</th></tr><tr><td>A|B</td><td>see [x]</td></tr>"
            + '<tr style="display:none"><td>old price<style>.x{color:red}</style></td><td>9</td></tr></table>'
            + FILLER + "</article></body></html>")
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        try:
            pg = b.new_page()
            pg.set_content(html)
            md = fp._fallback_markdown(pg, BASE)
        finally:
            b.close()
    assert "| Name | Note |\n| --- | --- |\n| A\\|B | see \\[x\\] |" in md, md
    assert "old price" not in md and "color" not in md, md


# ── reveal.js slide decks ───────────────────────────────────────────────────

DECK = """<html><head><title>Deck</title></head><body><div class="reveal"><div class="slides">
<section><h2>One</h2><p>first</p></section>
<section><h2>Two</h2>""" + SCORES + """</section>
<section><h2>Three</h2><p>last</p></section>
</div></div></body></html>"""


def test_slide_text_without_tables_is_unchanged():
    deck = DECK.replace(SCORES, "<p>|  Step    1</p>")
    assert sd.parse_slides(deck)[1] == "Two\n| Step 1"


def test_slide_deck_keeps_a_table():
    slides = sd.parse_slides(DECK)
    assert len(slides) == 3
    assert SCORES_MD in slides[1], slides[1]


# ── EPUB without pandoc ─────────────────────────────────────────────────────


def _epub(path: Path, chapter: str) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", '<?xml version="1.0"?><container/>')
        zf.writestr("OEBPS/ch1.xhtml", chapter)
    return path


@needs_node
def test_epub_fallback_keeps_a_table(tmp_path):
    book = _epub(tmp_path / "b.epub",
                 '<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>C</title></head>'
                 "<body><h1>Chapter</h1><p>Before.</p>" + SCORES + "<p>After.</p></body></html>")
    with patch.object(fe, "_pandoc_to_markdown", return_value=""):
        out = fe._extract_epub(str(book))
    assert SCORES_MD in out["text"], out["text"]


def test_epub_fallback_has_one_time_budget_for_the_book(tmp_path):
    # A crafted EPUB can hold thousands of chapter files: once the book's
    # html2md budget is spent, chapters are stripped of tags, no node is run.
    book = _epub(tmp_path / "b.epub", "<html><body><p>Only chapter.</p>" + SCORES + "</body></html>")
    with patch.object(fe, "_pandoc_to_markdown", return_value=""), \
         patch.object(fe, "_EPUB_HTML2MD_BUDGET_S", 0), \
         patch.object(fe.subprocess, "run", side_effect=AssertionError("node ran")):
        out = fe._extract_epub(str(book))
    assert out["text"] == "Only chapter. Name Score A 1 B 2", out["text"]
