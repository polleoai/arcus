"""#39: text-only mode: no JavaScript, no browser.

With ``set_fetch_policy(text_only=True)`` arcus never starts a browser, runs
page JavaScript or downloads a file. A web page is fetched once over arcus's
guarded urllib path (guard, upstream proxy, agent, robots.txt and the rate
limit all apply), and its static HTML goes through html2md ``--base-url``
and the same cleanup as the rendered path. Images and media are listed by URL
only, never fetched. What can't be read that way is refused, never returned
as an empty or chrome-only body:

- a page that needs JavaScript: ``NeedsJavaScriptError``;
- a response that isn't text (PDF, image, archive, ...) or is too large:
  ``NotTextError``;
- anything that would need the browser, yt-dlp or a download (X threads,
  videos, PDF/Office/image files).

Each is a ``TextOnlyRefusal``, a ``UrlRefusedError``, so the CLI reports it as
``URL_REFUSED`` and no soft-fail path swallows it.
"""

from __future__ import annotations

import http.server
import json
import sys
import threading

import pytest

from arcus.provider_runtime import fetch_policy as fpol
from arcus.provider_runtime import url_guard as ug
from arcus.provider_runtime.fetch_rules import NeedsJavaScriptError, NotTextError, TextOnlyRefusal
from arcus.provider_runtime.providers.html import _athena_fetch_page as fp
from arcus.provider_runtime.url_guard import UrlRefusedError

UA = "arcus-test-collector/1.0 (+https://example.test/crawler)"
PARA = "<p>" + ("A static sentence about the advisory and its affected versions. " * 12) + "</p>"
ARTICLE = ("<html><head><title>Advisory</title><script src='/app.js'></script></head><body>"
           "<nav><a href='/'>Home</a><a href='/blog'>Blog</a></nav><main><h1>Advisory 2026-01</h1>"
           + PARA + "<ul><li>one<ul><li>child</li></ul></li><li>two</li></ul>"
           "<pre><code>  indented code\n    deeper</code></pre>"
           "<p><a href='/details'>details</a> and <img src='/pic.png' alt='diagram'></p>"
           + PARA + "</main></body></html>")
JS_ONLY = ("<html><head><title>App</title></head><body><div id='root'></div>"
           "<noscript>You need to enable JavaScript to run this app.</noscript>"
           "<script src='/app.js'></script></body></html>")


class _Site:
    def __init__(self):
        self.seen: list[tuple[str, str]] = []
        outer = self
        routes = {
            "/article": ("text/html; charset=utf-8", ARTICLE.encode()),
            "/app": ("text/html", JS_ONLY.encode()),
            "/doc.pdf": ("application/pdf", b"%PDF-1.4\n" + b"0" * 2000),
            "/notes.txt": ("text/plain", b"Plain advisory notes.\n" * 20),
            "/huge": ("text/html", b"<html><body><p>" + b"x " * 3_000_000 + b"</p></body></html>"),
            "/app.js": ("application/javascript", b"document.title='ran'"),
            "/pic.png": ("image/png", b"\x89PNG"),
            "/untyped": (None, ("<!DOCTYPE html>" + ARTICLE).encode()),
            "/untyped-bin": (None, b"\x00\x01binary" * 100),
            "/hostile.txt": ("text/plain", (("Plain notes. " * 30)
                                            + "<script>alert(1)</script> ![x](http://evil.test/p.png)"
                                            ).encode()),
        }

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _go(self, body):
                path = self.path.split("?")[0]
                outer.seen.append((path, self.headers.get("User-Agent", "")))
                if path in ("/moved", "/to-ftp"):
                    self.send_response(301)
                    self.send_header("Location", "/article" if path == "/moved"
                                     else "ftp://127.0.0.1:1/x")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                ctype, payload = routes.get(path, ("text/plain", b"nope"))
                self.send_response(200 if path in routes else 404)
                if ctype is not None:
                    self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                if body:
                    try:
                        self.wfile.write(payload)
                    except OSError:
                        pass

            def do_GET(self):
                self._go(True)

            def do_HEAD(self):
                self._go(False)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def paths(self):
        return [p for p, _u in self.seen]


@pytest.fixture
def site():
    s = _Site()
    yield s
    s.httpd.shutdown()
    s.httpd.server_close()


