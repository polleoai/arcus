"""#36: guarded fetches go through a caller-set upstream proxy (an egress gate).

With a URL guard on, arcus ignores every environment and system proxy on
purpose. A caller that must send all traffic through its own forward proxy
(loopback TCP, proxy auth with a per-job token) passes it explicitly with the
guard: ``upstream_proxy="http://job:TOKEN@127.0.0.1:PORT"``. Then every
connection, on every path, is a CONNECT tunnel through that proxy:

- urllib (``url_guard.urlopen`` / ``download``: static pages, HEAD probes,
  t.co, PDFs and files), including redirect hops to another host;
- the per-fetch guard proxy that Chromium and yt-dlp use (``fetch_page``),
  page and sub-resources alike.

The core assertion: every connection the origin server accepted came from the
gate's own upstream socket, and every tunnel carried the token. A refusing,
unauthorised or unreachable gate fails the fetch; it never falls back to a
direct connection, and the token never appears in an error.
"""

from __future__ import annotations

import base64
import http.server
import socket
import threading

import pytest

from arcus.provider_runtime import url_guard as ug
from arcus.provider_runtime.providers.html import _athena_fetch_page as fp
from arcus.provider_runtime.url_guard import UrlRefusedError

TOKEN = "s3cret-job-token"
LONG = "<p>" + ("Readable article sentence about the egress gate. " * 30) + "</p>"


class _Origin:
    """An HTTP server that records the peer address of every TCP accept."""

    def __init__(self, routes):
        self.peers: list[tuple[str, int]] = []
        self.hits: list[str] = []
        self.agents: list[str] = []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.hits.append(self.path)
                outer.agents.append(self.headers.get("User-Agent", ""))
                code, headers, payload = routes.get(self.path, (404, {}, b""))
                if callable(payload):
                    payload = payload()
                self.send_response(code)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        class S(http.server.ThreadingHTTPServer):
            daemon_threads = True

            def verify_request(self, request, client_address):
                outer.peers.append(client_address[:2])
                return True

        self.httpd = S(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class _Gate:
    """A CONNECT-only forward proxy that needs Basic proxy auth (the token).

    Records each CONNECT target, whether its token was right, and the local
    address of every upstream socket it opened (so the origin's peers can be
    matched to it). ``refuse`` makes it answer 403 to every CONNECT."""

    def __init__(self, token=TOKEN, refuse=False):
        self.token = token
        self.refuse = refuse
        self.connects: list[tuple[str, bool]] = []
        self.upstream_locals: set[tuple[str, int]] = set()
        self.ls = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.ls.bind(("127.0.0.1", 0))
        self.ls.listen(64)
        self.port = self.ls.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def url(self, token=TOKEN):
        return f"http://job:{token}@127.0.0.1:{self.port}"

    def _accept(self):
        while True:
            try:
                c, _ = self.ls.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c):
        up = None
        try:
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = c.recv(65536)
                if not chunk:
                    return
                buf += chunk
            head, rest = buf.split(b"\r\n\r\n", 1)
            lines = head.decode("latin-1").split("\r\n")
            method, target, _v = lines[0].split(" ")
            want = "Basic " + base64.b64encode(f"job:{self.token}".encode()).decode()
            auth_ok = any(h.lower().startswith("proxy-authorization:")
                          and h.split(":", 1)[1].strip() == want for h in lines[1:])
            self.connects.append((target, auth_ok))
            if method != "CONNECT":
                c.sendall(b"HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\n\r\n")
                return
            if not auth_ok:
                c.sendall(b"HTTP/1.1 407 Proxy Authentication Required\r\n"
                          b"Proxy-Authenticate: Basic realm=\"gate\"\r\nContent-Length: 0\r\n\r\n")
                return
            if self.refuse:
                c.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return
            host, port = target.rsplit(":", 1)
            # The test sites are names the gate resolves to loopback.
            up = socket.create_connection(("127.0.0.1", int(port)), timeout=10)
            self.upstream_locals.add(up.getsockname()[:2])
            c.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            if rest:
                up.sendall(rest)
            _pipe(c, up)
        except OSError:
            pass
        finally:
            for s in (c, up):
                if s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass

    def close(self):
        self.ls.close()


