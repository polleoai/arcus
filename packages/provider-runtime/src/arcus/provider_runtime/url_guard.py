"""Caller-supplied URL policy for every network fetch arcus makes.

arcus stays policy-free: it does not decide which hosts are allowed. A caller
that hands arcus untrusted URLs installs a guard — a callable
``guard(url: str) -> None`` that raises to refuse — and arcus applies it to
*every* URL and connection it is about to make, not just the first URL:

- urllib fetches (downloads, HEAD probes, t.co resolution, static HTML): the
  input URL, every redirect hop before it is requested, and the final URL;
  and for every connection (each hop) the name is resolved once, *every*
  resolved address is checked, and the connection goes only to an address
  it checked (DNS pinned; https keeps SNI and certificate checks on the
  hostname);
- the headless browser and yt-dlp: all of their traffic is forced through a
  per-fetch **guard proxy** (127.0.0.1, random port, lives only for that
  fetch). The proxy checks every request / CONNECT target — including every
  redirect hop — resolves the name itself, checks *every* resolved address,
  and connects only to an address it checked (DNS pinned). The browser also
  checks each request's full URL before it is sent, runs with QUIC, DNS
  prefetch and non-proxied WebRTC disabled, and has WebRTC removed from pages.

Guard contract: return ``None`` to allow; raise (any exception) to refuse.
Anything else — e.g. a predicate returning ``True``/``False`` — is treated as
a refusal (fail closed), with a reason saying so. The guard is called with
the URLs being fetched AND, for pinning, with IP-literal URLs of the form
``scheme://<ip>:<port>/`` (IPv6 bracketed) — one per address the host
resolved to. A hostname-allowlist guard must therefore also allow the
addresses its hostnames resolve to (e.g. allow any IP-literal URL that its
address policy accepts).

Gate mode (``upstream_proxy=`` on :func:`set_url_guard` / :func:`using_url_guard`):
every connection is an HTTP CONNECT tunnel through the caller's own forward
proxy, with its proxy auth, and arcus never resolves a target name itself, so
no lookup leaves the machine outside the proxy. The guard still sees every URL
and redirect hop by name, but no IP-literal URLs: the proxy resolves and
enforces the address policy. A proxy that refuses (403) gives
:class:`UrlRefusedError`; one that is unreachable or answers otherwise fails the
fetch (:class:`UpstreamProxyError`). There is never a direct fallback.
Environment and system proxy settings stay ignored.

Scoping: ``set_url_guard()`` sets the process default; ``using_url_guard()``
overrides it for the current thread / async task only (a ContextVar), so
overlapping scopes in other threads never affect each other. Every fetch
snapshots the guard at entry and uses that snapshot for its whole duration.
New threads — including ``ThreadPoolExecutor`` workers — do NOT inherit a
``using_url_guard`` scope. Consumers that fetch from pools should use
``set_url_guard()`` (or run the work in ``contextvars.copy_context()``);
arcus warns once (RuntimeWarning) if a fetch starts unguarded in a thread
while a scoped guard is active elsewhere.

Why module-level and not a field on ExtractionContext: some fetches happen
outside ``extract()`` (``Provider.predict_slug`` may fetch metadata), and the
vendored fetch helpers are plain functions consumers call directly.

With no guard installed, behaviour is identical to earlier releases.

A refused page (the input URL, a redirect of it, or a navigation of the page
being extracted) raises :class:`UrlRefusedError`; providers never turn it into
a silent empty result. A refused sub-resource (image, frame, script, worker
request, WebSocket, popup) is blocked and the page is still extracted. If the
guard proxy cannot start or stops mid-fetch, the fetch fails — it never runs
unproxied.
"""

from __future__ import annotations

import base64
import contextlib
import contextvars
import functools
import hmac
import http.client
import os
import secrets
import selectors
import shutil
import socket
import threading
import time
import urllib.request
import warnings
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

from . import fetch_policy

UrlGuard = Callable[[str], None]
UrlOpen = Callable[..., Any]

__all__ = [
    "GuardProxy",
    "UpstreamProxyError",
    "UrlGuard",
    "UrlRefusedError",
    "check_url",
    "download",
    "get_url_guard",
    "set_url_guard",
    "urlopen",
    "using_url_guard",
]


class UrlRefusedError(Exception):
    """The caller's URL guard refused a URL arcus was about to fetch.

    Deliberately NOT a subclass of OSError/URLError: the fetch helpers'
    soft-fail ``except OSError`` handlers must never swallow a refusal.
    """

    def __init__(self, url: str, reason: str = "") -> None:
        self.url = url
        self.reason = reason
        super().__init__(f"URL refused by guard: {url}" + (f" ({reason})" if reason else ""))


# ── guard registry ──────────────────────────────────────────────────────────

_lock = threading.Lock()
_default: tuple[UrlGuard | None, UrlOpen | None, Any] = (None, None, None)
_UNSET = object()
_scoped: contextvars.ContextVar[Any] = contextvars.ContextVar("arcus_url_guard", default=_UNSET)


# ── upstream proxy (an egress gate) ─────────────────────────────────────────

class UpstreamProxyError(OSError):
    """The caller's upstream proxy could not be used for a connection
    (unreachable, a non-200 answer to CONNECT other than a refusal, a
    malformed answer). The fetch fails; it never connects directly."""


class _Upstream:
    """A parsed upstream proxy. Its credentials are never part of a message."""

    __slots__ = ("host", "port", "auth")

    def __init__(self, host: str, port: int, auth: str | None) -> None:
        self.host, self.port, self.auth = host, port, auth

    @property
    def display(self) -> str:
        return f"{_host_for_url(self.host)}:{self.port}"

    def __repr__(self) -> str:
        return f"<upstream proxy {self.display}>"