@pytest.fixture
def no_browser(monkeypatch):
    """Playwright can't be imported or launched: any attempt fails the test."""
    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)

    def boom(*a, **k):
        raise AssertionError("a browser was launched in text-only mode")

    monkeypatch.setattr(fp, "_launch_browser", boom)


@pytest.fixture(params=["unguarded", "guarded"])
def guarded(request):
    if request.param == "guarded":
        with ug.using_url_guard(lambda u: None):
            yield True
    else:
        yield False


def test_a_static_article_is_read_without_a_browser(site, no_browser, guarded):
    with fpol.using_fetch_policy(text_only=True, user_agent=UA):
        body = fp.fetch_page(f"{site.base}/moved")
    assert "Advisory 2026-01" in body and "affected versions" in body
    assert "- one\n  - child\n- two" in body, body  # same cleanup as the rendered path
    assert "  indented code\n    deeper" in body
    assert f"[details]({site.base}/details)" in body  # links resolved against the final URL
    assert f"{site.base}/pic.png" in body  # listed by URL...
    assert site.paths() == ["/moved", "/article"], site.seen  # ...never fetched; no script either
    assert {u for _p, u in site.seen} == {UA}


def test_a_page_that_needs_javascript_is_skipped(site, no_browser, guarded):
    with fpol.using_fetch_policy(text_only=True):
        with pytest.raises(NeedsJavaScriptError) as ei:
            fp.fetch_page(f"{site.base}/app")
    assert isinstance(ei.value, TextOnlyRefusal) and isinstance(ei.value, UrlRefusedError)
    assert "JavaScript" in str(ei.value)
    assert "/app.js" not in site.paths()


def test_non_text_and_oversized_responses_are_refused(site, no_browser, guarded):
    with fpol.using_fetch_policy(text_only=True):
        with pytest.raises(NotTextError) as ei:
            fp.fetch_page(f"{site.base}/doc.pdf")
        assert "application/pdf" in str(ei.value)
        with pytest.raises(NotTextError):
            fp.fetch_page(f"{site.base}/huge")


def test_plain_text_is_kept_as_text(site, no_browser):
    with fpol.using_fetch_policy(text_only=True):
        body = fp.fetch_page(f"{site.base}/notes.txt")
    assert body.count("Plain advisory notes.") == 20


def test_a_page_without_content_type(site, no_browser):
    with fpol.using_fetch_policy(text_only=True):
        assert "affected versions" in fp.fetch_page(f"{site.base}/untyped")
        with pytest.raises(NotTextError):
            fp.fetch_page(f"{site.base}/untyped-bin")


def test_plain_text_is_escaped_like_any_page_text(site, no_browser):
    with fpol.using_fetch_policy(text_only=True):
        body = fp.fetch_page(f"{site.base}/hostile.txt")
    assert "Plain notes." in body
    assert "<script>" not in body
    assert "![x](http://evil.test/p.png)" not in body


def test_only_http_on_every_hop(site, no_browser, guarded, tmp_path):
    (tmp_path / "secret.txt").write_text("local file " * 50)
    with fpol.using_fetch_policy(text_only=True):
        with pytest.raises(UrlRefusedError):
            fp.fetch_page((tmp_path / "secret.txt").as_uri())
        with pytest.raises(UrlRefusedError):
            fp.fetch_page(f"{site.base}/to-ftp")


def test_notebooklm_is_refused_even_after_a_cached_lookup():
    from arcus.provider_runtime.providers.youtube import nlm_fallback, youtube
    url = "https://www.youtube.com/watch?v=abcdefghijk"
    youtube._METADATA_CACHE[url] = object()  # looked up earlier, outside text-only
    try:
        with fpol.using_fetch_policy(text_only=True):
            with pytest.raises(TextOnlyRefusal):
                youtube._cached_fetch_metadata(url)
            with pytest.raises(TextOnlyRefusal):
                nlm_fallback._run_nlm(["login", "--check"])
    finally:
        youtube._METADATA_CACHE.pop(url, None)