def _pipe(a, b):
    import selectors
    sel = selectors.DefaultSelector()
    sel.register(a, selectors.EVENT_READ, b)
    sel.register(b, selectors.EVENT_READ, a)
    try:
        while True:
            events = sel.select(15)
            if not events:
                return
            for key, _ in events:
                data = key.fileobj.recv(65536)
                if not data:
                    return
                key.data.sendall(data)
    finally:
        sel.close()


def _all_through_gate(origin, gate):
    assert origin.peers, "the origin was never reached"
    direct = [p for p in origin.peers if p not in gate.upstream_locals]
    assert not direct, f"direct connections to the origin: {direct}"
    assert gate.connects and all(ok for _t, ok in gate.connects), gate.connects


@pytest.fixture
def sites():
    other = _Origin({"/landing": (200, {"Content-Type": "text/html"},
                                  ("<html><body><main><h1>Landing</h1>" + LONG
                                   + "</main></body></html>").encode())})
    origin = _Origin({
        "/article": (200, {"Content-Type": "text/html"},
                     ("<html><head><title>Gate</title></head><body><main><h1>Gate article</h1>"
                      + LONG + '<img src="/pic.png" alt="pic"></main></body></html>').encode()),
        "/pic.png": (200, {"Content-Type": "image/png"}, b"\x89PNG\r\n\x1a\n"),
        "/file.txt": (200, {"Content-Type": "text/plain"}, b"plain file body"),
        "/hop": (302, {"Location": f"{other.base}/landing"}, b""),
    })
    yield origin, other
    origin.close()
    other.close()


def _allow(_url):
    return None


# ── urllib ──────────────────────────────────────────────────────────────────


def test_urlopen_goes_through_the_gate_with_the_token(sites):
    origin, _ = sites
    gate = _Gate()
    try:
        with ug.using_url_guard(_allow, upstream_proxy=gate.url()):
            with ug.urlopen(f"{origin.base}/file.txt", timeout=10) as r:
                assert r.read() == b"plain file body"
        _all_through_gate(origin, gate)
        assert gate.connects[0][0] == f"127.0.0.1:{origin.port}"
    finally:
        gate.close()


def test_download_and_redirect_hop_to_another_host_go_through_the_gate(sites, tmp_path):
    origin, other = sites
    gate = _Gate()
    try:
        with ug.using_url_guard(_allow, upstream_proxy=gate.url()):
            ug.download(f"{origin.base}/file.txt", str(tmp_path / "f.txt"))
            with ug.urlopen(f"{origin.base}/hop", timeout=10) as r:
                assert b"Landing" in r.read()
        assert (tmp_path / "f.txt").read_bytes() == b"plain file body"
        _all_through_gate(origin, gate)
        _all_through_gate(other, gate)
    finally:
        gate.close()


def test_process_default_guard_carries_the_upstream_too(sites):
    origin, _ = sites
    gate = _Gate()
    try:
        ug.set_url_guard(_allow, upstream_proxy=gate.url())
        try:
            with ug.urlopen(f"{origin.base}/file.txt", timeout=10) as r:
                r.read()
        finally:
            ug.set_url_guard(None)
        _all_through_gate(origin, gate)
    finally:
        gate.close()


def test_wrong_token_fails_and_never_goes_direct_or_shows_the_token(sites):
    origin, _ = sites
    gate = _Gate()
    try:
        with ug.using_url_guard(_allow, upstream_proxy=gate.url("wrong-token-xyz")):
            with pytest.raises(Exception) as ei:
                ug.urlopen(f"{origin.base}/file.txt", timeout=10)
        assert "407" in str(ei.value)
        assert "wrong-token-xyz" not in str(ei.value)
        assert origin.peers == []
    finally:
        gate.close()


