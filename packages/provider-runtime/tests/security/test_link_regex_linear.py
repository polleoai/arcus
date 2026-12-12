"""Markdown link and image patterns run in linear time on hostile text.

A page's own text can hold long runs of "[" or "[a](b" with no closing
bracket; patterns whose link text or URL could run past the next opening
bracket rescanned the rest of the text from every "[", which is quadratic: a
5 MB page would take hours (text-only threshold, relative-URL resolution, PDF
image lines). Each case runs in a child process with a time limit, so a
regression fails instead of hanging the suite.
"""
import subprocess
import sys
import textwrap

import pytest

from arcus.provider_runtime.providers._shared import file_extract
from arcus.provider_runtime.providers.html import _athena_fetch_page as fp

N = 300_000
LIMIT = 10  # seconds; linear runs take well under one, quadratic ones minutes

HOSTILE = ["[", "![", "[a", "[a](b", "![a](b", "[a](b (", "(("]

CALLS = {
    "visible_chars": "fp._visible_chars(s)",
    "resolve_relative_urls": "fp._resolve_relative_urls_in_markdown(s, 'https://example.org/a/')",
    "pdf_image_line": "file_extract._IMG_LINE.sub('', s)",
}


@pytest.mark.parametrize("call", sorted(CALLS))
@pytest.mark.parametrize("unit", HOSTILE)
def test_link_patterns_are_linear_on_hostile_text(call, unit):
    code = textwrap.dedent(f"""
        from arcus.provider_runtime.providers._shared import file_extract
        from arcus.provider_runtime.providers.html import _athena_fetch_page as fp
        s = {unit!r} * ({N} // {len(unit)})
        {CALLS[call]}
    """)
    try:
        subprocess.run([sys.executable, "-c", code], check=True, timeout=LIMIT)
    except subprocess.TimeoutExpired:
        pytest.fail(f"{call} on {unit!r} x {N // len(unit)} took over {LIMIT}s")


def test_visible_chars_still_reduces_links_and_images():
    md = "![logo](https://x.org/l.png) Read [the guide](https://x.org/g \"Guide\") [![b](i.png)](u)"
    assert fp._visible_chars(md) == len("Readtheguide")


def test_relative_urls_still_resolved_with_titles_and_parens():
    md = ('![a](img/p.png "T") [doc](./d.html) [w](../wiki/Foo_(bar)) [w2](Word) '
          '[abs](https://o.org/x)')
    out = fp._resolve_relative_urls_in_markdown(md, "https://example.org/a/b/")
    assert '![a](https://example.org/a/b/img/p.png "T")' in out
    assert "[doc](https://example.org/a/b/d.html)" in out
    assert "[w](https://example.org/a/wiki/Foo_(bar))" in out
    assert "[w2](Word)" in out
    assert "[abs](https://o.org/x)" in out


def test_pdf_image_line_still_matches():
    m = file_extract._IMG_LINE.search("text ![fig](/tmp/out/p1_2.png) more")
    assert m and m.group(1) == "/tmp/out/p1_2.png"
    m = file_extract._IMG_LINE.search("![fig](/tmp/out/p1-2.png)")
    assert m and m.group(1) == "/tmp/out/p1-2.png"
