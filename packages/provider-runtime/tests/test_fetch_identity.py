"""#38: an opt-in honest user agent on every fetch path.

By default arcus presents several agents (a Chrome string on the rendered
path, "Athena/1.0", "arcus/0.1 (PdfProvider)", ...), and some sites rely on
it. A caller that must identify itself honestly sets
``set_fetch_policy(user_agent=...)`` (or ``using_fetch_policy``), and then every
request arcus makes carries exactly that agent: urllib fetches and HEAD probes
(file type detection, PDF, slide decks, X syndication, t.co), downloads,
redirect hops, the headless browser (header and ``navigator.userAgent``, page
and sub-resources) and yt-dlp, with or without a URL guard.
"""

from __future__ import annotations

import http.server
import threading
import urllib.request

import pytest

from arcus.provider_runtime import fetch_policy as fpol
from arcus.provider_runtime import url_guard as ug
from arcus.provider_runtime.providers._shared import file_extract as fe
from arcus.provider_runtime.providers.html import _athena_fetch_page as fp
from arcus.provider_runtime.providers.html import slide_deck as sd
from arcus.provider_runtime.providers.html import x_syndication as xs
from arcus.provider_runtime.providers.pdf.pdf import PdfProvider
from arcus.provider_runtime.version import __version__

UA = "arcus-test-collector/1.0 (+https://example.test/about-our-crawler)"
LONG = "<p>" + ("Readable article sentence about honest agents. " * 30) + "</p>"
UA_JS = "<script>document.getElementById('ua').textContent = 'UA=' + navigator.userAgent;</script>"


class _Site:
    def __init__(self):
        self.seen: list[tuple[str, str, str]] = []  # (method, path, user agent)
        outer = self
        routes = {
            "/article": ("text/html", ("<html><head><title>T</title></head><body><main>"
                                       "<h1>Honest article</h1>" + LONG + '<p id="ua">pending</p>'
                                       + UA_JS + '<img src="/pic.png" alt="p"></main></body></html>'
                                       ).encode()),
            "/pic.png": ("image/png", b"\x89PNG\r\n\x1a\n"),
            "/deck": ("text/html", b"<html><body><div class='reveal'><div class='slides'>"
                                   b"<section><h2>One</h2></section></div></div></body></html>"),
            "/doc.pdf": ("application/pdf", b"%PDF-1.4\n%%EOF\n"),
            "/x.json": ("application/json", b"{}"),
        }

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _go(self, body):
                path = self.path.split("?")[0]
                outer.seen.append((self.command, path, self.headers.get("User-Agent", "")))
                if path == "/hop":
                    self.send_response(302)
                    self.send_header("Location", "/doc.pdf")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                ctype, payload = routes.get(path, ("text/plain", b"nope"))
                self.send_response(200 if path in routes else 404)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                if body:
                    self.wfile.write(payload)

            def do_GET(self):
                self._go(True)

            def do_HEAD(self):
                self._go(False)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def agents(self):
        return {ua for _m, _p, ua in self.seen}


@pytest.fixture
def site():
    s = _Site()
    yield s
    s.httpd.shutdown()
    s.httpd.server_close()


def _only_ours(site):
    assert site.seen, "nothing was fetched"
    assert site.agents() == {UA}, site.seen


@pytest.fixture(params=["unguarded", "guarded"])
def guarded(request):
    if request.param == "guarded":
        with ug.using_url_guard(lambda u: None):
            yield True
    else:
        yield False


def test_urlopen_download_and_redirects_carry_the_agent(site, guarded, tmp_path):
    with fpol.using_fetch_policy(user_agent=UA):
        with ug.urlopen(f"{site.base}/hop", timeout=10) as r:
            r.read()
        ug.download(f"{site.base}/doc.pdf", str(tmp_path / "d.pdf"))
        req = urllib.request.Request(f"{site.base}/doc.pdf",
                                     headers={"User-Agent": "Mozilla/5.0 Chrome/131"})
        with ug.urlopen(req, timeout=10) as r:  # a caller's own agent is replaced
            r.read()
    assert [p for _m, p, _u in site.seen].count("/doc.pdf") == 3
    _only_ours(site)


