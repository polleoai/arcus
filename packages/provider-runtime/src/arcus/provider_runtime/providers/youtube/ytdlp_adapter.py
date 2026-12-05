"""yt-dlp Python API wrapper for metadata + caption fetching."""

from __future__ import annotations

import contextlib

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

from arcus.provider_runtime import fetch_policy, fetch_rules, url_guard


@dataclass(frozen=True)
class SubtitleTrack:
    lang: str
    source: Literal["uploader", "auto-generated"]


@dataclass(frozen=True)
class YtDlpMetadata:
    title: str
    channel: str | None
    duration_ms: int
    posted: str | None
    language: str | None
    subtitle_tracks: list[SubtitleTrack]
    # The creator's own description (the "...more" block beneath the video
    # title). yt-dlp exposes this as `info['description']`. Optional because
    # rare videos have an empty description; consumers should treat absence
    # as "no description" rather than an error.
    description: str | None = None


class RestrictedVideoError(Exception):
    """Raised for private / age-locked / region-locked videos."""


class YtDlpExtractionError(Exception):
    """Raised when yt-dlp fails for non-restriction reasons."""


_RESTRICTED_HINTS = (
    "private",
    "age",
    "members-only",
    "sign in",
    "unavailable in your country",
)


@contextlib.contextmanager
def _guarded(url: str):
    """Snapshot the caller URL guard; when set, check `url` and run yt-dlp
    through a per-call guard proxy (fails closed if it can't start)."""
    fetch_rules.refuse_in_text_only(url, "yt-dlp")
    fetch_rules.refuse_browser_in_gate_mode(url, "yt-dlp")
    guard, _override, upstream = url_guard._snapshot()
    if guard is None:
        yield None, None
        return
    url_guard.check_url(url, guard)
    with url_guard.GuardProxy(guard, upstream=upstream) as proxy, \
            url_guard.proxy_settings_ignored():
        yield guard, proxy


def _opts(opts: dict[str, Any], proxy) -> dict[str, Any]:
    ua = fetch_policy.current_user_agent()
    if ua is not None:  # the caller's agent, on every yt-dlp request (#38)
        opts = {**opts, "http_headers": {**(opts.get("http_headers") or {}), "User-Agent": ua}}
    return url_guard.guarded_ytdlp_opts(opts, proxy) if proxy is not None else opts


