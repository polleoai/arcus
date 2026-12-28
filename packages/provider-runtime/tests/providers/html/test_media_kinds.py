"""Media embeds beyond the first set of video sites are kept too.

Video iframes from Wistia, Dailymotion, Twitch and TikTok become their
canonical URL at their place in the body and in extractor_detail["videos"]
(kind "embed"), as YouTube/Vimeo/Loom do. Audio (an <audio> element, or
a Spotify / Apple Podcasts / SoundCloud player) becomes, at its place,

    [Audio: <title>](<url>)

and one entry in document order in extractor_detail["audio"]: {url, kind,
poster, title, caption}, kind from the file type or "embed"; the key is there
only when the page has audio. Unknown iframes and non-http(s) sources stay
out. Nothing is fetched. The plain-text fallback keeps them too.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from arcus.provider_runtime.provider_interface import ExtractionContext
from arcus.provider_runtime.providers.html import _athena_fetch_page as fp
from arcus.provider_runtime.providers.html.html import HtmlProvider

HTML2MD = Path(fp.__file__).with_name("html2md.mjs")
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="html2md needs node")
BASE = "https://ex.test/post"
KEYS = ("url", "kind", "poster", "title", "caption")


def _page(inner: str) -> str:
    return ("<html><body><article><h1>Title</h1><p>BEFORE paragraph.</p>"
            f"{inner}<p>AFTER paragraph.</p></article></body></html>")


def _convert(html: str) -> tuple[str, list[dict], list[dict]]:
    r = subprocess.run(["node", str(HTML2MD), "--base-url", BASE, "--videos"],
                       input=html, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    got = {}
    for name in ("ARCUS_VIDEOS", "ARCUS_AUDIO"):
        lines = [ln for ln in r.stderr.splitlines() if ln.startswith(name + " ")]
        assert len(lines) == 1, r.stderr
        got[name] = [{k: x[k] for k in KEYS} for x in json.loads(lines[0][len(name) + 1:])]
    return r.stdout, got["ARCUS_VIDEOS"], got["ARCUS_AUDIO"]


def _assert_between(md: str, line: str) -> None:
    assert md.count(line) == 1, md
    assert md.index("BEFORE paragraph.") < md.index(line) < md.index("AFTER paragraph."), md


# ── video iframes ───────────────────────────────────────────────────────────


@needs_node
@pytest.mark.parametrize("src,url,poster", [
    ("https://fast.wistia.net/embed/iframe/abc123xyz9?videoFoam=true",
     "https://fast.wistia.net/embed/iframe/abc123xyz9", None),
    ("https://fast.wistia.com/embed/medias/abc123xyz9", "https://fast.wistia.net/embed/iframe/abc123xyz9", None),
    ("https://www.dailymotion.com/embed/video/x8abc12?autoplay=1", "https://www.dailymotion.com/video/x8abc12",
     "https://www.dailymotion.com/thumbnail/video/x8abc12"),
    ("https://geo.dailymotion.com/player/xid0t.html?video=x8abc12", "https://www.dailymotion.com/video/x8abc12",
     "https://www.dailymotion.com/thumbnail/video/x8abc12"),
    ("https://player.twitch.tv/?video=v1234567890&parent=ex.test", "https://www.twitch.tv/videos/1234567890", None),
    ("https://player.twitch.tv/?channel=somechannel&parent=ex.test", "https://www.twitch.tv/somechannel", None),
    ("https://clips.twitch.tv/embed?clip=FunnyClipSlug-abc_12&parent=ex.test",
     "https://clips.twitch.tv/FunnyClipSlug-abc_12", None),
    ("https://www.tiktok.com/embed/v2/7212345678901234567?lang=en", "https://www.tiktok.com/embed/v2/7212345678901234567",
     None),
    ("https://www.tiktok.com/player/v1/7212345678901234567", "https://www.tiktok.com/embed/v2/7212345678901234567", None),
])
def test_more_video_iframes_become_their_canonical_url(src, url, poster):
    md, v, a = _convert(_page(f'<iframe src="{src}" title="Clip" allowfullscreen></iframe>'))
    assert v == [{"url": url, "kind": "embed", "poster": poster, "title": "Clip", "caption": ""}]
    assert a == []
    _assert_between(md, f"[Video: Clip]({url})")


# ── audio ───────────────────────────────────────────────────────────────────


@needs_node
def test_audio_src_is_an_audio_line_and_entry():
    md, v, a = _convert(_page('<audio controls src="/media/ep1.mp3" title="Episode 1"></audio>'))
    assert v == []
    assert a == [{"url": "https://ex.test/media/ep1.mp3", "kind": "mp3", "poster": None,
                  "title": "Episode 1", "caption": ""}]
    _assert_between(md, "[Audio: Episode 1](https://ex.test/media/ep1.mp3)")


@needs_node
def test_audio_with_sources_and_a_caption():
    md, v, a = _convert(_page('<figure><audio controls><source src="https://cdn.ex.test/talk" type="audio/ogg">'
                              '<source src="https://cdn.ex.test/talk.mp3" type="audio/mpeg"></audio>'
                              "<figcaption>The talk, in full.</figcaption></figure>"))
    assert a == [{"url": "https://cdn.ex.test/talk", "kind": "ogg", "poster": None, "title": "",
                  "caption": "The talk, in full."}]
    _assert_between(md, "[Audio](https://cdn.ex.test/talk)")
    assert "\n\n*The talk, in full.*\n" in md and md.count("The talk, in full.") == 1, md


@needs_node
@pytest.mark.parametrize("src,kind", [
    ("https://cdn.ex.test/a.m4a", "m4a"), ("https://cdn.ex.test/a.wav", "wav"),
    ("https://cdn.ex.test/a.flac", "flac"), ("https://cdn.ex.test/a.opus", "opus"),
    ("https://cdn.ex.test/stream", "audio"),
])
def test_audio_kind_from_the_extension(src, kind):
    _md, _v, a = _convert(_page(f'<audio src="{src}"></audio>'))
    assert [x["kind"] for x in a] == [kind]


@needs_node
@pytest.mark.parametrize("src,url", [
    ("https://open.spotify.com/embed/episode/4rOoJ6Egrf8K2IrywzwOMk?utm_source=generator",
     "https://open.spotify.com/episode/4rOoJ6Egrf8K2IrywzwOMk"),
    ("https://open.spotify.com/embed/show/5CfCWKI5pZ28U0uOzXkDHe", "https://open.spotify.com/show/5CfCWKI5pZ28U0uOzXkDHe"),
    ("https://open.spotify.com/embed-podcast/episode/4rOoJ6Egrf8K2IrywzwOMk",
     "https://open.spotify.com/episode/4rOoJ6Egrf8K2IrywzwOMk"),
    ("https://embed.podcasts.apple.com/us/podcast/the-show/id1234567890?i=1000123456789&theme=auto",
     "https://podcasts.apple.com/us/podcast/the-show/id1234567890?i=1000123456789"),
    ("https://w.soundcloud.com/player/?url=https%3A//soundcloud.com/artist-name/track-name&color=%23ff5500",
     "https://soundcloud.com/artist-name/track-name"),
    # An API track URL is no page to open: the player itself, reduced to that track.
    ("https://w.soundcloud.com/player/?url=https%3A%2F%2Fapi.soundcloud.com%2Ftracks%2F123456789&auto_play=false",
     "https://w.soundcloud.com/player/?url=https%3A%2F%2Fapi.soundcloud.com%2Ftracks%2F123456789"),
    ("https://open.spotify.com/embed?uri=spotify:episode:4rOoJ6Egrf8K2IrywzwOMk",
     "https://open.spotify.com/episode/4rOoJ6Egrf8K2IrywzwOMk"),
    ("https://embed.podcasts.apple.com/US/podcast/the-show/id1234567890",
     "https://podcasts.apple.com/us/podcast/the-show/id1234567890"),
    ("https://embed.podcasts.apple.com/us/podcast/%2F%2Fevil.test/id1234567890",
     "https://podcasts.apple.com/us/podcast/id1234567890"),
])
def test_podcast_and_music_players_are_audio(src, url):
    md, v, a = _convert(_page(f'<iframe src="{src}" title="Listen"></iframe>'))
    assert v == []
    assert a == [{"url": url, "kind": "embed", "poster": None, "title": "Listen", "caption": ""}]
    _assert_between(md, f"[Audio: Listen]({url})")


@needs_node
def test_videos_and_audio_keep_their_order_and_lists():
    md, v, a = _convert(_page('<audio src="https://ex.test/1.mp3" title="One"></audio><p>MIDDLE paragraph.</p>'
                              '<iframe src="https://www.dailymotion.com/embed/video/x8abc12" title="Two"></iframe>'))
    assert [x["url"] for x in a] == ["https://ex.test/1.mp3"]
    assert [x["url"] for x in v] == ["https://www.dailymotion.com/video/x8abc12"]
    assert md.index("[Audio: One]") < md.index("MIDDLE paragraph.") < md.index("[Video: Two]")


# ── guards ──────────────────────────────────────────────────────────────────


@needs_node
def test_unknown_players_and_unsafe_sources_stay_out():
    md, v, a = _convert(_page(
        '<iframe src="https://evil.test/embed/video/x8abc12" title="Fake"></iframe>'
        '<iframe src="https://open.spotify.com.evil.test/embed/track/4rOoJ6Egrf8K2IrywzwOMk"></iframe>'
        '<iframe src="https://w.soundcloud.com/player/?url=https%3A//evil.test/x"></iframe>'
        '<iframe src="https://w.soundcloud.com/player/?url=javascript%3Aalert(1)"></iframe>'
        '<audio src="javascript:alert(1)"></audio><audio><source src="data:audio/mp3;base64,AAAA"></audio>'))
    assert v == [] and a == []
    assert "Audio" not in md and "Video" not in md and "evil.test" not in md and "javascript" not in md, md


@needs_node
def test_audio_title_is_page_text():
    md, _v, a = _convert(_page('<audio src="https://ex.test/x.mp3" title="[a](https://evil.test) [[N]]"></audio>'))
    assert a[0]["title"] == "[a](https://evil.test) [[N]]"
    assert "[Audio: \\[a\\](https://evil.test) \\[\\[N\\]\\]](https://ex.test/x.mp3)" in md, md


@needs_node
def test_page_without_audio_reports_an_empty_list_and_is_unchanged():
    html = _page("<p>Plain middle.</p>")
    plain = subprocess.run(["node", str(HTML2MD), "--base-url", BASE], input=html,
                           capture_output=True, text=True, timeout=30).stdout
    md, v, a = _convert(html)
    assert v == [] and a == [] and md == plain


# ── the provider: extractor_detail ──────────────────────────────────────────


def _extract(tmp_path, page):
    p = HtmlProvider()
    with patch("arcus.provider_runtime.providers.html._athena_fetch_page.fetch_page", return_value=page):
        return p.extract(p.matches("https://ex.test/a"), ExtractionContext(out_dir=tmp_path, work_dir=tmp_path))


def test_provider_reports_audio_only_when_there_is_some(tmp_path):
    entry = {"url": "https://ex.test/1.mp3", "kind": "mp3", "poster": None, "title": "One", "caption": ""}
    page = fp.PageText("# T\n\nBody.\n\n[Audio: One](https://ex.test/1.mp3)", [],
                       [dict(entry, md="[Audio: One](https://ex.test/1.mp3)", after="Body.")])
    r = _extract(tmp_path, page)
    assert r.extractor_detail == {"extractor": "fetch_page", "audio": [entry]}
    r = _extract(tmp_path, fp.PageText("# T\n\nBody text that is long enough.", []))
    assert r.extractor_detail == {"extractor": "fetch_page"}


def test_rendered_path_keeps_the_audio_in_the_body(monkeypatch):
    entry = {"url": "https://ex.test/1.mp3", "kind": "mp3", "poster": None, "title": "One", "caption": "",
             "md": "[Audio: One](https://ex.test/1.mp3)", "after": "x"}
    body = "# T\n\n" + "Long body text. " * 30 + "\n\n[Audio: One](https://ex.test/1.mp3)"
    monkeypatch.setattr(fp, "_html2md", lambda html, base: (body, [], [entry]))

    class Page:
        url = "https://ex.test/a"

        def evaluate(self, *_a, **_k):
            return "<html></html>"

        def __getattr__(self, _name):   # goto, waits: nothing to do
            return lambda *_a, **_k: None

    got = fp._render_via_html2md(Page(), "https://ex.test/a")
    assert got is not None and "[Audio: One](https://ex.test/1.mp3)" in got
    assert got.audio == [entry] and got.videos == []


# ── the plain-text fallback, on a real DOM ──────────────────────────────────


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


@needs_chromium
def test_fallback_keeps_audio_and_new_video_kinds():
    from playwright.sync_api import sync_playwright

    html = ("<html><body><article><h1>Heading</h1>" + FILLER
            + '<p>Before the audio.</p><audio controls src="https://ex.test/ep.mp3" title="Episode"></audio>'
            + "<p>Before the clip.</p>"
            + '<iframe srcdoc="x" data-src="https://www.dailymotion.com/embed/video/x8abc12" title="Clip"></iframe>'
            + FILLER + "</article></body></html>")
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        try:
            pg = b.new_page()
            pg.set_content(html)
            md = fp._fallback_markdown(pg, BASE)
        finally:
            b.close()
    assert "Before the audio.\n\n[Audio: Episode](https://ex.test/ep.mp3)" in md, md
    assert "Before the clip.\n\n[Video: Clip](https://www.dailymotion.com/video/x8abc12)" in md, md
    assert md.audio and md.audio[0]["url"] == "https://ex.test/ep.mp3", md.audio
