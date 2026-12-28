"""robots.txt and the per-host rate limit, applied before every request.

Only active when the caller's fetch policy asks for it
(``set_fetch_policy(robots=True, min_interval=..., state_dir=...)``); otherwise
every function here is a no-op. arcus calls :func:`before_request` before each
request it makes: urllib fetches, HEAD probes and downloads (and each redirect
hop), the browser's page, and every yt-dlp request.

robots.txt (RFC 9309):
- fetched once per origin through arcus's own guarded path (so a URL guard, an
  upstream proxy and the policy's User-Agent all apply), at most 500 KiB;
- cached in memory for the process and, with a ``state_dir``, on disk for a
  day, so a new process doesn't fetch it again;
- 2xx: parsed; 4xx: everything allowed; 5xx, a network failure or a timeout:
  nothing on that origin is fetched (cached in memory only);
- the group for the policy agent's product token (the User-Agent up to its
  first ``/``, else ``arcus``) applies, else the ``*`` group; the longest
  matching rule wins, and Allow wins a tie; ``*`` and ``$`` are supported.

A disallowed URL raises :class:`RobotsDisallowedError`, a
:class:`~arcus.provider_runtime.url_guard.UrlRefusedError`, so no soft-fail
handler swallows it and the CLI reports it as ``URL_REFUSED``.

Rate limit: requests to one host (any scheme or port) are at least ``max(min_interval,
Crawl-delay)`` seconds apart (Crawl-delay capped at 60 s). With a
``state_dir`` the last request time is a file per origin under an exclusive
lock, so separate processes take turns; without one (robots only) it is per
process.
"""

from __future__ import annotations

import contextvars
import hashlib
import http.client
import json
import os
import re
import tempfile
import threading
import urllib.request
import time
import urllib.error
import contextlib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from . import fetch_policy, url_guard
from .url_guard import UrlRefusedError

__all__ = ["NeedsJavaScriptError", "NotTextError", "RobotsDisallowedError", "RobotsRules",
           "TextOnlyRefusal", "before_request", "check_robots", "parse_robots",
           "refuse_in_text_only"]

ROBOTS_MAX_BYTES = 500 * 1024
ROBOTS_TTL = 24 * 3600.0
UNREACHABLE_TTL = 300.0  # a 5xx / network failure is retried after this
MAX_CRAWL_DELAY = 60.0
_ROBOTS_TIMEOUT = 10.0


class RobotsDisallowedError(UrlRefusedError):
    """The site's robots.txt disallows this URL for the policy's agent."""

    def __init__(self, url: str, reason: str = "disallowed by robots.txt") -> None:
        super().__init__(url, reason)


class TextOnlyRefusal(UrlRefusedError):
    """Text-only mode (``set_fetch_policy(text_only=True)``) can't fetch this:
    it would need the browser, yt-dlp or a file download."""


class NeedsJavaScriptError(TextOnlyRefusal):
    """Text-only mode: the page's static HTML has (almost) no text; it needs
    JavaScript, so it is skipped rather than rendered."""

    def __init__(self, url: str, reason: str = "the page needs JavaScript; skipped in text-only mode") -> None:
        super().__init__(url, reason)


class NotTextError(TextOnlyRefusal):
    """Text-only mode: the response is not a text page (or is too large)."""


def text_only() -> bool:
    return fetch_policy.get_fetch_policy().text_only


def refuse_browser_in_gate_mode(url: str, what: str) -> None:
    """With an upstream proxy and robots.txt both on, refuse a fetcher that
    follows redirects itself (the browser, yt-dlp): robots.txt could only
    catch a redirect to a disallowed URL after it was requested. The caller
    can accept that with ``allow_browser=True``."""
    policy = fetch_policy.get_fetch_policy()
    if policy.robots and not policy.allow_browser and url_guard._current_upstream() is not None:
        raise TextOnlyRefusal(
            url, f"{what} is refused with an upstream proxy and robots.txt on (it checks "
                 "redirects only after the request): use text_only=True, or "
                 "allow_browser=True to accept that")


def refuse_in_text_only(url: str, what: str) -> None:
    """Raise TextOnlyRefusal when text-only mode is on: ``what`` can't run."""
    if text_only():
        raise TextOnlyRefusal(url, f"{what} is not used in text-only mode")


# ── parsing ─────────────────────────────────────────────────────────────────

_UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
_PCT = re.compile(r"%[0-9A-Fa-f]{2}")


def _norm(s: str) -> str:
    """RFC 9309 2.2.2 comparison form, for rules and paths alike: non-ASCII
    (as UTF-8) and controls percent-encoded, escapes upper-cased, and an
    escaped unreserved character decoded (``%7E`` and ``~`` match)."""
    out: list[str] = []
    i = 0
    while i < len(s):
        c = s[i]
        if c == "%" and _PCT.match(s, i):
            ch = chr(int(s[i + 1:i + 3], 16))
            out.append(ch if ch in _UNRESERVED else "%" + s[i + 1:i + 3].upper())
            i += 3
            continue
        if ord(c) > 126 or ord(c) < 33:
            out.append("".join(f"%{b:02X}" for b in c.encode("utf-8")))
        else:
            out.append(c)
        i += 1
    return "".join(out)