def test_a_gate_refusal_is_a_url_refusal(sites):
    origin, _ = sites
    gate = _Gate(refuse=True)
    try:
        with ug.using_url_guard(_allow, upstream_proxy=gate.url()):
            with pytest.raises(UrlRefusedError) as ei:
                ug.urlopen(f"{origin.base}/file.txt", timeout=10)
        assert TOKEN not in str(ei.value)
        assert origin.peers == []
    finally:
        gate.close()


def test_an_unreachable_gate_fails_without_a_direct_connection(sites):
    origin, _ = sites
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    dead = s.getsockname()[1]
    s.close()  # nothing listens there now
    with ug.using_url_guard(_allow, upstream_proxy=f"http://job:{TOKEN}@127.0.0.1:{dead}"):
        with pytest.raises(Exception) as ei:
            ug.urlopen(f"{origin.base}/file.txt", timeout=5)
    assert TOKEN not in str(ei.value)
    assert origin.peers == []


def test_the_guard_still_checks_every_url_with_an_upstream(sites):
    origin, _ = sites
    gate = _Gate()

    def deny(url):
        raise PermissionError("no")

    try:
        with ug.using_url_guard(deny, upstream_proxy=gate.url()):
            with pytest.raises(UrlRefusedError):
                ug.urlopen(f"{origin.base}/file.txt", timeout=10)
        assert gate.connects == [] and origin.peers == []
    finally:
        gate.close()


def test_bad_upstream_settings_are_rejected():
    with pytest.raises(ValueError):
        ug.set_url_guard(None, upstream_proxy=f"http://job:{TOKEN}@127.0.0.1:1")
    with pytest.raises(ValueError):
        with ug.using_url_guard(_allow, upstream_proxy="socks5://127.0.0.1:1080"):
            pass
    with pytest.raises(ValueError):
        with ug.using_url_guard(_allow, upstream_proxy="http://127.0.0.1"):  # no port
            pass
    with pytest.raises(ValueError):  # arcus's opener is what uses the upstream
        with ug.using_url_guard(_allow, urlopen=lambda req, **k: None,
                                upstream_proxy=f"http://job:{TOKEN}@127.0.0.1:1"):
            pass
    with pytest.raises(ValueError) as ei:
        ug.set_url_guard(_allow, upstream_proxy=f"ftp://job:{TOKEN}@127.0.0.1:1")
    assert TOKEN not in str(ei.value)


# ── gate mode: only the gate resolves names ─────────────────────────────────
# Local lookups would leak the target list past the gate. With an upstream
# proxy, arcus never resolves a target name itself (the guard still sees every
# URL by name); the gate resolves and applies its own address policy.


@pytest.fixture
def lookups(monkeypatch):
    seen: list[str] = []
    real = socket.getaddrinfo

    def spy(host, *a, **k):
        seen.append(str(host))
        return real(host, *a, **k)

    monkeypatch.setattr(socket, "getaddrinfo", spy)
    return seen


def _named(base):  # http://127.0.0.1:PORT -> http://site.test:PORT (only the gate knows it)
    return base.replace("127.0.0.1", "site.test")


def test_gate_mode_never_resolves_a_target_name_locally(sites, lookups):
    origin, other = sites
    gate = _Gate()
    seen_urls: list[str] = []

    def guard(url):
        seen_urls.append(url)

    try:
        with ug.using_url_guard(guard, upstream_proxy=gate.url()):
            with ug.urlopen(f"{_named(origin.base)}/file.txt", timeout=10) as r:
                assert r.read() == b"plain file body"
        assert not [h for h in lookups if h.endswith(".test")], lookups
        assert gate.connects[0][0] == f"site.test:{origin.port}"
        assert f"{_named(origin.base)}/file.txt" in seen_urls
        _all_through_gate(origin, gate)
    finally:
        gate.close()