def _apply_agent(ydl: Any) -> list:
    """With a fetch policy agent set, put it on every request the instance
    sends. yt-dlp's extractors set their own per-request User-Agent (the
    YouTube clients do), which beats the ``http_headers`` option, so the
    agent is set where requests are sent: ``ydl.urlopen``, which the
    extractors and the downloaders all use (#38). robots.txt and the rate
    limit (#37) are applied there too. yt-dlp wraps exceptions raised during
    extraction, so a robots refusal is also recorded in the returned list,
    for the caller to raise as itself (``_raise_recorded``)."""
    refused: list = []
    ua = fetch_policy.current_user_agent()
    if ua is None and not fetch_policy.get_fetch_policy().rules_active:
        return refused
    import urllib.request

    from yt_dlp.networking import Request

    orig = ydl.urlopen

    def _urlopen(req: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(req, str):
            req = Request(req)
        url = req.get_full_url() if isinstance(req, urllib.request.Request) else req.url
        try:
            fetch_rules.before_request(url)  # robots.txt and the rate limit (#37)
        except fetch_rules.RobotsDisallowedError as e:
            refused.append(e)
            raise
        if ua is not None:
            if isinstance(req, urllib.request.Request):
                req.add_header("User-Agent", ua)
            else:
                req.headers["User-Agent"] = ua
        return orig(req, *args, **kwargs)

    ydl.urlopen = _urlopen
    return refused


def _raise_recorded(refused: list) -> None:
    if refused:
        raise refused[0]


def fetch_metadata(url: str) -> YtDlpMetadata:
    """Fetch metadata via yt-dlp's Python API (no download)."""
    opts: dict[str, Any] = {
        "skip_download": True,
        "quiet": True,
        "no_warnings": True,
    }
    try:
        with _guarded(url) as (guard, proxy):
            with YoutubeDL(_opts(opts, proxy)) as ydl:
                state = url_guard.guard_ytdlp(ydl, guard, proxy)
                refused = _apply_agent(ydl)
                try:
                    info = ydl.extract_info(url, download=False)
                except Exception:
                    url_guard.ytdlp_refusal(state, proxy, url)  # yt-dlp wraps our refusal
                    _raise_recorded(refused)
                    raise
                url_guard.ytdlp_refusal(state, proxy, url)
    except DownloadError as e:
        msg = str(e).lower()
        if any(hint in msg for hint in _RESTRICTED_HINTS):
            raise RestrictedVideoError(str(e)) from e
        raise YtDlpExtractionError(str(e)) from e

    if not isinstance(info, dict):
        raise YtDlpExtractionError("yt-dlp returned non-dict info")

    upload_date = info.get("upload_date")
    posted: str | None = None
    if isinstance(upload_date, str) and len(upload_date) == 8:
        posted = f"{upload_date[:4]}-{upload_date[4:6]}-{upload_date[6:8]}"

    return YtDlpMetadata(
        title=info.get("title") or "",
        channel=info.get("channel") or info.get("uploader"),
        duration_ms=int(round((info.get("duration") or 0) * 1000)),
        posted=posted,
        language=info.get("language"),
        subtitle_tracks=parse_subtitles_from_info(info),
        description=info.get("description") or None,
    )


def parse_subtitles_from_info(info: dict[str, Any]) -> list[SubtitleTrack]:
    """Flatten yt-dlp's `subtitles` + `automatic_captions` into a track list.

    Uploader tracks win over auto-generated when the same lang exists in both.
    """
    uploader = list((info.get("subtitles") or {}).keys())
    auto = list((info.get("automatic_captions") or {}).keys())

    seen: set[str] = set()
    out: list[SubtitleTrack] = []
    for lang in uploader:
        if lang not in seen:
            out.append(SubtitleTrack(lang=lang, source="uploader"))
            seen.add(lang)
    for lang in auto:
        if lang not in seen:
            out.append(SubtitleTrack(lang=lang, source="auto-generated"))
            seen.add(lang)
    return out


def select_track(tracks: list[SubtitleTrack], preferred: str | None) -> SubtitleTrack:
    """Pick the best subtitle track: preferred lang > uploader+en > any uploader > en > first."""
    if not tracks:
        raise ValueError("No subtitle tracks to select from")
    if preferred:
        for t in tracks:
            if t.lang == preferred:
                return t
    for t in tracks:
        if t.lang == "en" and t.source == "uploader":
            return t
    for t in tracks:
        if t.source == "uploader":
            return t
    for t in tracks:
        if t.lang == "en":
            return t
    return tracks[0]


@dataclass(frozen=True)
class FetchCaptionsResult:
    vtt_content: str
    selected_track: SubtitleTrack


def fetch_captions(
    url: str,
    video_id: str,
    preferred_lang: str | None,
    available_tracks: list[SubtitleTrack],
    work_dir: Path,
) -> FetchCaptionsResult:
    """Download the selected caption track via yt-dlp's Python API."""
    selected = select_track(available_tracks, preferred_lang)

    opts: dict[str, Any] = {
        "skip_download": True,
        "writesubtitles": selected.source == "uploader",
        "writeautomaticsub": selected.source == "auto-generated",
        "subtitleslangs": [selected.lang],
        "subtitlesformat": "vtt",
        "outtmpl": str(work_dir / f"{video_id}.%(ext)s"),
        "quiet": True,
        "no_warnings": True,
    }
    with _guarded(url) as (guard, proxy):
        with YoutubeDL(_opts(opts, proxy)) as ydl:
            state = url_guard.guard_ytdlp(ydl, guard, proxy)
            refused = _apply_agent(ydl)
            try:
                ydl.download([url])
            except Exception:
                url_guard.ytdlp_refusal(state, proxy, url)
                _raise_recorded(refused)
                raise
            _raise_recorded(refused)
            url_guard.ytdlp_refusal(state, proxy, url)

    matches = list(work_dir.glob(f"{video_id}*.vtt"))
    if not matches:
        raise YtDlpExtractionError("yt-dlp did not produce a .vtt file")

    vtt_content = matches[0].read_text(encoding="utf-8")
    return FetchCaptionsResult(vtt_content=vtt_content, selected_track=selected)