def _wildcard_match(pattern: str, path: str) -> bool:
    """RFC 9309 prefix match with ``*`` (any run) and a trailing ``$`` (end).
    Iterative, without backtracking blow-up (no regex)."""
    anchored = pattern.endswith("$")
    if anchored:
        pattern = pattern[:-1]
    if "*" not in pattern:
        return path == pattern if anchored else path.startswith(pattern)
    parts = pattern.split("*")
    if not path.startswith(parts[0]):
        return False
    pos = len(parts[0])
    middle, last = parts[1:-1], parts[-1]
    for part in middle:
        if not part:
            continue
        i = path.find(part, pos)
        if i < 0:
            return False
        pos = i + len(part)
    if not anchored:
        return last == "" or path.find(last, pos) >= 0
    return len(path) - pos >= len(last) and path.endswith(last)


@dataclass
class RobotsRules:
    rules: list[tuple[bool, str]] = field(default_factory=list)  # (allow, pattern)
    crawl_delay: float | None = None
    allow_all: bool = False
    deny_all: bool = False

    def allowed(self, target: str) -> bool:
        """``target`` is the URL's path (with its query), starting with ``/``."""
        if target == "/robots.txt":
            return True
        if self.deny_all:
            return False
        if self.allow_all:
            return True
        target = _norm(target)
        best_len, best_allow = -1, True
        for allow, pattern in self.rules:
            if _wildcard_match(pattern, target):
                n = len(pattern)
                if n > best_len or (n == best_len and allow and not best_allow):
                    best_len, best_allow = n, allow
        return best_allow


def parse_robots(text: str, agent_token: str) -> RobotsRules:
    """The rules that apply to ``agent_token`` (case-insensitive)."""
    token = agent_token.lower()
    text = text.lstrip("\ufeff")  # a BOM would hide the first User-agent line
    groups: list[tuple[list[str], list[tuple[bool, str]], list[float]]] = []
    agents: list[str] = []
    rules: list[tuple[bool, str]] = []
    delays: list[float] = []
    in_rules = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key, value = key.strip().lower(), value.strip()
        if key == "user-agent":
            if in_rules:
                groups.append((agents, rules, delays))
                agents, rules, delays, in_rules = [], [], [], False
            agents.append(value.lower())
        elif key in ("allow", "disallow"):
            in_rules = True
            if value:  # an empty Disallow allows everything: no rule
                rules.append((key == "allow", _norm(value)))
        elif key == "crawl-delay":
            in_rules = True
            try:
                delays.append(float(value))
            except ValueError:
                pass
    if agents:
        groups.append((agents, rules, delays))
    mine = [g for g in groups if token in g[0]]
    chosen = mine or [g for g in groups if "*" in g[0]]
    out = RobotsRules()
    for _a, r, d in chosen:
        out.rules.extend(r)
        for x in d:
            if x >= 0:
                out.crawl_delay = max(out.crawl_delay or 0.0, x)
    return out


# ── robots cache and fetch ──────────────────────────────────────────────────

_fetching_robots: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "arcus_fetching_robots", default=False)
_mem: dict[tuple[str, str], tuple[RobotsRules, float]] = {}  # -> (rules, expires)
_mem_lock = threading.Lock()


def _agent_token(policy: fetch_policy.FetchPolicy) -> str:
    words = (policy.user_agent or "").split("/", 1)[0].split()
    return words[0] if words else "arcus"


def _origin(url: str) -> tuple[str, str, str] | None:
    try:
        sp = urlsplit(url)
        host, port = sp.hostname, sp.port
    except ValueError:
        return None
    scheme = sp.scheme.lower()
    if scheme not in ("http", "https") or not host:
        return None
    port = port or (443 if scheme == "https" else 80)
    target = (sp.path or "/") + (f"?{sp.query}" if sp.query else "")
    return f"{scheme}://{url_guard._host_for_url(host)}:{port}", target, host.lower()


def _key(origin: str) -> str:
    return hashlib.sha256(origin.encode("utf-8")).hexdigest()[:40]


def _disk_path(policy: fetch_policy.FetchPolicy, origin: str) -> Path | None:
    if policy.state_dir is None:
        return None
    return Path(policy.state_dir) / "robots" / f"{_key(origin)}.json"


def _from_disk(policy, origin, token) -> RobotsRules | None:
    path = _disk_path(policy, origin)
    if path is None:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("origin") != origin or time.time() - float(data["fetched"]) > ROBOTS_TTL:
            return None
        if data["status"] == "allow":
            return RobotsRules(allow_all=True)
        return parse_robots(data["body"], token)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None


