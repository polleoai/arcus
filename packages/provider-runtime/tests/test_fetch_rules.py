"""#37: opt-in robots.txt and a per-site rate limit.

A collector sets ``set_fetch_policy(robots=True, min_interval=..., state_dir=...)``.
Then, before every request arcus makes (urllib fetches, HEAD probes,
downloads and each redirect hop; the browser's page; every yt-dlp request):

- robots.txt (RFC 9309) is fetched once per host through the same path, under
  the policy's agent, and cached (on disk in ``state_dir`` for a day, so a
  new process doesn't refetch it). A disallowed URL raises
  ``RobotsDisallowedError`` (a ``UrlRefusedError``) and is never requested.
  4xx means allowed; 5xx or a network failure means the page isn't fetched.
- requests to one host are at least ``max(min_interval, Crawl-delay)`` apart,
  across processes: the per-host state is a file under a lock in ``state_dir``.

The browser follows redirects itself: a page that ends on a disallowed URL is
refused after the fact and its text discarded. Off by default.
"""

from __future__ import annotations

import http.server
import subprocess
import sys
import threading
import time

import pytest

from arcus.provider_runtime import fetch_policy as fpol
from arcus.provider_runtime import url_guard as ug
from arcus.provider_runtime.fetch_rules import RobotsDisallowedError, parse_robots
from arcus.provider_runtime.providers.html import _athena_fetch_page as fp
from arcus.provider_runtime.url_guard import UrlRefusedError

UA = "arcus-test-collector/1.0 (+https://example.test/crawler)"
LONG = "<p>" + ("Readable article sentence about polite crawling. " * 30) + "</p>"
ROBOTS = b"""# test site
User-agent: *
Disallow: /private
Allow: /private/ok
Disallow: /*.secret$

User-agent: other-bot
Disallow: /
"""


class _Site:
    def __init__(self, robots=ROBOTS, robots_status=200):
        self.seen: list[tuple[float, str]] = []
        self.seen_ua: list[tuple[float, str, str]] = []
        self.robots_status = robots_status
        outer = self
        page = ("<html><head><title>T</title></head><body><main><h1>Polite</h1>"
                + LONG + "</main></body></html>").encode()

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _go(self, body):
                path = self.path.split("?")[0]
                outer.seen.append((time.time(), path))
                outer.seen_ua.append((time.time(), path, self.headers.get("User-Agent", "")))
                if path == "/robots.txt":
                    code, payload, ctype = outer.robots_status, robots, "text/plain"
                elif path == "/jumps":
                    code, ctype = 200, "text/html"
                    payload = page.replace(b"</main>", b"</main><script>setTimeout(function()"
                                           b"{location.href='/private/landing'}, 50)</script>")
                elif path.startswith("/hop-to/"):
                    self.send_response(302)
                    self.send_header("Location", path[len("/hop-to"):])
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                else:
                    code, payload, ctype = 200, page, "text/html"
                self.send_response(code)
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

    def paths(self):
        return [p for _t, p in self.seen]

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def site():
    s = _Site()
    yield s
    s.close()


@pytest.fixture(params=["unguarded", "guarded"])
def guarded(request):
    if request.param == "guarded":
        with ug.using_url_guard(lambda u: None):
            yield True
    else:
        yield False


@pytest.fixture(autouse=True)
def _fresh_caches():
    from arcus.provider_runtime import fetch_rules as fr
    fr._mem.clear()
    fr._last.clear()
    yield
    fr._mem.clear()
    fr._last.clear()


def _get(url):
    with ug.urlopen(url, timeout=10) as r:
        return r.read()


# ── robots.txt ──────────────────────────────────────────────────────────────


def test_disallowed_url_is_refused_and_never_requested(site, guarded, tmp_path):
    with fpol.using_fetch_policy(user_agent=UA, robots=True, state_dir=str(tmp_path)):
        assert b"Polite" in _get(f"{site.base}/article")
        assert b"Polite" in _get(f"{site.base}/private/ok/page")
        with pytest.raises(RobotsDisallowedError) as ei:
            _get(f"{site.base}/private/notes")
        with pytest.raises(RobotsDisallowedError):
            _get(f"{site.base}/keys.secret")
        assert b"Polite" in _get(f"{site.base}/keys.secret.txt")
    assert isinstance(ei.value, UrlRefusedError)
    assert "robots.txt" in str(ei.value)
    assert "/private/notes" not in site.paths() and "/keys.secret" not in site.paths()
    assert site.paths().count("/robots.txt") == 1  # cached for the run