def _parse_upstream(value: Any) -> _Upstream | None:
    """None, an ``_Upstream``, or ``http://[user[:password]@]host:port``. The
    value itself is never echoed in an error (it may hold a token)."""
    if value is None or isinstance(value, _Upstream):
        return value
    if not isinstance(value, str):
        raise ValueError("upstream_proxy must be an http://host:port URL")
    try:
        sp = urlsplit(value)
        host, port = sp.hostname, sp.port
    except ValueError:
        raise ValueError("upstream_proxy is not a valid URL") from None
    if sp.scheme.lower() != "http":
        raise ValueError("upstream_proxy must use http:// (an HTTP CONNECT proxy)")
    if not host or not port:
        raise ValueError("upstream_proxy needs a host and a port")
    if sp.path not in ("", "/") or sp.query or sp.fragment:
        raise ValueError("upstream_proxy must be just http://[user:token@]host:port")
    auth = None
    if sp.username is not None:
        cred = f"{unquote(sp.username)}:{unquote(sp.password or '')}"
        auth = "Basic " + base64.b64encode(cred.encode("utf-8")).decode("ascii")
    return _Upstream(host, port, auth)


def _make_state(guard: UrlGuard | None, urlopen: UrlOpen | None,
                upstream_proxy: Any) -> tuple[UrlGuard | None, UrlOpen | None, Any]:
    up = _parse_upstream(upstream_proxy)
    if up is not None and guard is None:
        raise ValueError("upstream_proxy needs a URL guard")
    if up is not None and urlopen is not None:
        raise ValueError("upstream_proxy is used by arcus's own opener; "
                         "it cannot be combined with a urlopen override")
    return (guard, urlopen if guard is not None else None, up)


def _safe_host(host: str) -> bool:
    """A host name or IP literal made only of the characters one can hold
    (letters, digits, ``.``, ``-``, ``_``, and ``:``/``%`` for IPv6): no whitespace,
    control or non-ASCII character can reach a request line or the guard,
    which may read such a name differently (``urlsplit`` drops CR/LF/tab)."""
    if not host or ("%" in host and ":" not in host):  # % only as an IPv6 zone
        return False
    return all(c.isascii() and (c.isalnum() or c in ".-_:%") for c in host)


