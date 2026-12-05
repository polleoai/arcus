"""Caller-set fetch policy: how arcus presents itself when it fetches.

arcus decides nothing here on its own. By default every path keeps its
historical behaviour. A caller that must identify itself honestly (a crawler
or collector) sets a policy, and arcus applies it to every request it makes,
with or without a URL guard:

- ``robots``: honour robots.txt (RFC 9309) before every request, and
  ``min_interval``: space requests to one host at least that many seconds
  apart (or the site's Crawl-delay, if longer). Both are enforced in
  :mod:`arcus.provider_runtime.fetch_rules`; the rate limit and the robots
  cache live in ``state_dir``, so they hold across processes.
- ``text_only``: no browser, no page JavaScript, no yt-dlp and no file
  downloads; a web page is read from its static HTML (see
  :class:`~arcus.provider_runtime.fetch_rules.TextOnlyRefusal`).
- ``allow_browser``: with an upstream proxy (gate mode) and ``robots`` both on,
  the browser and yt-dlp are refused, because they follow redirects
  themselves and robots.txt can only catch a disallowed redirect after the
  request. ``allow_browser=True`` accepts that; ``text_only=True`` avoids it.
- ``user_agent``: the exact User-Agent of every request. That covers urllib
  fetches, HEAD probes and downloads with their redirect hops (replacing any
  agent a call site sets), the headless browser (the header and
  ``navigator.userAgent``, for the page and every sub-resource), and yt-dlp.
  :func:`honest_user_agent` builds ``arcus/<version> (+<contact url>)``.

Scoping is the same as the URL guard's: ``set_fetch_policy()`` sets the
process default; ``using_fetch_policy()`` overrides it for the current thread
or async task (a ContextVar). New threads do not inherit a scope.
"""

from __future__ import annotations

import contextlib
import contextvars
import os
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from .version import __version__

__all__ = [
    "FetchPolicy",
    "get_fetch_policy",
    "honest_user_agent",
    "set_fetch_policy",
    "using_fetch_policy",
]

DEFAULT_CONTACT = "https://github.com/polleoai/arcus"


@dataclass(frozen=True)
class FetchPolicy:
    user_agent: str | None = None
    robots: bool = False
    min_interval: float = 0.0
    state_dir: str | None = None
    text_only: bool = False
    allow_browser: bool = False

    @property
    def rules_active(self) -> bool:
        """Whether robots.txt or the rate limit apply to each request."""
        return self.robots or self.min_interval > 0


def _check_user_agent(ua: str | None) -> str | None:
    if ua is None:
        return None
    if not isinstance(ua, str) or not ua.strip():
        raise ValueError("user_agent must be a non-empty string")
    if not all(c.isascii() and c.isprintable() for c in ua) or "\t" in ua:
        raise ValueError("user_agent must be printable ASCII (no control characters)")
    return ua


def _make(user_agent: str | None = None, robots: bool = False, min_interval: float = 0.0,
          state_dir: Any = None, text_only: bool = False,
          allow_browser: bool = False) -> FetchPolicy:
    try:
        interval = float(min_interval)
    except (TypeError, ValueError):
        raise ValueError("min_interval must be a number of seconds") from None
    if not interval >= 0 or interval == float("inf"):
        raise ValueError("min_interval must be zero or a positive number of seconds")
    if interval > 0 and state_dir is None:
        raise ValueError("min_interval needs a state_dir: the per-host state must "
                         "outlive one process to space requests across processes")
    return FetchPolicy(user_agent=_check_user_agent(user_agent), robots=bool(robots),
                       min_interval=interval,
                       state_dir=None if state_dir is None else os.fspath(state_dir),
                       text_only=bool(text_only), allow_browser=bool(allow_browser))


_lock = threading.Lock()
_default = FetchPolicy()
_scoped: contextvars.ContextVar[FetchPolicy | None] = contextvars.ContextVar(
    "arcus_fetch_policy", default=None)


def set_fetch_policy(*, user_agent: str | None = None, robots: bool = False,
                     min_interval: float = 0.0, state_dir: Any = None,
                     text_only: bool = False, allow_browser: bool = False) -> None:
    """Set the process-wide default policy. No arguments restores the default."""
    global _default
    policy = _make(user_agent, robots, min_interval, state_dir, text_only, allow_browser)
    with _lock:
        _default = policy


@contextlib.contextmanager
def using_fetch_policy(*, user_agent: str | None = None, robots: bool = False,
                       min_interval: float = 0.0, state_dir: Any = None,
                       text_only: bool = False,
                       allow_browser: bool = False) -> Iterator[FetchPolicy]:
    """Scope a policy to a ``with`` block in the current thread / async task.
    It replaces the process default for that block (it doesn't merge with it)."""
    token = _scoped.set(_make(user_agent, robots, min_interval, state_dir, text_only,
                              allow_browser))
    try:
        yield _scoped.get()
    finally:
        _scoped.reset(token)


def get_fetch_policy() -> FetchPolicy:
    """The policy in effect for the current thread / task (scope, else default)."""
    scoped = _scoped.get()
    return _default if scoped is None else scoped


def current_user_agent() -> str | None:
    """The caller's User-Agent, or None to keep each path's own."""
    return get_fetch_policy().user_agent


def honest_user_agent(contact: str = DEFAULT_CONTACT) -> str:
    """``arcus/<version> (+<contact>)``: names the software and where to learn more."""
    return _check_user_agent(f"arcus/{__version__} (+{contact})")