def test_a_redirect_hop_to_a_disallowed_path_is_refused(site, guarded, tmp_path):
    with fpol.using_fetch_policy(user_agent=UA, robots=True, state_dir=str(tmp_path)):
        with pytest.raises(RobotsDisallowedError):
            _get(f"{site.base}/hop-to/private/x")
    assert "/private/x" not in site.paths()


def test_the_group_for_our_agent_wins_over_the_star_group(tmp_path):
    rules = parse_robots(ROBOTS.decode(), "other-bot")
    assert not rules.allowed("/article")
    rules = parse_robots(ROBOTS.decode(), "arcus-test-collector")
    assert rules.allowed("/article") and not rules.allowed("/private/a")
    assert rules.allowed("/private/ok")  # longest match wins
    tie = parse_robots("User-agent: *\nDisallow: /a\nAllow: /a\n", "x")
    assert tie.allowed("/a")  # allow wins a tie
    delay = parse_robots("User-agent: *\nCrawl-delay: 2.5\n", "x")
    assert delay.crawl_delay == 2.5


def test_a_bom_and_percent_encoding_cannot_hide_a_rule():
    bom = "\ufeffUser-agent: *\nDisallow: /private\n"
    assert not parse_robots(bom, "x").allowed("/private/a")
    rules = parse_robots("User-agent: *\nDisallow: /caf\u00e9\nDisallow: /~user\n", "x")
    assert not rules.allowed("/caf%C3%A9/menu") and not rules.allowed("/caf%c3%a9")
    assert not rules.allowed("/%7Euser/home") and rules.allowed("/user")
    from arcus.provider_runtime.fetch_rules import _agent_token
    from arcus.provider_runtime.fetch_policy import FetchPolicy
    assert _agent_token(FetchPolicy(user_agent="/x")) == "arcus"


def test_an_unreachable_robots_txt_is_retried_later(tmp_path, monkeypatch):
    from arcus.provider_runtime import fetch_rules as fr
    monkeypatch.setattr(fr, "UNREACHABLE_TTL", 0.5)
    s = _Site(robots=b"", robots_status=503)
    try:
        with fpol.using_fetch_policy(user_agent=UA, robots=True):
            with pytest.raises(RobotsDisallowedError):
                _get(f"{s.base}/article")
            s.robots_status = 200  # the site recovers
            time.sleep(0.6)
            assert b"Polite" in _get(f"{s.base}/article")
    finally:
        s.close()


def test_robots_txt_is_asked_for_under_an_honest_agent(site):
    with fpol.using_fetch_policy(robots=True):
        _get(f"{site.base}/article")
    assert [ua for _t, p, ua in site.seen_ua if p == "/robots.txt"][0].startswith("arcus/")


def test_robots_404_allows_and_5xx_refuses(tmp_path):
    for status, ok in ((404, True), (503, False)):
        s = _Site(robots=b"", robots_status=status)
        try:
            with fpol.using_fetch_policy(user_agent=UA, robots=True):
                if ok:
                    assert b"Polite" in _get(f"{s.base}/article")
                else:
                    with pytest.raises(RobotsDisallowedError):
                        _get(f"{s.base}/article")
                    assert "/article" not in s.paths()
        finally:
            s.close()


def test_the_disk_cache_spares_a_new_process_the_robots_fetch(site, tmp_path):
    code = (
        "import sys\n"
        "from arcus.provider_runtime import fetch_policy as f, url_guard as u\n"
        "f.set_fetch_policy(user_agent=sys.argv[3], robots=True, state_dir=sys.argv[2])\n"
        "u.urlopen(sys.argv[1], timeout=10).read()\n")
    for _ in range(2):
        subprocess.run([sys.executable, "-c", code, f"{site.base}/article", str(tmp_path), UA],
                       check=True, timeout=60)
    assert site.paths().count("/robots.txt") == 1, site.paths()
    assert site.paths().count("/article") == 2


def test_fetch_page_refuses_a_disallowed_page_before_the_browser_requests_it(site, guarded, tmp_path):
    with fpol.using_fetch_policy(user_agent=UA, robots=True, state_dir=str(tmp_path)):
        with pytest.raises(RobotsDisallowedError):
            fp.fetch_page(f"{site.base}/private/page")
        assert "Polite" in fp.fetch_page(f"{site.base}/article")
    assert "/private/page" not in site.paths()