def _to_disk(policy, origin, status: str, body: str) -> None:
    path = _disk_path(policy, origin)
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"origin": origin, "fetched": time.time(),
                           "status": status, "body": body}, f)
            os.replace(tmp, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
    except OSError:
        pass  # the cache is an optimisation; the rules were applied anyway


def _fetch_rules(origin: str, policy: fetch_policy.FetchPolicy, token: str) -> RobotsRules:
    url = f"{origin}/robots.txt"
    # Asked for under an honest agent even without one in the policy (the
    # policy's agent, when set, replaces it): a site that refuses Python's
    # default agent must not read as "4xx: everything allowed".
    req = urllib.request.Request(url, headers={
        "User-Agent": policy.user_agent or fetch_policy.honest_user_agent()})
    flag = _fetching_robots.set(True)
    try:
        with url_guard.urlopen(req, timeout=_ROBOTS_TIMEOUT) as resp:
            body = resp.read(ROBOTS_MAX_BYTES).decode("utf-8-sig", "replace")
    except urllib.error.HTTPError as e:
        e.close()
        if 400 <= e.code < 500:
            _to_disk(policy, origin, "allow", "")
            return RobotsRules(allow_all=True)
        return RobotsRules(deny_all=True)
    except UrlRefusedError:
        raise
    except (OSError, ValueError, http.client.HTTPException):
        return RobotsRules(deny_all=True)  # unreachable: assume complete disallow
    finally:
        _fetching_robots.reset(flag)
    _to_disk(policy, origin, "ok", body)
    return parse_robots(body, token)


def _rules(origin: str, policy: fetch_policy.FetchPolicy) -> RobotsRules:
    token = _agent_token(policy)
    key = (origin, token)
    now = time.time()
    with _mem_lock:
        cached = _mem.get(key)
    if cached is not None and cached[1] > now:
        return cached[0]
    rules = _from_disk(policy, origin, token) or _fetch_rules(origin, policy, token)
    ttl = UNREACHABLE_TTL if rules.deny_all else ROBOTS_TTL
    with _mem_lock:
        _mem[key] = (rules, time.time() + ttl)
    return rules


# ── rate limit ──────────────────────────────────────────────────────────────

_last: dict[str, float] = {}
_host_locks: dict[str, threading.Lock] = {}
_locks_lock = threading.Lock()


def _host_lock(key: str) -> threading.Lock:
    with _locks_lock:
        return _host_locks.setdefault(key, threading.Lock())


def _wait_turn(origin: str, delay: float, state_dir: str | None) -> None:
    """``origin`` here is the rate-limit key: the host name, whatever the
    scheme or port, so http and https share one turn."""
    if delay <= 0:
        return
    if state_dir is None:
        with _host_lock(origin):  # per host; held while waiting, so threads take turns
            wait = _last.get(origin, 0.0) + delay - time.time()
            if wait > 0:
                time.sleep(min(wait, delay))
            _last[origin] = time.time()
        return
    import fcntl

    d = Path(state_dir) / "hosts"
    d.mkdir(parents=True, exist_ok=True)
    fd = os.open(d / f"{_key(origin)}.last",
                 os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)  # other processes wait here for their turn
        try:
            last = float(os.pread(fd, 64, 0).decode("ascii") or 0)
        except ValueError:
            last = 0.0
        wait = last + delay - time.time()
        if wait > 0:
            time.sleep(min(wait, delay))  # min: a clock set back can't stall us
        stamp = repr(time.time()).encode("ascii")
        os.ftruncate(fd, 0)
        os.pwrite(fd, stamp, 0)
    finally:
        os.close(fd)  # releases the lock


# ── entry points ────────────────────────────────────────────────────────────

def before_request(url: str) -> None:
    """Apply robots.txt and the rate limit to a request arcus is about to
    send. No-op unless the fetch policy enables them."""
    policy = fetch_policy.get_fetch_policy()
    if not policy.rules_active:
        return
    parsed = _origin(url)
    if parsed is None:
        return
    origin, target, host = parsed
    delay = policy.min_interval
    if policy.robots and not _fetching_robots.get():
        rules = _rules(origin, policy)
        if not rules.allowed(target):
            raise RobotsDisallowedError(url)
        if rules.crawl_delay:
            delay = max(delay, min(rules.crawl_delay, MAX_CRAWL_DELAY))
    _wait_turn(host, delay, policy.state_dir)


def check_robots(url: str) -> None:
    """robots.txt only (no rate-limit turn): for a URL already fetched, e.g. a
    page the browser was redirected to. Raises RobotsDisallowedError."""
    policy = fetch_policy.get_fetch_policy()
    if not policy.robots:
        return
    parsed = _origin(url)
    if parsed is None:
        return
    origin, target, _host = parsed
    if not _rules(origin, policy).allowed(target):
        raise RobotsDisallowedError(url)


def robots_active() -> bool:
    return fetch_policy.get_fetch_policy().robots


def rules_active() -> bool:
    return fetch_policy.get_fetch_policy().rules_active