def test_every_urllib_call_site_carries_the_agent(site, guarded, monkeypatch):
    monkeypatch.setattr(xs, "SYNDICATION_URL", f"{site.base}/x.json")
    with fpol.using_fetch_policy(user_agent=UA):
        fe.detect_type(f"{site.base}/doc.pdf")
        PdfProvider()._head_content_type(f"{site.base}/doc.pdf")
        sd.fetch_html(f"{site.base}/deck")
        xs.fetch_json("20")
    paths = {p for _m, p, _u in site.seen}
    assert {"/doc.pdf", "/deck", "/x.json"} <= paths, site.seen
    _only_ours(site)


def test_fetch_page_header_and_navigator_carry_the_agent(site, guarded):
    with fpol.using_fetch_policy(user_agent=UA):
        body = fp.fetch_page(f"{site.base}/article")
    assert "Honest article" in body
    assert f"UA={UA}" in body, body[-400:]
    assert "/pic.png" in {p for _m, p, _u in site.seen}
    _only_ours(site)


def test_ytdlp_requests_carry_the_agent(site, guarded):
    """On the wire: the real adapter path (fetch_metadata, generic extractor on
    a direct file), and a request that sets its own agent the way yt-dlp's
    YouTube clients do."""
    from yt_dlp import YoutubeDL
    from yt_dlp.networking import Request

    from arcus.provider_runtime.providers.youtube import ytdlp_adapter as ya
    with fpol.using_fetch_policy(user_agent=UA):
        try:
            ya.fetch_metadata(f"{site.base}/doc.pdf?clip=1")
        except Exception:  # noqa: BLE001 — not media; only the requests matter
            pass
        with YoutubeDL({"quiet": True}) as ydl:
            ya._apply_agent(ydl)
            ydl.urlopen(Request(f"{site.base}/deck",
                                headers={"User-Agent": "com.google.android.youtube/21.02.35"})).read()
    paths = [p for _m, p, _u in site.seen]
    assert "/doc.pdf" in paths and "/deck" in paths, site.seen
    _only_ours(site)


def test_ytdlp_options_carry_the_agent():
    from arcus.provider_runtime.providers.youtube import ytdlp_adapter as ya
    with fpol.using_fetch_policy(user_agent=UA):
        opts = ya._opts({"quiet": True}, None)
        assert opts["http_headers"]["User-Agent"] == UA
        with ug.using_url_guard(lambda u: None):
            with ya._guarded("https://www.youtube.com/watch?v=x") as (_g, proxy):
                assert ya._opts({}, proxy)["http_headers"]["User-Agent"] == UA
    assert "http_headers" not in ya._opts({"quiet": True}, None)  # off: unchanged


def test_default_is_unchanged(site):
    body = fp.fetch_page(f"{site.base}/article")
    assert "Chrome" in body.split("UA=", 1)[1][:200]
    assert any("Chrome" in ua for ua in site.agents())


def test_process_default_policy(site):
    fpol.set_fetch_policy(user_agent=UA)
    try:
        sd.fetch_html(f"{site.base}/deck")
    finally:
        fpol.set_fetch_policy()
    _only_ours(site)
    assert fpol.get_fetch_policy().user_agent is None


def test_honest_default_string_and_validation():
    ua = fpol.honest_user_agent("https://example.test/crawler")
    assert ua == f"arcus/{__version__} (+https://example.test/crawler)"
    assert fpol.honest_user_agent() == f"arcus/{__version__} (+https://github.com/polleoai/arcus)"
    for bad in ("evil\r\nX-Injected: 1", "tab\there", "", "caf\xe9"):
        with pytest.raises(ValueError):
            fpol.set_fetch_policy(user_agent=bad)
    assert fpol.get_fetch_policy().user_agent is None