def _tunnel(up: _Upstream, host: str, port: int, timeout: float, url: str,
            io_timeout: Any = None) -> socket.socket:
    """A socket to ``host:port`` through the upstream proxy (HTTP CONNECT,
    with its proxy auth). The target is named, not an address: the proxy
    applies its own policy and resolution. 403 from the proxy raises
    :class:`UrlRefusedError`; anything else that is not 200 raises
    :class:`UpstreamProxyError`. The proxy's own address is configuration,
    so it is not passed to the guard. ``timeout`` bounds the connect and the
    CONNECT exchange; the returned socket gets ``io_timeout`` (None = blocking)."""
    if not _safe_host(host):
        raise UpstreamProxyError(f"refusing to CONNECT to a malformed host {host!r}")
    target = f"{_host_for_url(host)}:{port}"
    try:
        s = socket.create_connection((up.host, up.port), timeout=timeout)
    except OSError as e:
        raise UpstreamProxyError(
            f"upstream proxy {up.display} unreachable: {type(e).__name__}: {e.strerror or e}"
        ) from None
    try:
        s.settimeout(timeout)
        head = f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n"
        if up.auth:
            head += f"Proxy-Authorization: {up.auth}\r\n"
        s.sendall((head + "\r\n").encode("latin-1"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            if len(buf) > 65536:
                raise UpstreamProxyError(f"upstream proxy {up.display}: answer too long")
            chunk = s.recv(4096)
            if not chunk:
                raise UpstreamProxyError(
                    f"upstream proxy {up.display} closed the connection to CONNECT {target}")
            buf += chunk
        status_line, _, _ = buf.partition(b"\r\n")
        parts = status_line.decode("latin-1").split(" ", 2)
        code = parts[1] if len(parts) >= 2 and parts[0].startswith("HTTP/") else ""
        if code == "403":
            raise UrlRefusedError(url, f"refused by the upstream proxy {up.display} (403)")
        if code != "200":
            raise UpstreamProxyError(
                f"upstream proxy {up.display} answered {code or 'garbage'} to CONNECT {target}")
        if not buf.endswith(b"\r\n\r\n") or buf.count(b"\r\n\r\n") != 1:
            raise UpstreamProxyError(
                f"upstream proxy {up.display} sent data before the tunnel was used")
        s.settimeout(io_timeout)
        return s
    except BaseException:
        s.close()
        raise


def set_url_guard(guard: UrlGuard | None, *, urlopen: UrlOpen | None = None,
                  upstream_proxy: str | None = None) -> None:
    """Install (or, with ``None``, remove) the process-wide default URL guard.

    ``urlopen`` optionally replaces arcus's own urllib opener for the plain
    HTTP paths (e.g. one that pins the address the policy approved). It must
    accept ``(request, timeout=...)`` like ``urllib.request.urlopen``; it then
    owns redirect-hop checks (arcus still checks the initial and final URLs).

    ``upstream_proxy`` (``"http://user:token@host:port"``) sends every guarded
    connection through the caller's own forward proxy, e.g. an egress gate:
    see :func:`_tunnel`. It is only ever taken from here, never from the
    environment, and needs a guard and arcus's own opener.
    """
    global _default
    state = _make_state(guard, urlopen, upstream_proxy)
    with _lock:
        _default = state


_active_scopes = 0  # using_url_guard blocks currently open, in any thread
_warned_unscoped_worker = False


def _current() -> tuple[UrlGuard | None, UrlOpen | None]:
    return _snapshot()[:2]


def _current_upstream() -> Any:
    """The upstream proxy in effect (an internal :class:`_Upstream`), or None."""
    return _snapshot()[2]


def _snapshot() -> tuple[UrlGuard | None, UrlOpen | None, Any]:
    """(guard, urlopen override, upstream proxy) in effect, taken together."""
    global _warned_unscoped_worker
    scoped = _scoped.get()
    cur = _default if scoped is _UNSET else scoped
    if (cur[0] is None and scoped is _UNSET and _active_scopes > 0
            and not _warned_unscoped_worker):
        _warned_unscoped_worker = True
        warnings.warn(
            "arcus: a using_url_guard() scope is active in another thread, but this "
            "thread has no URL guard, so its fetches are unguarded. Scopes are not "
            "inherited by new threads or thread-pool workers: use set_url_guard() "
            "for process-wide protection, or run the work in "
            "contextvars.copy_context().",
            RuntimeWarning, stacklevel=3)
    return cur


def get_url_guard() -> UrlGuard | None:
    """The guard in effect for the current thread / task (scope, else default)."""
    return _current()[0]


@contextlib.contextmanager
def using_url_guard(guard: UrlGuard | None, *, urlopen: UrlOpen | None = None,
                    upstream_proxy: Any = None) -> Iterator[None]:
    """Scope a guard to a ``with`` block in the current thread / async task.

    Other threads keep their own scope (or the process default); a thread
    started inside the block does NOT inherit it unless run in a copied
    context (``contextvars.copy_context().run``). ``upstream_proxy`` is as for
    :func:`set_url_guard`.
    """
    global _active_scopes
    token = _scoped.set(_make_state(guard, urlopen, upstream_proxy))
    if guard is not None:
        with _lock:
            _active_scopes += 1
    try:
        yield
    finally:
        _scoped.reset(token)
        if guard is not None:
            with _lock:
                _active_scopes -= 1


def check_url(url: str, guard: Any = _UNSET) -> None:
    """Run the guard (the given snapshot, else the current one) on ``url``.

    No-op when no guard is in effect. Any exception the guard raises — or any
    non-None return value — becomes :class:`UrlRefusedError`.
    """
    g = get_url_guard() if guard is _UNSET else guard
    if g is None:
        return
    try:
        result = g(url)
    except UrlRefusedError:
        raise
    except Exception as e:  # the guard's own refusal type is caller-defined
        raise UrlRefusedError(url, str(e) or type(e).__name__) from e
    if result is not None:
        raise UrlRefusedError(
            url, f"guard returned {result!r}; a guard must return None to allow and raise to refuse")


def is_refused(url: str, guard: Any = _UNSET) -> bool:
    try:
        check_url(url, guard)
    except UrlRefusedError:
        return True
    return False


# ── urllib ──────────────────────────────────────────────────────────────────

def _require_http(url: str) -> None:
    """Under a guard only http(s) is fetched: urllib's other handlers (ftp:,
    file:, data:) resolve and connect on their own, outside the pinning."""
    scheme = urlsplit(url).scheme.lower()
    if scheme not in ("http", "https"):
        raise UrlRefusedError(url, f"scheme {scheme or '(none)'!r} is not fetched under a URL guard")


class _GuardedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Re-checks every redirect hop BEFORE urllib requests it."""

    def __init__(self, guard: UrlGuard) -> None:
        super().__init__()
        self._guard = guard

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        hop = urljoin(req.full_url, newurl)
        _require_http(hop)
        check_url(hop, self._guard)
        _before_request(hop)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _RulesRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Unguarded, with robots.txt / rate limit on: each hop is checked first."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _before_request(urljoin(req.full_url, newurl))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _before_request(url: str) -> None:
    from . import fetch_rules  # imports this module

    fetch_rules.before_request(url)


def _bounded_getaddrinfo(host: str, port: int, timeout: float) -> list:
    """getaddrinfo bounded by ``timeout`` (it has no timeout of its own).
    Raises what getaddrinfo raises, or TimeoutError."""
    box: list = []

    def run() -> None:
        try:
            box.append(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
        except OSError as e:
            box.append(e)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    if not box:
        raise TimeoutError(f"DNS lookup timed out: {host}")
    if isinstance(box[0], OSError):
        raise box[0]
    return box[0]


def _checked_addresses(scheme: str, host: str, port: int, guard: UrlGuard,
                       timeout: float) -> list[tuple[int, Any]]:
    """Resolve ``host`` once; every address must pass the guard (as an
    IP-literal URL), else UrlRefusedError: a mixed answer is a rebinding
    signal. Returns (family, sockaddr) pairs to connect to, in order."""
    infos = _bounded_getaddrinfo(host, port, timeout)
    if not infos:
        raise socket.gaierror(f"{host}: no address")
    addrs = []
    for family, _t, _p, _c, sockaddr in infos:
        check_url(f"{scheme}://{_host_for_url(sockaddr[0])}:{sockaddr[1]}/", guard)
        addrs.append((family, sockaddr))
    return addrs


_DNS_TIMEOUT = 10.0


def _pinned_create_connection(scheme: str, guard: UrlGuard,
                              upstream: Any = None) -> Callable[..., socket.socket]:
    """A ``socket.create_connection`` for http.client that connects only to
    checked addresses of the host — never re-resolved. With an upstream proxy
    the addresses are still checked, and the connection is a tunnel through
    the upstream instead (never a direct one)."""
    def create(address: tuple[str, int], timeout: Any = socket._GLOBAL_DEFAULT_TIMEOUT,
               source_address: Any = None, *args: Any, **kwargs: Any) -> socket.socket:
        host, port = address
        numeric = isinstance(timeout, (int, float))
        dns_timeout = timeout if numeric and timeout else _DNS_TIMEOUT
        last: OSError | None = None
        if upstream is not None:
            # Gate mode: the name is never resolved here (a local lookup would
            # leak the target past the gate). The guard has checked the URL by
            # name; the gate resolves it and applies its own address policy.
            if numeric:
                io_timeout = timeout
            elif timeout is socket._GLOBAL_DEFAULT_TIMEOUT:
                io_timeout = socket.getdefaulttimeout()
            else:
                io_timeout = None
            # The guard read the URL; check the exact host http.client will
            # tunnel to as well, so the two readings can't differ.
            target_url = f"{scheme}://{_host_for_url(host)}:{port}/"
            check_url(target_url, guard)
            s = _tunnel(upstream, host, port, dns_timeout, target_url, io_timeout)
            if source_address:  # a tunnel has no local bind; refuse rather than ignore
                s.close()
                raise UpstreamProxyError("source_address is not supported through an upstream proxy")
            return s
        for family, sockaddr in _checked_addresses(scheme, host, port, guard, dns_timeout):
            s = socket.socket(family, socket.SOCK_STREAM)
            try:
                if numeric:
                    s.settimeout(timeout)
                if source_address:
                    s.bind(source_address)
                s.connect(sockaddr)  # the checked address
                return s
            except OSError as e:
                s.close()
                last = e
        raise last if last is not None else OSError(f"could not connect to {host}")
    return create


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, *args: Any, arcus_guard: UrlGuard, arcus_upstream: Any = None,
                 **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._create_connection = _pinned_create_connection("http", arcus_guard, arcus_upstream)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    # TCP to a checked address; HTTPSConnection.connect then wraps it with
    # server_hostname=self.host, so SNI and the certificate check use the name.
    def __init__(self, *args: Any, arcus_guard: UrlGuard, arcus_upstream: Any = None,
                 **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._create_connection = _pinned_create_connection("https", arcus_guard, arcus_upstream)


class _PinnedHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, guard: UrlGuard, upstream: Any = None) -> None:
        super().__init__()
        self._guard = guard
        self._upstream = upstream

    def http_open(self, req):
        return self.do_open(functools.partial(_PinnedHTTPConnection, arcus_guard=self._guard,
                                              arcus_upstream=self._upstream), req)


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, guard: UrlGuard, upstream: Any = None) -> None:
        super().__init__()
        self._guard = guard
        self._upstream = upstream

    def https_open(self, req):
        return self.do_open(functools.partial(_PinnedHTTPSConnection, arcus_guard=self._guard,
                                              arcus_upstream=self._upstream),
                            req, context=self._context)


def urlopen(req: urllib.request.Request | str, timeout: float | None = None) -> Any:
    """``urllib.request.urlopen`` with the guard on every hop.

    Raises :class:`UrlRefusedError` on a refused URL; otherwise raises what
    urllib raises.
    """
    guard, override, upstream = _snapshot()  # snapshot for the whole fetch
    kwargs: dict[str, Any] = {}
    if timeout is not None:
        kwargs["timeout"] = timeout
    ua = fetch_policy.current_user_agent()
    if ua is not None:  # the caller's agent replaces any a call site set
        if isinstance(req, str):
            req = urllib.request.Request(req)
        req.add_header("User-Agent", ua)
    rules = fetch_policy.get_fetch_policy().rules_active
    if guard is None:
        if not rules:  # exactly the pre-0.7.1 call
            return urllib.request.urlopen(req, **kwargs)
        if isinstance(req, str):
            req = urllib.request.Request(req)
        _before_request(req.full_url)
        return urllib.request.build_opener(_RulesRedirectHandler()).open(req, **kwargs)
    if isinstance(req, str):
        req = urllib.request.Request(req)
    _require_http(req.full_url)
    check_url(req.full_url, guard)
    _before_request(req.full_url)
    if override is not None:
        resp = override(req, **kwargs)
    else:
        # ProxyHandler({}): no environment or system proxy may route a
        # guarded fetch (HTTP(S)_PROXY, NO_PROXY, macOS proxy exceptions).
        # The pinned handlers resolve each connection's host once, check every
        # address and connect only to a checked one — on every hop (#27).
        resp = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _GuardedRedirectHandler(guard),
            _PinnedHTTPHandler(guard, upstream),
            _PinnedHTTPSHandler(guard, upstream)).open(req, **kwargs)
    try:
        check_url(resp.geturl(), guard)
    except UrlRefusedError:
        resp.close()
        raise
    return resp


def download(url: str, dest: str, timeout: float | None = None) -> None:
    """Guarded replacement for ``urllib.request.urlretrieve(url, dest)``."""
    policy = fetch_policy.get_fetch_policy()
    if policy.text_only:
        from . import fetch_rules

        fetch_rules.refuse_in_text_only(url, "downloading a file")
    if get_url_guard() is None and policy.user_agent is None and not policy.rules_active:
        urllib.request.urlretrieve(url, dest)  # exactly the pre-0.7.1 call
        return
    with urlopen(url, timeout=timeout) as resp, open(dest, "wb") as f:
        shutil.copyfileobj(resp, f)


# ── proxy environment ───────────────────────────────────────────────────────
#
# Nothing here mutates the process environment. Instead, while a guarded call
# runs in a thread / task (a ContextVar), the two hooks CPython's urllib uses
# to read proxy settings — `urllib.request.proxy_bypass` (consulted by every
# ProxyHandler, including yt-dlp's urllib handler; on macOS it falls back to
# the System Settings exceptions) and `urllib.request.getproxies` — answer
# "no bypass" / "no proxies". Every other thread sees the originals, so
# unguarded code keeps its normal environment and system proxy behaviour.

_guarded_routing: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "arcus_guarded_routing", default=False)
_hook_lock = threading.Lock()


def _is_proxy_var(name: str) -> bool:
    # CPython treats ANY variable ending in _proxy, in any case, as a proxy setting.
    return name.lower().endswith("_proxy")


def _install_routing_hooks() -> None:
    """Idempotently wrap urllib.request.proxy_bypass / getproxies (re-wraps if
    something replaced them since)."""
    with _hook_lock:
        for name, guarded_value in (("proxy_bypass", False), ("getproxies", None)):
            current = getattr(urllib.request, name)
            if getattr(current, "_arcus_routing_hook", False):
                continue

            def make(orig: Callable[..., Any], value: Any) -> Callable[..., Any]:
                def hook(*args: Any, **kwargs: Any) -> Any:
                    if _guarded_routing.get():
                        return {} if value is None else value
                    return orig(*args, **kwargs)

                hook._arcus_routing_hook = True  # type: ignore[attr-defined]
                hook.__wrapped__ = orig  # type: ignore[attr-defined]
                return hook

            setattr(urllib.request, name, make(current, guarded_value))


@contextlib.contextmanager
def proxy_settings_ignored() -> Iterator[None]:
    """For the current thread / task only: environment and OS proxy settings
    cannot add a proxy or a bypass to urllib-based routing."""
    _install_routing_hooks()
    token = _guarded_routing.set(True)
    try:
        yield
    finally:
        _guarded_routing.reset(token)


def clean_proxy_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """A copy of the environment without any proxy variable (any `*_proxy`,
    any case) — for a guarded subprocess such as the browser."""
    return {k: v for k, v in (os.environ if base is None else base).items()
            if not _is_proxy_var(k)}


# ── guard proxy ─────────────────────────────────────────────────────────────

_LIVE_PROXIES: set[GuardProxy] = set()  # test hook + leak visibility
_HOP_HEADERS = {"proxy-connection", "connection", "keep-alive", "proxy-authorization",
                "proxy-authenticate", "te", "trailer", "upgrade"}


def _request_body_length(headers: list[str]) -> int | None:
    """Body length from Content-Length, or None to refuse the request: any
    Transfer-Encoding, a non-decimal or negative value, or several
    Content-Length values that disagree (request-smuggling shapes)."""
    values = set()
    for h in headers:
        name, _, value = h.partition(":")
        name = name.strip().lower()
        if name == "transfer-encoding":
            return None
        if name == "content-length":
            for v in value.split(","):
                values.add(v.strip())
    if not values:
        return 0
    if len(values) != 1:
        return None
    (v,) = values
    if not (v.isascii() and v.isdigit()) or len(v) > 18:  # rejects "-5", "+5", "", "abc", "²"
        return None
    return int(v)


_BAD_REQUEST = (b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n"
                b"Connection: close\r\n\r\n")


def _valid_port(port: int) -> bool:
    return 0 < port < 65536


def _parse_connect_target(target: str) -> tuple[str, int] | None:
    """`host:port` / `[v6]:port` of a CONNECT, or None if malformed."""
    if target.startswith("["):
        end = target.find("]")
        if end < 0 or target[end + 1:end + 2] != ":":
            return None
        host, port_s = target[1:end], target[end + 2:]
    else:
        host, sep, port_s = target.rpartition(":")
        if not sep or ":" in host or "[" in host or "]" in host:
            return None
    if not _safe_host(host) or not (port_s.isascii() and port_s.isdigit()) or len(port_s) > 5 \
            or not _valid_port(int(port_s)):
        return None
    return host, int(port_s)


def _parse_http_target(target: str):
    """(split, host, port) of an absolute http:// request target, or None if
    malformed (urlsplit raises ValueError on e.g. a bad IPv6 bracket or port)."""
    try:
        sp = urlsplit(target)
        host = sp.hostname
        port = sp.port or 80
    except ValueError:
        return None
    if sp.scheme.lower() != "http" or not host or not _valid_port(port):
        return None
    if not _safe_host(host) or any(c.isspace() or ord(c) < 0x20 or ord(c) == 0x7f
                                   for c in target):
        return None
    return sp, host, port


def _host_for_url(host: str) -> str:
    return f"[{host}]" if ":" in host else host


class GuardProxy:
    """Per-fetch HTTP/CONNECT proxy that enforces a guard snapshot.

    For every client request it: checks the target URL (plain HTTP: the full
    absolute URL; CONNECT: ``scheme://host:port/``), resolves the host ONCE,
    checks every resolved address as an IP-literal URL (refusing the request
    if ANY address is refused — a mixed answer is a rebinding signal), then
    connects only to those checked addresses. Plain-HTTP requests are sent
    one per upstream connection (``Connection: close``) so a kept-alive client
    connection can never reuse an approved upstream for a different target.

    Bounds: ``connect_timeout`` per DNS lookup and per upstream connect,
    ``idle_timeout`` on any silent connection, ``total_timeout`` wall-clock per
    client connection, at most ``max_connections`` concurrent client
    connections (extra ones are closed at once).

    Plain HTTP is strictly one request per client connection: the request's
    body is streamed by its Content-Length (chunked, negative, non-numeric or
    conflicting lengths are refused), anything the client sends after it is never forwarded, and the
    response is rewritten to ``Connection: close`` so the client reconnects
    (and is re-checked) for its next request.

    Listens on 127.0.0.1 only, on a random port, for the life of one fetch.
    It is unauthenticated: another local process could use it while it runs,
    but only under the same guard.

    ``kill()`` simulates/flags an abnormal stop; ``failed`` is then True and
    the fetch using it must fail.
    """

    def __init__(self, guard: UrlGuard, *, max_connections: int = 64,
                 connect_timeout: float = 10.0, idle_timeout: float = 30.0,
                 total_timeout: float = 300.0, upstream: Any = _UNSET) -> None:
        if guard is None:
            raise ValueError("GuardProxy needs a guard")
        self.guard = guard
        # The caller's upstream proxy (set with the guard) unless given: every
        # checked connection is then a tunnel through it, never a direct one.
        # A caller that took its guard snapshot elsewhere (another thread or
        # scope) must pass upstream= from the same _snapshot(), as fetch_page
        # and the yt-dlp adapter do.
        self.upstream = (_current_upstream() if upstream is _UNSET
                         else _parse_upstream(upstream))
        # In gate mode this proxy holds the gate's credentials, so it is not
        # open to every local process: its clients (the fetch's own browser or
        # yt-dlp) must send this per-proxy credential (Basic proxy auth).
        self._client_user = self._client_secret = None
        self._client_auth = None
        if self.upstream is not None:
            self._client_user = "arcus"
            self._client_secret = secrets.token_urlsafe(24)
            self._client_auth = "Basic " + base64.b64encode(
                f"{self._client_user}:{self._client_secret}".encode()).decode()
        self.max_connections = max_connections
        self.connect_timeout = connect_timeout  # also bounds each DNS lookup
        self.total_timeout = total_timeout  # wall-clock cap per client connection
        self.idle_timeout = idle_timeout
        self.refused: list[tuple[str, str]] = []
        self.refused_hostports: set[tuple[str, int]] = set()
        self.failed = False
        self.peak_connections = 0
        self._active = 0
        self._socks: set[socket.socket] = set()
        self._mu = threading.Lock()
        self._closed = False
        self._listener: socket.socket | None = None
        self.address: tuple[str, int] = ("127.0.0.1", 0)

    # lifecycle
    def start(self) -> GuardProxy:
        ls = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        ls.bind(("127.0.0.1", 0))
        ls.listen(128)
        self._listener = ls
        self.address = ls.getsockname()
        threading.Thread(target=self._accept_loop, daemon=True,
                         name=f"arcus-guard-proxy-{self.address[1]}").start()
        _LIVE_PROXIES.add(self)
        return self

    @property
    def url(self) -> str:
        """The proxy URL for a client, with its credential in gate mode."""
        if self._client_secret is not None:
            return (f"http://{self._client_user}:{self._client_secret}"
                    f"@{self.address[0]}:{self.address[1]}")
        return self.server

    @property
    def server(self) -> str:
        """The proxy URL without credentials (Playwright's ``server``)."""
        return f"http://{self.address[0]}:{self.address[1]}"

    @property
    def credentials(self) -> tuple[str, str] | None:
        """(username, password) a client must send in gate mode, else None."""
        if self._client_secret is None:
            return None
        return self._client_user, self._client_secret

    def _client_authorised(self, header_lines: list[str]) -> bool:
        if self._client_auth is None:
            return True
        ok = False
        for h in header_lines:
            name, _, value = h.partition(":")
            if name.strip().lower() == "proxy-authorization":
                ok = hmac.compare_digest(value.strip().encode("latin-1"),
                                         self._client_auth.encode("latin-1")) or ok
        return ok

    def _shutdown(self) -> None:
        with self._mu:
            self._closed = True
            socks = list(self._socks)
            self._socks.clear()
        if self._listener is not None:
            with contextlib.suppress(OSError):
                self._listener.close()
        for s in socks:
            with contextlib.suppress(OSError):
                s.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                s.close()
        _LIVE_PROXIES.discard(self)

    def stop(self) -> None:
        self._shutdown()

    def kill(self) -> None:
        self.failed = True
        self._shutdown()

    def __enter__(self) -> GuardProxy:
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()

    # internals
    def _track(self, s: socket.socket) -> bool:
        with self._mu:
            if self._closed:
                return False
            self._socks.add(s)
            return True

    def _untrack(self, s: socket.socket) -> None:
        with self._mu:
            self._socks.discard(s)
        with contextlib.suppress(OSError):
            s.close()

    def _accept_loop(self) -> None:
        assert self._listener is not None
        while True:
            try:
                client, _ = self._listener.accept()
            except OSError:
                if not self._closed:
                    self.failed = True  # listener died under a running fetch
                return
            with self._mu:
                over = self._active >= self.max_connections or self._closed
                if not over:
                    self._active += 1
                    self.peak_connections = max(self.peak_connections, self._active)
            if over:
                with contextlib.suppress(OSError):
                    client.close()
                continue
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    def _refuse(self, url: str, reason: str, host: str, port: int) -> None:
        with self._mu:
            self.refused.append((url, reason))
            self.refused_hostports.add((host.lower(), port))

    def _check(self, url: str) -> str | None:
        try:
            check_url(url, self.guard)
        except UrlRefusedError as e:
            return e.reason or "refused"
        return None

    def _resolve_checked(self, scheme: str, host: str, port: int, url: str):
        """Resolve once; every address must pass. Returns sockaddr list."""
        why = self._check(url)
        if why:
            self._refuse(url, why, host, port)
            return None
        if self.upstream is not None:
            return [None]  # gate mode: never resolved here; _open tunnels by name
        infos = self._getaddrinfo(host, port)
        if not infos:
            return []
        addrs = []
        for family, _t, _p, _c, sockaddr in infos:
            ip = sockaddr[0]
            ip_url = f"{scheme}://{_host_for_url(ip)}:{port}/"
            why = self._check(ip_url)
            if why:
                self._refuse(ip_url, why, host, port)
                return None
            addrs.append((family, sockaddr))
        return addrs

    def _getaddrinfo(self, host: str, port: int) -> list:
        """getaddrinfo bounded by connect_timeout; [] on failure or timeout."""
        try:
            return _bounded_getaddrinfo(host, port, self.connect_timeout)
        except OSError:  # includes TimeoutError
            return []

    def _connect(self, addrs) -> socket.socket | None:
        for family, sockaddr in addrs:
            s = socket.socket(family, socket.SOCK_STREAM)
            s.settimeout(self.connect_timeout)
            try:
                s.connect(sockaddr)  # the checked address — never re-resolved
            except OSError:
                s.close()
                continue
            if not self._track(s):
                s.close()
                return None
            return s
        return None

    def _open(self, addrs, host: str, port: int, url: str):
        """(socket, "") to the checked target: a direct connection, or a tunnel
        through the upstream proxy. (None, "refused") when the upstream
        refused the target (recorded like a guard refusal), (None, "failed")
        when nothing could be connected."""
        if self.upstream is None:
            s = self._connect(addrs)
            return (s, "") if s is not None else (None, "failed")
        try:
            s = _tunnel(self.upstream, host, port, self.connect_timeout, url,
                        self.connect_timeout)
        except UrlRefusedError as e:
            self._refuse(url, e.reason or "refused by the upstream proxy", host, port)
            return None, "refused"
        except OSError:
            return None, "failed"
        if not self._track(s):
            s.close()
            return None, "failed"
        return s, ""

    def _read_head(self, client: socket.socket) -> tuple[bytes, bytes] | None:
        buf = b""
        while b"\r\n\r\n" not in buf:
            if len(buf) > 65536:
                return None
            chunk = client.recv(65536)
            if not chunk:
                return None
            buf += chunk
        head, rest = buf.split(b"\r\n\r\n", 1)
        return head, rest

    def _serve(self, client: socket.socket) -> None:
        upstream = None
        deadline = time.monotonic() + self.total_timeout
        try:
            if not self._track(client):
                return
            client.settimeout(self.idle_timeout)
            got = self._read_head(client)
            if got is None:
                return
            head, rest = got
            lines = head.decode("latin-1").split("\r\n")
            parts = lines[0].split(" ")
            if len(parts) != 3:
                client.sendall(_BAD_REQUEST)
                return
            method, target, version = parts
            if not self._client_authorised(lines[1:]):
                client.sendall(b"HTTP/1.1 407 Proxy Authentication Required\r\n"
                               b"Proxy-Authenticate: Basic realm=\"arcus\"\r\n"
                               b"Content-Length: 0\r\nConnection: close\r\n\r\n")
                return
            if method.upper() == "CONNECT":
                parsed = _parse_connect_target(target)
                if parsed is None:
                    client.sendall(_BAD_REQUEST)
                    return
                host, port = parsed
                scheme = "http" if port == 80 else "https"
                url = f"{scheme}://{_host_for_url(host)}:{port}/"
                addrs = self._resolve_checked(scheme, host, port, url)
                if not addrs:
                    client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n"
                                   b"Connection: close\r\n\r\n")
                    return
                upstream, why = self._open(addrs, host, port, url)
                if upstream is None:
                    client.sendall((b"HTTP/1.1 403 Forbidden" if why == "refused"
                                    else b"HTTP/1.1 502 Bad Gateway")
                                   + b"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                    return
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                if rest:
                    upstream.sendall(rest)
                upstream.settimeout(self.idle_timeout)
                self._pipe(client, upstream, deadline)  # one target per tunnel
            else:
                parsed = _parse_http_target(target)
                if parsed is None:  # only well-formed absolute http:// URLs are proxied
                    client.sendall(_BAD_REQUEST)
                    return
                sp, host, port = parsed
                addrs = self._resolve_checked("http", host, port, target)
                if not addrs:
                    return  # close without a response: the request FAILS (no page)
                upstream, _why = self._open(addrs, host, port, target)
                if upstream is None:
                    return
                headers = lines[1:]
                length = _request_body_length(headers)
                if length is None:
                    return  # chunked / malformed / conflicting framing: refuse
                path = sp.path or "/"
                if sp.query:
                    path += "?" + sp.query
                out = [f"{method} {path} {version}"]
                out += [h for h in headers if h.split(":", 1)[0].strip().lower() not in _HOP_HEADERS]
                out.append("Connection: close")
                first = rest[:length]  # bytes after the body (a pipelined request) are dropped
                upstream.sendall(("\r\n".join(out) + "\r\n\r\n").encode("latin-1") + first)
                left = length - len(first)
                while left > 0:  # stream the rest as it arrives — never buffered whole
                    if time.monotonic() > deadline:
                        return
                    chunk = client.recv(min(65536, left))
                    if not chunk:
                        return
                    upstream.sendall(chunk)
                    left -= len(chunk)
                upstream.settimeout(self.idle_timeout)
                self._relay_response(upstream, client, deadline)
        except (OSError, ValueError):
            pass  # fail closed: the connection just ends
        finally:
            if upstream is not None:
                self._untrack(upstream)
            self._untrack(client)
            with self._mu:
                self._active -= 1

    def _relay_response(self, upstream: socket.socket, client: socket.socket,
                        deadline: float) -> None:
        """Upstream -> client only, with the response head forced to
        ``Connection: close``. The client is never read again."""
        buf = b""
        while b"\r\n\r\n" not in buf:
            if len(buf) > 65536 or time.monotonic() > deadline:
                return
            chunk = upstream.recv(65536)
            if not chunk:
                return
            buf += chunk
        head, body = buf.split(b"\r\n\r\n", 1)
        hl = head.decode("latin-1").split("\r\n")
        hl = [hl[0]] + [h for h in hl[1:]
                        if h.split(":", 1)[0].strip().lower() not in ("connection", "keep-alive")]
        hl.append("Connection: close")
        client.sendall(("\r\n".join(hl) + "\r\n\r\n").encode("latin-1") + body)
        while time.monotonic() < deadline:
            chunk = upstream.recv(65536)
            if not chunk:
                return
            client.sendall(chunk)

    def _pipe(self, a: socket.socket, b: socket.socket, deadline: float) -> None:
        sel = selectors.DefaultSelector()
        try:
            sel.register(a, selectors.EVENT_READ, b)
            sel.register(b, selectors.EVENT_READ, a)
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    return  # total deadline
                events = sel.select(min(self.idle_timeout, left))
                if not events:
                    return  # idle (or deadline)
                for key, _ in events:
                    data = key.fileobj.recv(65536)
                    if not data:
                        return
                    key.data.sendall(data)
        finally:
            sel.close()


# ── headless browser (Playwright) ───────────────────────────────────────────

# Chromium flags for a guarded browser. The proxy settings make EVERY
# connection (HTTP, HTTPS, WebSocket, redirect hops, preconnects, reports)
# go through the guard proxy; `<-loopback>` stops Chromium's built-in
# "never proxy localhost" bypass, the commonest refused target.
GUARDED_CHROMIUM_ARGS = (
    "--proxy-bypass-list=<-loopback>",
    "--disable-quic",
    "--dns-prefetch-disable",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--disable-features=WebRtcHideLocalIpsWithMdns,DnsOverHttps",
)

_NO_WEBRTC_JS = """(() => {
  for (const k of ['RTCPeerConnection', 'webkitRTCPeerConnection', 'mozRTCPeerConnection',
                   'RTCDataChannel', 'RTCIceCandidate', 'RTCSessionDescription',
                   'RTCRtpSender', 'RTCRtpReceiver', 'RTCRtpTransceiver', 'RTCIceTransport',
                   'RTCDtlsTransport', 'RTCSctpTransport', 'RTCCertificate']) {
    try { Object.defineProperty(window, k, {value: undefined, writable: false, configurable: false}); }
    catch (e) { try { delete window[k]; } catch (e2) {} }
  }
})();"""


def guarded_launch_kwargs(proxy: GuardProxy) -> dict[str, Any]:
    """``BrowserType.launch`` kwargs that force all traffic through ``proxy``.

    The browser process also gets an environment without proxy variables, so
    nothing in the environment can add a bypass or a different proxy.
    """
    server: dict[str, str] = {"server": proxy.server}
    if proxy.credentials is not None:
        server["username"], server["password"] = proxy.credentials
    return {"proxy": server, "args": list(GUARDED_CHROMIUM_ARGS),
            "env": clean_proxy_env()}


class GuardState:
    """Per-fetch record of what the guard refused (browser / yt-dlp)."""

    def __init__(self, proxy: GuardProxy | None = None) -> None:
        self.refused_navigation: str | None = None
        self.refused_subrequests: list[str] = []
        self.proxy = proxy
        # The page being extracted. Only ITS main-frame navigations are fatal;
        # a refused popup or iframe is blocked like any subresource.
        self.page: Any = None

    def raise_if_refused(self, url: str = "") -> None:
        if self.refused_navigation is not None:
            raise UrlRefusedError(self.refused_navigation, "page navigation refused")
        if self.proxy is not None and self.proxy.failed:
            raise UrlRefusedError(url, "guard proxy stopped during the fetch")


def install_browser_guard(context: Any, guard: Any = _UNSET,
                          proxy: GuardProxy | None = None) -> GuardState:
    """Check every request of a Playwright BrowserContext against the guard.

    No-op (returns an empty GuardState, installs nothing) when no guard is in
    effect, so unguarded behaviour is untouched.

    This is the full-URL layer: each request is checked before it is sent
    (``route``), WebSockets likewise, WebRTC is removed from every frame, and
    a failed main-frame navigation to a host the ``proxy`` refused is marked
    fatal. Redirect hops never reach ``route`` (Chromium follows them inside
    the network stack) — the guard proxy is what checks those, so a guarded
    browser must always be launched with :func:`guarded_launch_kwargs`.
    """
    g = get_url_guard() if guard is _UNSET else guard
    state = GuardState(proxy)
    if g is None:
        return state
    if not hasattr(context, "route_web_socket"):
        raise RuntimeError(
            "URL guard needs Playwright >= 1.48 (BrowserContext.route_web_socket)")

    def _is_main(request: Any) -> bool:
        try:
            frame = request.frame
            return (request.is_navigation_request() and frame.parent_frame is None
                    and (state.page is None or frame.page == state.page))
        except Exception:  # service-worker / detached-frame requests
            return False

    def _record(request: Any, url: str) -> None:
        if _is_main(request):
            if state.refused_navigation is None:
                state.refused_navigation = url
        else:
            state.refused_subrequests.append(url)

    def _handle(route: Any) -> None:
        request = route.request
        url = request.url
        if url.startswith(("data:", "blob:", "about:")):
            route.continue_()
            return
        if is_refused(url, g):
            _record(request, url)
            route.abort("blockedbyclient")
            return
        route.continue_()

    def _handle_ws(ws: Any) -> None:
        if is_refused(ws.url, g):
            # Never connect: an un-connected routed WebSocket sends nothing to
            # the server. (Calling ws.close() here deadlocks the sync API.)
            state.refused_subrequests.append(ws.url)
            return
        ws.connect_to_server()

    def _on_failed(request: Any) -> None:
        if proxy is None or not _is_main(request):
            return
        sp = urlsplit(request.url)
        port = sp.port or (443 if sp.scheme in ("https", "wss") else 80)
        if ((sp.hostname or "").lower(), port) in proxy.refused_hostports:
            if state.refused_navigation is None:
                state.refused_navigation = request.url

    context.add_init_script(_NO_WEBRTC_JS)
    context.route("**/*", _handle)
    context.route_web_socket("**/*", _handle_ws)
    context.on("requestfailed", _on_failed)
    return state


# ── yt-dlp ──────────────────────────────────────────────────────────────────

def guarded_ytdlp_opts(opts: dict[str, Any], proxy: GuardProxy) -> dict[str, Any]:
    """yt-dlp options for a guarded run: every request through ``proxy``,
    native downloaders only (ffmpeg / aria2c may not honour the proxy), and no
    post-processors (which may spawn ffmpeg)."""
    out = dict(opts)
    out["proxy"] = proxy.url
    out["external_downloader"] = {"default": "native"}
    out["hls_prefer_native"] = True
    out["postprocessors"] = []
    out["concurrent_fragment_downloads"] = 1  # no worker threads (they'd lose the guard context)
    return out


def _drop_curl_handlers(ydl: Any) -> None:
    """libcurl (yt-dlp's curl_cffi handler) reads proxy variables from the C
    environment itself, outside any Python hook — so a guarded instance
    never keeps it. Fails closed if the handler set can't be inspected."""
    director = getattr(ydl, "_request_director", None)
    handlers = getattr(director, "handlers", None)
    if not isinstance(handlers, dict):
        import importlib.util
        try:
            from yt_dlp import YoutubeDL
        except ImportError:  # pragma: no cover
            return
        if isinstance(ydl, YoutubeDL) and importlib.util.find_spec("curl_cffi") is not None:
            raise RuntimeError("URL guard: cannot remove yt-dlp's curl_cffi handler")
        return
    for key in [k for k in handlers if "curl" in k.lower()]:
        with contextlib.suppress(Exception):
            handlers.pop(key).close()


def guard_ytdlp(ydl: Any, guard: Any = _UNSET, proxy: GuardProxy | None = None) -> GuardState:
    """Check every request URL a YoutubeDL instance makes (full-URL layer).

    Redirect hops are followed inside yt-dlp's request handlers; they are
    checked by the guard proxy the instance is configured with
    (:func:`guarded_ytdlp_opts`) before they are requested.

    yt-dlp wraps exceptions raised inside extraction in its own error types,
    so refusals are recorded on the returned GuardState; callers call
    ``raise_if_refused()`` after yt-dlp returns or raises.
    """
    g = get_url_guard() if guard is _UNSET else guard
    state = GuardState(proxy)
    if g is None:
        return state
    _drop_curl_handlers(ydl)
    orig = ydl.urlopen

    def _refuse(url: str) -> None:
        if state.refused_navigation is None:
            state.refused_navigation = url

    def _urlopen(req: Any, *args: Any, **kwargs: Any) -> Any:
        url = req if isinstance(req, str) else getattr(req, "url", None) or req.get_full_url()
        if is_refused(url, g):
            _refuse(url)
            check_url(url, g)  # raises
        resp = orig(req, *args, **kwargs)
        final = getattr(resp, "url", None)
        if final and is_refused(final, g):
            _refuse(final)
            resp.close()
            check_url(final, g)  # raises
        return resp

    ydl.urlopen = _urlopen
    return state


def ytdlp_refusal(state: GuardState, proxy: GuardProxy | None, url: str) -> None:
    """After a guarded yt-dlp call: any proxy refusal or proxy failure is fatal
    (every yt-dlp request is essential to the extraction)."""
    state.raise_if_refused(url)
    if proxy is not None and proxy.refused:
        bad, why = proxy.refused[0]
        raise UrlRefusedError(bad, why)