def test_gate_mode_guard_checks_the_exact_tunnelled_host(sites, lookups):
    origin, _ = sites
    gate = _Gate()
    seen_urls: list[str] = []
    try:
        with ug.using_url_guard(seen_urls.append, upstream_proxy=gate.url()):
            with ug.urlopen(f"{_named(origin.base)}/file.txt", timeout=10) as r:
                r.read()
        assert f"http://site.test:{origin.port}/" in seen_urls, seen_urls
        assert not ug._safe_host("evil%2ecom") and ug._safe_host("fe80::1%en0")
    finally:
        gate.close()


def test_gate_mode_guard_proxy_never_resolves_locally(sites, lookups):
    origin, _ = sites
    gate = _Gate()
    try:
        with ug.using_url_guard(_allow, upstream_proxy=gate.url()):
            with ug.GuardProxy(_allow) as px:
                import urllib.request
                opener = urllib.request.build_opener(
                    urllib.request.ProxyHandler({"http": px.url}))
                with opener.open(f"{_named(origin.base)}/file.txt", timeout=10) as r:
                    assert r.read() == b"plain file body"
        assert not [h for h in lookups if h.endswith(".test")], lookups
        _all_through_gate(origin, gate)
    finally:
        gate.close()


def test_gate_mode_fetch_page_by_name(sites, lookups):
    origin, _ = sites
    gate = _Gate()
    try:
        with ug.using_url_guard(_allow, upstream_proxy=gate.url()):
            body = fp.fetch_page(f"{_named(origin.base)}/article")
        assert "Gate article" in body
        assert not [h for h in lookups if h.endswith(".test")], lookups
        _all_through_gate(origin, gate)
    finally:
        gate.close()


def test_gate_mode_guard_still_refuses_by_name(sites, lookups):
    origin, _ = sites
    gate = _Gate()

    def guard(url):
        if "site.test" in url:
            raise PermissionError("not on the list")

    try:
        with ug.using_url_guard(guard, upstream_proxy=gate.url()):
            with pytest.raises(UrlRefusedError):
                ug.urlopen(f"{_named(origin.base)}/file.txt", timeout=10)
        assert gate.connects == [] and origin.peers == []
    finally:
        gate.close()


def test_gate_mode_keeps_the_callers_read_timeout(sites):
    """The tunnel keeps urlopen's timeout: a silent origin times out, never hangs."""
    origin, _ = sites
    silent = socket.socket()
    silent.bind(("127.0.0.1", 0))
    silent.listen(8)  # accepts (via the backlog) and never answers
    gate = _Gate()
    try:
        import time
        t0 = time.monotonic()
        with ug.using_url_guard(_allow, upstream_proxy=gate.url()):
            with pytest.raises(Exception) as ei:
                ug.urlopen(f"http://127.0.0.1:{silent.getsockname()[1]}/x", timeout=1.5)
        assert time.monotonic() - t0 < 10, "the fetch ignored its timeout"
        assert "timed out" in str(ei.value).lower() or isinstance(
            getattr(ei.value, "reason", ei.value), TimeoutError), ei.value
    finally:
        gate.close()
        silent.close()


def test_gate_mode_guard_proxy_needs_its_own_credential(sites):
    """In gate mode the guard proxy holds the gate's token, so another local
    process can't borrow it: a client without the per-proxy credential gets
    407 and nothing reaches the gate."""
    origin, _ = sites
    gate = _Gate()
    try:
        with ug.GuardProxy(_allow, upstream=gate.url()) as px:
            assert px.credentials is not None and TOKEN not in px.url
            c = socket.create_connection(px.address, timeout=5)
            c.sendall(f"CONNECT 127.0.0.1:{origin.port} HTTP/1.1\r\n\r\n".encode())
            reply = c.recv(1024)
            c.close()
            assert reply.startswith(b"HTTP/1.1 407"), reply
            c = socket.create_connection(px.address, timeout=5)
            c.sendall(f"GET {origin.base}/file.txt HTTP/1.1\r\nHost: x\r\n"
                      "Proxy-Authorization: Basic YXJjdXM6d3Jvbmc=\r\n\r\n".encode())
            reply = c.recv(1024)
            c.close()
            assert reply.startswith(b"HTTP/1.1 407"), reply
        assert gate.connects == [] and origin.peers == []
        with ug.GuardProxy(_allow) as plain:  # no upstream: unchanged, no credential
            assert plain.credentials is None and "@" not in plain.url
    finally:
        gate.close()


