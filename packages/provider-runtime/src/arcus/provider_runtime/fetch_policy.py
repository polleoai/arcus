"""Caller-set fetch policy: how arcus presents itself when it fetches.

arcus decides nothing here on its own. By default every path keeps its
historical behaviour. A caller that must identify itself honestly (a crawler
or collector) sets a policy, and arcus applies it to every request it makes,
with or without a URL guard:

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
import threading
from collections.abc import Iterator
from dataclasses import dataclass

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


def _check_user_agent(ua: str | None) -> str | None:
    if ua is None:
        return None
    if not isinstance(ua, str) or not ua.strip():
        raise ValueError("user_agent must be a non-empty string")
    if not all(c.isascii() and c.isprintable() for c in ua) or "\t" in ua:
        raise ValueError("user_agent must be printable ASCII (no control characters)")
    return ua


def _make(user_agent: str | None = None) -> FetchPolicy:
    return FetchPolicy(user_agent=_check_user_agent(user_agent))


_lock = threading.Lock()
_default = FetchPolicy()
_scoped: contextvars.ContextVar[FetchPolicy | None] = contextvars.ContextVar(
    "arcus_fetch_policy", default=None)


def set_fetch_policy(*, user_agent: str | None = None) -> None:
    """Set the process-wide default policy. No arguments restores the default."""
    global _default
    policy = _make(user_agent)
    with _lock:
        _default = policy


@contextlib.contextmanager
def using_fetch_policy(*, user_agent: str | None = None) -> Iterator[FetchPolicy]:
    """Scope a policy to a ``with`` block in the current thread / async task."""
    token = _scoped.set(_make(user_agent))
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
