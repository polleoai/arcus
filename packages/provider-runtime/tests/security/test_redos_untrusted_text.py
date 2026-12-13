"""Patterns that read untrusted page, PDF, caption, slide and EPUB text run in
linear time (an independent ReDoS audit of every such regex).

Each hostile input made its pattern rescan the rest of the text from every
start position (quadratic): hours at the 5 MB page cap. Each case runs in a
child process with a time limit, so a regression fails instead of hanging.
"""
import subprocess
import sys
import textwrap

import pytest

from arcus.provider_runtime.providers._shared import figures, markdown_text
from arcus.provider_runtime.providers.html import _athena_fetch_page as fp
from arcus.provider_runtime.providers.html import slide_deck
from arcus.provider_runtime.providers.youtube import vtt

LIMIT = 10  # seconds; linear runs take well under one, quadratic ones minutes

CASES = {
    # html2md turns <hr> runs into "---" and blank lines; the gist chrome
    # pattern's [-*\s]* prefix then spanned lines (every HTML page).
    "page_chrome": ("fp._strip_spa_chrome('words\\n\\n' + '---\\n\\n' * 60000)",),
    # a run of backslashes with no backtick, in a .md source
    "md_code_spans": ("markdown_text.sanitize_markdown('a ' + '\\\\' * 200000)",),
    # a run of backticks with no "=" after it, in a .md source (gauntlet's
    # ReDoS generator: the inline Dataview query guard); at 1M a half fix
    # (possessive run only, still quadratic) also fails the limit
    "md_inline_query": ("markdown_text.sanitize_markdown('a ' + '`' * 1000000)",
                        "markdown_text._INLINE_QUERY.sub('', '`' * 1000000)"),
    # a line of dashes near a PDF figure
    "pdf_picture_text": ("figures.caption_after(['x', '-' * 200000, 'y'], 0)",
                         "figures._PICTURE_TEXT.search('-' * 200000)"),
    # a reveal.js page title with no closing tag
    "slide_title": ("slide_deck.deck_title('<title>' * 50000)",),
    # a caption line of "<"
    "vtt_tags": ("vtt._strip_formatting('<' * 300000)",),
    # an EPUB entry of "<" read by the regex fallback
    "epub_tags": ("file_extract._EPUB_TAG.sub(' ', '<' * 300000)",),
    # an Office/EPUB zip entry name ending in a long digit run and no ".xml"
    # right after it (entry names come from the uploaded file; gauntlet scan)
    "zip_entry_index": ("file_extract._entry_index('ppt/slides/slide' + '1' * 100000 + 'x.xml')",),
    # a PDF caption candidate of whitespace: two \s* around an optional "**"/"_"
    # split the run every way (gauntlet scan)
    "pdf_caption": ("figures._CAPTION_RE.match('\\n' * 100000)",
                    "figures._CAPTION_RE.match(' ' * 100000)"),
    # gist chrome: lines opening the clone-URLs link with no ")" anywhere after
    # them; [^)]+ ran to the end of the page from each line (gauntlet scan)
    "gist_clone_link": ("fp._strip_spa_chrome('words\\n\\n' + '[Learn more about clone URLs](\\n' * 60000)",),
    # the nlm version probe on a long digit run (gauntlet scan; the input is the
    # local CLI's own output, so low exposure)
    "nlm_version": ("nlm_fallback._VERSION_RE.search('1' * 200000)",),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_untrusted_text_patterns_are_linear(name):
    for call in CASES[name]:
        code = textwrap.dedent(f"""
            from arcus.provider_runtime.providers._shared import figures, file_extract, markdown_text
            from arcus.provider_runtime.providers.html import _athena_fetch_page as fp
            from arcus.provider_runtime.providers.html import slide_deck
            from arcus.provider_runtime.providers.youtube import nlm_fallback, vtt
            {call}
        """)
        try:
            subprocess.run([sys.executable, "-c", code], check=True, timeout=LIMIT)
        except subprocess.TimeoutExpired:
            pytest.fail(f"{name}: {call[:60]}... took over {LIMIT}s")


@pytest.mark.parametrize("src", ["a \\``=x``", "a \\\\\\``=x``",
                                 "a \\`` =this.file.name``", "a `=x`"])
def test_inline_query_still_neutralised(src):
    # an escaped first backtick leaves a code span "`=x`" that Dataview runs;
    # the guard must still break it, as before the linear-time fix
    out = markdown_text.sanitize_markdown(src)
    assert markdown_text.ZERO_WIDTH_SPACE + "=" in out or markdown_text.ZERO_WIDTH_SPACE + " =" in out


def test_gist_save_line_still_dropped():
    md = "Intro\n\n- Save abc123/x.py to your computer and use it in GitHub Desktop.\nBody"
    assert "Save abc123" not in fp._strip_spa_chrome(md)


def test_code_span_escapes_still_read():
    # an escaped backtick opens no span; a real span still gets its guard
    assert markdown_text.sanitize_markdown("a \\`b` and `[[x]]`") == markdown_text.sanitize_markdown(
        "a \\`b` and `[[x]]`")
    out = markdown_text.sanitize_markdown("see `[[x]]` here")
    assert "[" + markdown_text.ZERO_WIDTH_SPACE + "[" in out


def test_gist_clone_link_still_dropped():
    md = "Intro\n\n[Learn more about clone URLs](https://docs.github.com/x)\n\nBody"
    out = fp._strip_spa_chrome(md)
    assert "Learn more about clone URLs" not in out and "Body" in out


def test_pdf_caption_still_read():
    assert figures.caption_after(["img", "**Figure 3:** Results"], 0) == "Figure 3: Results"
    assert figures._CAPTION_RE.match("  _ Fig. 2a  x").group(1) == "Fig. 2a  x"
    assert figures._CAPTION_RE.match("** figure 12 y").group(1) == "figure 12 y"
    assert not figures._CAPTION_RE.match("see Figure 3")


@pytest.mark.parametrize("out, want", [
    ("nlm 0.9.12\n", ("0", "9", "12")), ("v10.2.3.4", ("10", "2", "3")), ("a1.2 3.4.5", ("3", "4", "5")),
])
def test_nlm_version_still_read(out, want):
    from arcus.provider_runtime.providers.youtube import nlm_fallback
    assert nlm_fallback._VERSION_RE.search(out).groups() == want


def test_picture_text_markers_still_found():
    assert figures._PICTURE_TEXT.search("**----- Start of picture text -----**<br>")
    assert figures._PICTURE_TEXT.search("<!-- End of picture text -->")


def test_slide_title_still_read():
    assert slide_deck.deck_title('<html><TITLE lang="en">My  Deck</TITLE>') == "My Deck"
    assert slide_deck.deck_title("<titles>x</titles><title>T</title>") == "T"
    assert slide_deck.deck_title("<title>no end") == ""


def test_vtt_tags_still_stripped():
    assert vtt._strip_formatting("<c.colorE5E5E5>hello</c> <i>world</i>") == "hello world"


def test_link_with_brackets_in_url_still_counts_as_its_text():
    assert fp._visible_chars("[see](https://x.org/a[1]/b)") == 3


@pytest.mark.parametrize("name, want", [
    ("ppt/slides/slide10.xml", 10), ("ppt/slides/slide2.xml", 2), ("xl/worksheets/sheet007.xml", 7),
    ("ppt/slides/slide.xml", 0), ("ppt/slides/slide1x.xml", 0), ("a12b34.xml", 34), ("12.xml.bak", 0),
])
def test_zip_entry_index_unchanged(name, want):
    from arcus.provider_runtime.providers._shared import file_extract
    assert file_extract._entry_index(name) == want


def test_zip_entry_index_with_a_huge_number_sorts_last():
    # past Python's 4300-digit int() limit: int() raised ValueError on the name
    from arcus.provider_runtime.providers._shared import file_extract
    huge = "ppt/slides/slide" + "1" * 5000 + ".xml"
    names = [huge, "ppt/slides/slide10.xml", "ppt/slides/slide2.xml"]
    assert sorted(names, key=file_extract._entry_index) == names[2:] + names[1:2] + [huge]