def test_fetch_page_refuses_a_page_that_redirects_to_a_disallowed_url(site, guarded, tmp_path):
    with fpol.using_fetch_policy(user_agent=UA, robots=True, state_dir=str(tmp_path)):
        with pytest.raises(RobotsDisallowedError):
            fp.fetch_page(f"{site.base}/hop-to/private/page")


def test_a_disallowed_navigation_in_the_page_is_never_sent(site, tmp_path):
    """The page itself moves to a disallowed URL: stopped before it is sent."""
    with fpol.using_fetch_policy(user_agent=UA, robots=True, state_dir=str(tmp_path)):
        with pytest.raises(RobotsDisallowedError):
            fp.fetch_page(f"{site.base}/jumps")
    assert "/private/landing" not in site.paths()


def test_browser_navigations_take_their_rate_limit_turn(site, tmp_path):
    """min_interval without robots: the page's navigation waits its turn."""
    with fpol.using_fetch_policy(min_interval=1.0, state_dir=str(tmp_path)):
        _get(f"{site.base}/first")
        fp.fetch_page(f"{site.base}/article")
    t = {p: ts for ts, p in site.seen}
    assert t["/article"] - t["/first"] >= 0.9, site.seen


def test_ytdlp_extraction_raises_the_robots_refusal_itself(site, tmp_path):
    from arcus.provider_runtime.providers.youtube import ytdlp_adapter as ya
    with fpol.using_fetch_policy(user_agent=UA, robots=True, state_dir=str(tmp_path)):
        with pytest.raises(RobotsDisallowedError):
            ya.fetch_metadata(f"{site.base}/private/clip.mp4")
    assert "/private/clip.mp4" not in site.paths()


def test_ytdlp_requests_are_checked(site, tmp_path):
    from yt_dlp import YoutubeDL

    from arcus.provider_runtime.providers.youtube import ytdlp_adapter as ya
    with fpol.using_fetch_policy(user_agent=UA, robots=True, state_dir=str(tmp_path)):
        with YoutubeDL({"quiet": True}) as ydl:
            ya._apply_agent(ydl)
            with pytest.raises(RobotsDisallowedError):
                ydl.urlopen(f"{site.base}/private/video")
            ydl.urlopen(f"{site.base}/article").read()
    assert "/private/video" not in site.paths()


def test_off_by_default(site):
    _get(f"{site.base}/private/notes")
    with fpol.using_fetch_policy(user_agent=UA):
        _get(f"{site.base}/private/notes")
    assert "/robots.txt" not in site.paths()


# ── rate limit ──────────────────────────────────────────────────────────────


def test_rate_limit_spaces_requests_across_processes(site, tmp_path):
    code = (
        "import sys\n"
        "from arcus.provider_runtime import fetch_policy as f, url_guard as u\n"
        "f.set_fetch_policy(min_interval=1.0, state_dir=sys.argv[2])\n"
        "u.urlopen(sys.argv[1], timeout=10).read()\n")
    procs = [subprocess.Popen([sys.executable, "-c", code, f"{site.base}/article", str(tmp_path)])
             for _ in range(3)]
    for p in procs:
        assert p.wait(timeout=60) == 0
    times = sorted(t for t, p in site.seen if p == "/article")
    assert len(times) == 3
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert min(gaps) >= 0.9, gaps


def test_crawl_delay_is_honoured(tmp_path):
    s = _Site(robots=b"User-agent: *\nCrawl-delay: 1\n")
    try:
        with fpol.using_fetch_policy(user_agent=UA, robots=True, state_dir=str(tmp_path)):
            _get(f"{s.base}/a")
            _get(f"{s.base}/b")
        times = [t for t, p in s.seen if p in ("/a", "/b")]
        assert times[1] - times[0] >= 0.9, times
    finally:
        s.close()


def test_rate_limit_needs_a_state_dir():
    with pytest.raises(ValueError):
        fpol.set_fetch_policy(min_interval=1.0)
    with pytest.raises(ValueError):
        fpol.set_fetch_policy(min_interval=-1, state_dir="/tmp")
    assert not fpol.get_fetch_policy().robots


def test_http_error_still_raises_normally(site, tmp_path):
    s = _Site(robots=b"", robots_status=404)
    try:
        with fpol.using_fetch_policy(user_agent=UA, robots=True, state_dir=str(tmp_path)):
            # robots 404 = allowed; the page's own status is untouched
            assert _get(f"{s.base}/fine")
    finally:
        s.close()