def test_browser_ytdlp_and_downloads_are_refused(site, no_browser, tmp_path):
    from arcus.provider_runtime.providers.youtube import ytdlp_adapter as ya
    with fpol.using_fetch_policy(text_only=True):
        with pytest.raises(TextOnlyRefusal):
            fp.fetch_x_tweet("https://x.com/someone/status/20")
        with pytest.raises(TextOnlyRefusal):
            ya.fetch_metadata("https://www.youtube.com/watch?v=abcdefghijk")
        with pytest.raises(TextOnlyRefusal):
            ug.download(f"{site.base}/doc.pdf", str(tmp_path / "d.pdf"))
        with pytest.raises(TextOnlyRefusal):
            fp.fetch_page(f"{site.base}/article", deep=True)
    assert "/doc.pdf" not in site.paths()
    assert not (tmp_path / "d.pdf").exists()


def _run(url, tmp_path):
    from arcus.provider_runtime import Factory, register_defaults
    from arcus.provider_runtime.registry import ProviderRegistry
    reg = ProviderRegistry()
    register_defaults(reg)
    code = Factory(registry=reg).run(url, out_dir=tmp_path)
    events = [json.loads(line) for line in
              (tmp_path / ".log" / "extract-log.ndjson").read_text().splitlines()]
    return code, events


def test_factory_extracts_a_static_page_and_reports_refusals(site, no_browser, tmp_path):
    from arcus.provider_runtime.types import EXIT_CODES
    with fpol.using_fetch_policy(text_only=True):
        code, _ev = _run(f"{site.base}/article", tmp_path / "a")
        assert code == 0
        md = next((tmp_path / "a").glob("*.md")).read_text()
        assert "affected versions" in md
        code, ev = _run(f"{site.base}/app", tmp_path / "b")
        assert code == EXIT_CODES["URL_REFUSED"]
        assert "JavaScript" in json.dumps([e for e in ev if e.get("event") == "failed"])
        code, _ev = _run(f"{site.base}/doc.pdf", tmp_path / "c")
        assert code == EXIT_CODES["URL_REFUSED"]
        code, _ev = _run("https://www.youtube.com/watch?v=abcdefghijk", tmp_path / "d")
        assert code == EXIT_CODES["URL_REFUSED"]
    assert "/pic.png" not in site.paths() and "/app.js" not in site.paths()


# ── gate mode + robots: the browser only on request ───────────────────────────
# The browser and yt-dlp follow redirects themselves, so robots.txt can only
# catch a redirect to a disallowed URL after the request. With an upstream
# proxy and robots.txt both on (a collector), they are refused unless the
# caller allows them explicitly.


def _gate_and_robots(**extra):
    return (ug.using_url_guard(lambda u: None, upstream_proxy="http://job:t@127.0.0.1:9"),
            fpol.using_fetch_policy(robots=True, **extra))


def test_gate_mode_with_robots_refuses_the_browser_and_ytdlp(no_browser):
    from arcus.provider_runtime.providers.youtube import ytdlp_adapter as ya
    g, p = _gate_and_robots()
    with g, p:
        with pytest.raises(TextOnlyRefusal) as ei:
            fp.fetch_page("https://example.test/a")
        assert "text_only" in str(ei.value)
        with pytest.raises(TextOnlyRefusal):
            fp.fetch_x_tweet("https://x.com/someone/status/20")
        with pytest.raises(TextOnlyRefusal):
            ya.fetch_metadata("https://www.youtube.com/watch?v=abcdefghijk")


def test_the_browser_can_be_allowed_explicitly(monkeypatch):
    from arcus.provider_runtime import fetch_rules as fr
    called = []
    monkeypatch.setattr(fp, "_fetch_page", lambda url, session, deep=False: called.append(url) or "ok")
    monkeypatch.setattr(fr, "_rules", lambda origin, policy: fr.RobotsRules(allow_all=True))
    g, p = _gate_and_robots(allow_browser=True)
    with g, p:
        assert fp.fetch_page("https://example.test/a") == "ok"
    assert called == ["https://example.test/a"]
    with ug.using_url_guard(lambda u: None, upstream_proxy="http://job:t@127.0.0.1:9"):
        assert fp.fetch_page("https://example.test/b") == "ok"  # robots off: unchanged
    with fpol.using_fetch_policy(robots=True):
        assert fp.fetch_page("https://example.test/c") == "ok"  # no gate: unchanged


def test_off_by_default():
    assert fpol.get_fetch_policy().text_only is False
