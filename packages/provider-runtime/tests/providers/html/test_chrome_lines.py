"""Article lines that read like site chrome are kept on the rendered path (#34).

_strip_spa_chrome drops lines equal to chrome labels ("Yes", "No", "Next",
"Code", "Share", ...). Text in the article's own headings, paragraphs, list
items and FAQ blocks is content, whatever it says; the same words as buttons,
in menus and toolbars, or in a widget beside its buttons are still chrome.
"""

from __future__ import annotations

import http.server
import shutil
import threading

import pytest

from arcus.provider_runtime.providers.html import _athena_fetch_page as fp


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
FAQ = ("<html><head><title>FAQ</title></head><body><main><article><h1>Frequently asked</h1>" + FILLER
       + "<h3>Is it free?</h3><p>Yes</p><h3>Is there an app?</h3><p>No</p>"
       + "<h2>Code</h2><p>The source is public.</p>"
       + "<ul><li>Start</li><li>Continue</li><li>Share</li></ul>"
       + "<details open><summary>Search</summary><p>Use the box at the top.</p></details>"
       + "<dl><dt>Next</dt><dd>Yes</dd></dl>"
       + "<details><summary>Is it open source?</summary><p>No</p></details>"
       + "<h2 style='text-transform:lowercase'>Share</h2><p>Send the link.</p>" + FILLER
       # Site chrome inside the article: a feedback widget, a toolbar, a menu, a button.
       + "<div><p>Was this page helpful?</p><button>Yes</button><button>No</button></div>"
       + "<div role='toolbar'><span>Share</span><span>Embed</span></div>"
       + "<ul role='menu'><li>Embed</li><li>Revisions</li></ul>"
       + "<button>Code</button>"
       + "<ul class='pagination'><li><a>Previous</a></li><li><a>Next</a></li></ul>"
       + "<p>Instantly share code, notes, and snippets.</p>"
       + "<p>Mark as Complete</p><div><a class='btn' href='/c'>Continue</a></div>"
       + FILLER + "</article></main></body></html>")


@pytest.fixture(scope="module")
def body():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            data = FAQ.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        return str(fp.fetch_page(f"http://127.0.0.1:{server.server_address[1]}/faq"))
    finally:
        server.shutdown()
        server.server_close()


@needs_chromium
def test_article_text_that_reads_like_chrome_is_kept(body):
    assert "### Is it free?\nYes\n\n### Is there an app?\nNo\n\n## Code\nThe source is public." in body, body
    assert "- Start\n- Continue\n- Share" in body, body
    lines = body.split("\n")
    assert "Search" in lines and "Next" in lines, body
    assert lines.count("Yes") == 2 and lines.count("No") == 2, body  # one in a closed <details>
    assert "## Share\nSend the link." in body, body  # CSS text-transform doesn't matter


@needs_chromium
def test_site_chrome_is_still_dropped(body):
    lines = body.split("\n")
    assert "Was this page helpful?" not in body, body
    for word in ("Embed", "Revisions"):
        assert word not in lines and "- " + word not in lines, body
    assert lines.count("Code") == 0 and lines.count("Share") == 0, body
    for chrome in ("- Previous", "- Next",
                   "Instantly share code, notes, and snippets.", "Mark as Complete"):
        assert not any(line.startswith(chrome) for line in lines), body
    assert chr(0xE007) not in body