def test_guard_proxy_refuses_a_host_with_a_bare_line_feed():
    """A local client can't smuggle a name past the guard: a CONNECT target
    with a bare LF (which urlsplit would drop) is a 400, nothing goes upstream."""
    gate = _Gate()
    seen: list[str] = []
    try:
        with ug.GuardProxy(lambda u: seen.append(u), upstream=gate.url()) as px:
            c = socket.create_connection(px.address, timeout=5)
            auth = base64.b64encode(":".join(px.credentials).encode()).decode()
            c.sendall(b"CONNECT evil.test\n.allowed.test:443 HTTP/1.1\r\n"
                      + f"Proxy-Authorization: Basic {auth}\r\n\r\n".encode())
            reply = c.recv(1024)
            c.close()
        assert reply.startswith(b"HTTP/1.1 400"), reply
        assert gate.connects == [] and seen == []
    finally:
        gate.close()


# ── the guard proxy (Chromium, yt-dlp) ──────────────────────────────────────


def test_guard_proxy_chains_to_the_gate(sites):
    origin, _ = sites
    gate = _Gate()
    try:
        with ug.using_url_guard(_allow, upstream_proxy=gate.url()):
            with ug.GuardProxy(_allow) as px:
                import urllib.request
                opener = urllib.request.build_opener(
                    urllib.request.ProxyHandler({"http": px.url}))
                with opener.open(f"{origin.base}/file.txt", timeout=10) as r:
                    assert r.read() == b"plain file body"
        _all_through_gate(origin, gate)
    finally:
        gate.close()


def test_fetch_page_page_and_subresources_go_through_the_gate(sites):
    origin, _ = sites
    gate = _Gate()
    try:
        with ug.using_url_guard(_allow, upstream_proxy=gate.url()):
            body = fp.fetch_page(f"{origin.base}/article")
        assert "Gate article" in body and "egress gate" in body
        assert "/article" in origin.hits
        _all_through_gate(origin, gate)
    finally:
        gate.close()


def test_ytdlp_guard_proxy_carries_the_upstream():
    from arcus.provider_runtime.providers.youtube import ytdlp_adapter as ya
    gate = _Gate()
    try:
        with ug.using_url_guard(_allow, upstream_proxy=gate.url()):
            with ya._guarded("https://www.youtube.com/watch?v=x") as (_g, proxy):
                assert proxy is not None and proxy.upstream is not None
                assert proxy.upstream.port == gate.port
                assert TOKEN not in repr(proxy.upstream)
    finally:
        gate.close()


def test_fetch_page_fails_when_the_gate_refuses(sites):
    origin, _ = sites
    gate = _Gate(refuse=True)
    try:
        with ug.using_url_guard(_allow, upstream_proxy=gate.url()):
            with pytest.raises(UrlRefusedError) as ei:
                fp.fetch_page(f"{origin.base}/article")
        assert TOKEN not in str(ei.value)
        assert origin.peers == []
    finally:
        gate.close()


def test_fetch_page_fails_on_a_wrong_token(sites):
    origin, _ = sites
    gate = _Gate()
    try:
        with ug.using_url_guard(_allow, upstream_proxy=gate.url("wrong-token-xyz")):
            try:
                body = fp.fetch_page(f"{origin.base}/article")
            except Exception as e:  # noqa: BLE001 — any failure, as long as it fails
                err = f"{type(e).__name__}: {e}"
            else:
                pytest.fail(f"fetched through a gate that refused the token: {body[:80]!r}")
        assert "wrong-token-xyz" not in err
        assert origin.peers == []
    finally:
        gate.close()
