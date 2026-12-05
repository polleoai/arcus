"""The plain-text fallback keeps prose that mentions sign-in or cookies (#33).

clean_text used to cut any line from "cookie", "sign in", "log in", "sign up"
or "accept all" to its end, with the line break, in any case. Only a line that
is nothing but such a UI label is page chrome.
"""

from __future__ import annotations

import shutil

import pytest

from arcus.provider_runtime.providers.html import _athena_fetch_page as fp

BASE = "https://example.com/post"
PROSE = [
    "The cookie jar is on the shelf.",
    "Please sign in to the portal with your badge.",
    "Log in details are below the form.",
    "Kids who sign up early get a free COOKIE.",
    "You must accept all terms before continuing.",
]
LABELS = ["Sign in", "Log in", "Sign up", "Accept all cookies", "Accept all"]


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
def test_fallback_keeps_prose_and_drops_ui_labels():
    from playwright.sync_api import sync_playwright

    html = ("<html><body><article><h1>Heading</h1>" + FILLER
            + "".join(f"<p>{s}</p>" for s in PROSE)
            + "".join(f"<div><button>{s}</button></div>" for s in LABELS)
            + FILLER + "</article></body></html>")
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        try:
            pg = b.new_page()
            pg.set_content(html)
            md = str(fp._fallback_markdown(pg, BASE))
        finally:
            b.close()
    lines = md.split("\n")
    for s in PROSE:
        assert s in lines, md
    for s in LABELS:
        assert s not in lines, md


def test_plain_text_path_keeps_prose_and_drops_ui_labels():
    # The X thread path converts its text the same way.
    text = "\n".join(PROSE + LABELS + ["sign in", "Sign up now", "end"])
    lines = fp._plain_text_to_markdown(text).split("\n")
    assert lines == PROSE + ["end"], lines
