"""#29: embedded videos are kept in place, in the body and in a `videos` list.

A page that plays its videos with a JS player (Mux, Sanity "videoEmbed"
blocks), a <video> element or a third-party iframe used to lose them without
a trace. Each video now becomes, at its place in the body,

    [Video: <title>](<url>)

    *<caption>*

and one entry in document order in the extraction's `videos` list:
{url, kind: "hls"|"mp4"|"webm"|"embed", poster, title, caption}. Nothing is
fetched: the URLs come from the markup and the page's embedded data.

The Perplexity fixture copies the structure of the page in the issue (the
rendered DOM's lazy <mux-player> placeholders, the server HTML's empty video
boxes, the figure captions, and the page data script holding the three
videoEmbed blocks); its paragraphs are the ones before each video.
"""

from __future__ import annotations

import json
import re
import resource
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
BASE = "https://www.perplexity.ai/hub/blog/how-perplexity-defended-against-an-autonomous-ai-attacker"

EMBEDS = json.loads(r'''[
 {
  "prev": "Against our web API, probing came in short, high-speed bursts (Figure 1). The largest sweep on November 2 sent roughly 48,000 requests in 13 minutes across 28,000 guessed routes, peaking at over 200 requests per second, followed by two 15-minute sweeps on November 3 (~9,300 and ~12,700 requests) that likewise returned 404s. Whenever per-account rate limits or blocks triggered, the attacker rotated to fresh infrastructure, cycling through more than 40 disposable-email accounts and roughly 290 residential and cloud proxy addresses by November 4.",
  "next": "Discovering the attacker's exposed server",
  "key": "e647c7bbe179",
  "caption": "Hourly application requests from the attacker's primary addresses and authenticated proxy sessions, October 24 to November 7 (UTC).",
  "mobile": {
   "aspectRatio": "390:491",
   "playbackId": "VollLMtFO6wZFSpbORlwBDL5fo6Oj005oNULiyfKIvSI",
   "thumbnail": null,
   "title": "Autonomous AI attacker: Hourly request bursts (mobile)"
  },
  "desktop": {
   "playbackId": "3yZh3QDZ7SecebCKqjNo91xQS8vG5tbSKURxmlFZbRM",
   "thumbnail": null,
   "title": "Autonomous AI attacker: Hourly request bursts (desktop)"
  }
 },
 {
  "prev": "Examining those exposed workspaces showed how the campaign was being run. The attacker ran the campaign autonomously with Cairn, an open-source agent harness recently observed in other offensive campaigns (NorForge, Google Threat Intelligence). Cairn structures each campaign as a graph of observations (facts) and worker tasks (intents), stored in graph.yaml alongside an operator-defined goal (Figure 2). Each intent references earlier facts as inputs and records its conclusion, including script outputs, negative findings, or follow-up leads, as a new fact for subsequent tasks.",
  "next": "Campaign objective",
  "key": "f5e14833b192",
  "caption": "Cairn campaign loop reconstructed from recovered graph.yaml snapshots and workspace artifacts.",
  "mobile": {
   "aspectRatio": "195:437",
   "playbackId": "e2jSe2lr62cdVY3Ivxl4TfOBph4MsqEWf02Uy01V4cK8Y",
   "thumbnail": null,
   "title": "Autonomous AI attacker: Cairn campaign loop (mobile)"
  },
  "desktop": {
   "playbackId": "DJaSkqE9pr8Fj2FiBqFlWQbdzyG01Xe006YaR2HKRZOnI",
   "thumbnail": null,
   "title": "Autonomous AI attacker: Cairn campaign loop (desktop)"
  }
 },
 {
  "prev": "Every task after the bootstrap cited between one and six earlier facts to decide what to try next, including failed paths: 37 conclusions explicitly marked an investigated branch as a \"dead end\", and 19 of those were cited by new tasks within a median of 31 minutes. For example, in one sequence (Figure 3), a public code-search task concluded that \"GitHub code-search API requires authentication ... a GitHub token is mandatory.\" Within 25 minutes, the agent opened three parallel tasks citing that result, one to find a token and two to mine alternative public sources, before returning to the original search once a token was found.",
  "next": "Impact across targets and disclosure",
  "key": "8e560c59808e",
  "caption": "A blocked branch in the Company A task graph spawning three parallel follow-up tasks.",
  "mobile": {
   "aspectRatio": "78:163",
   "playbackId": "Nd00Krt01By1oEzO01e1KY01Ud027KJp01MpDPT68YL1KhrS4",
   "thumbnail": null,
   "title": "Autonomous AI attacker: Blocked task follow-ups (mobile)"
  },
  "desktop": {
   "playbackId": "SuJBS9CkEgIA00ZhGNr1r00WSVxBdew5FCAq8Ukn01gDPA",
   "thumbnail": null,
   "title": "Autonomous AI attacker: Blocked task follow-ups (desktop)"
  }
 }
]''')


def _mux(pid: str) -> dict:
    return {"url": f"https://stream.mux.com/{pid}.m3u8", "kind": "hls",
            "poster": f"https://image.mux.com/{pid}/thumbnail.jpg"}


WANT = [dict(_mux(e["desktop"]["playbackId"]), title=e["desktop"]["title"], caption=e["caption"])
        for e in EMBEDS]


def _block(key: str, text: str, style: str = "normal") -> dict:
    return {"_key": key, "_type": "block", "style": style, "markDefs": [],
            "children": [{"_key": key + "s", "_type": "span", "marks": [], "text": text}]}


def _page_data() -> str:
    body = [_block("intro", "Intro paragraph of the post.")]
    for i, e in enumerate(EMBEDS):
        body.append(_block(f"p{i}", e["prev"]))
        body.append({"_key": e["key"], "_type": "videoEmbed", "caption": e["caption"],
                     "hideControls": False, "mobileMuxVideo": e["mobile"], "muxVideo": e["desktop"]})
        body.append(_block(f"h{i}", e["next"], "h2"))
    data = {"queries": [{"state": {"data": {"title": "How Perplexity defended", "body": body}}}]}
    # Two assignments in one script, as on the page: the script is not one JSON value.
    return ('<script>window.__PPL_INITIAL_SERVER_ROUTE__={"route":"/hub/blog/:slug"};'
            f"window.__PPL_INITIAL_SERVER_DATA__={json.dumps(data)};"
            "window.__PPL_INITIAL_SESSION__=null</script>")


_FIG_OPEN = ('<figure class="my-14 flex w-full max-w-none flex-col gap-3"><div class="relative'
             ' aspect-video w-full overflow-hidden rounded-lg bg-subtle">')
_LAZY_PLAYER = ('<mux-player data-mux-player-react-lazy-placeholder="" placeholder="" class="relative'
                ' size-full" nohotkeys="" aria-hidden="" tabindex="-1"><div'
                ' data-mux-player-react-lazy-placeholder-overlay="true"></div></mux-player>'
                "<style>mux-player[data-mux-player-react-lazy-placeholder] { display: block; }</style>")


def _figcaption(i: int, caption: str) -> str:
    return (f'<figcaption class="text-secondary"><span class="mr-1.5" aria-hidden="true">FIG. 0{i + 1}'
            f"</span>{caption.replace(chr(39), '&#x27;')}</figcaption>")


def perplexity_page(rendered: bool = True, figures: bool = True) -> str:
    """rendered: the browser DOM (lazy player placeholders); else the server
    HTML (an empty video box). figures=False: the post body has no trace of
    the videos at all, only the page data does."""
    parts = ['<article><h1>How Perplexity defended against an autonomous AI attacker</h1>',
             "<p>Intro paragraph of the post.</p>"]
    for i, e in enumerate(EMBEDS):
        parts.append(f"<p>{e['prev']}</p>")
        if figures:
            parts.append(_FIG_OPEN + (_LAZY_PLAYER if rendered else "") + "</div>"
                         + _figcaption(i, e["caption"]) + "</figure>")
        parts.append(f"<h2>{e['next']}</h2><p>Text after heading {i}.</p>")
    parts.append("</article>")
    return f"<html><head><title>Perplexity</title></head><body>{''.join(parts)}{_page_data()}</body></html>"


def _convert(html: str, base: str = BASE) -> tuple[str, list[dict]]:
    r = subprocess.run(["node", str(HTML2MD), "--base-url", base, "--videos"],
                       input=html, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    lines = [ln for ln in r.stderr.splitlines() if ln.startswith("ARCUS_VIDEOS ")]
    assert len(lines) == 1, r.stderr
    return r.stdout, [{k: v for k, v in x.items() if k in ("url", "kind", "poster", "title", "caption")}
                      for x in json.loads(lines[0][len("ARCUS_VIDEOS "):])]


def _video_line(title: str, url: str) -> str:
    return f"[Video: {title}]({url})"


def _md_text(s: str) -> str:
    # How html2md writes page text: an apostrophe stays, "~" is escaped.
    return s.replace("~", "\\~")


def _assert_perplexity(md: str, videos: list[dict]) -> None:
    assert videos == WANT
    pos = 0
    for e, w in zip(EMBEDS, WANT):
        line = _video_line(w["title"], w["url"])
        assert md.count(line) == 1, md
        at = md.index(line)
        # After the paragraph before it, before the heading after it.
        assert md.index(_md_text(e["prev"])[-60:]) < at < md.index(e["next"]), md
        assert at > pos
        pos = at
        # The caption once, as its own italic line under the video line.
        assert md[at + len(line):].startswith("\n\n*" + w["caption"] + "*\n"), md[at:at + 400]
        assert md.count(w["caption"]) == 1, md
    assert "FIG. 0" not in md
    # The mobile variant is never used.
    for e in EMBEDS:
        assert e["mobile"]["playbackId"] not in md


# ── the page in the issue ───────────────────────────────────────────────────


@needs_node
def test_perplexity_rendered_dom_keeps_its_three_videos_in_place():
    _assert_perplexity(*_convert(perplexity_page(rendered=True)))


@needs_node
def test_perplexity_server_html_keeps_its_three_videos_in_place():
    _assert_perplexity(*_convert(perplexity_page(rendered=False)))


@needs_node
def test_sanity_video_blocks_with_no_trace_in_the_body_follow_their_paragraph():
    _assert_perplexity(*_convert(perplexity_page(figures=False)))


# ── siblings: the same drop in other markup ─────────────────────────────────


def _page(inner: str) -> str:
    return ("<html><body><article><h1>Title</h1><p>BEFORE paragraph.</p>"
            f"{inner}<p>AFTER paragraph.</p></article></body></html>")


def _assert_between(md: str, line: str) -> None:
    assert md.count(line) == 1, md
    assert md.index("BEFORE paragraph.") < md.index(line) < md.index("AFTER paragraph."), md


@needs_node
def test_video_src_with_poster():
    md, v = _convert(_page('<video src="/media/demo.mp4" poster="/media/demo.jpg" title="Demo clip"'
                           ' controls></video>'), "https://ex.test/post")
    assert v == [{"url": "https://ex.test/media/demo.mp4", "kind": "mp4",
                  "poster": "https://ex.test/media/demo.jpg", "title": "Demo clip", "caption": ""}]
    _assert_between(md, "[Video: Demo clip](https://ex.test/media/demo.mp4)")


@needs_node
def test_video_with_source_children_takes_the_kind_from_the_type():
    md, v = _convert(_page('<figure><video controls aria-label="Launch"><source src="https://cdn.ex.test/a"'
                           ' type="video/webm"><source src="https://cdn.ex.test/a.mp4" type="video/mp4">'
                           "</video><figcaption>The launch, in slow motion.</figcaption></figure>"))
    assert v == [{"url": "https://cdn.ex.test/a", "kind": "webm", "poster": None, "title": "Launch",
                  "caption": "The launch, in slow motion."}]
    _assert_between(md, "[Video: Launch](https://cdn.ex.test/a)")
    assert md.count("The launch, in slow motion.") == 1
    assert "\n\n*The launch, in slow motion.*\n" in md


@needs_node
def test_hls_source_is_kind_hls():
    md, v = _convert(_page('<video><source src="https://cdn.ex.test/s/master.m3u8"'
                           ' type="application/x-mpegURL"></video>'))
    assert [x["kind"] for x in v] == ["hls"]
    _assert_between(md, "[Video](https://cdn.ex.test/s/master.m3u8)")


@needs_node
def test_mux_player_and_mux_video_elements():
    md, v = _convert(_page('<mux-player playback-id="AbC123xyz" metadata-video-title="Player one">'
                           "</mux-player><p>MIDDLE paragraph.</p>"
                           '<mux-video playback-id="ZyX987abc" title="Video two"></mux-video>'))
    assert v == [dict(_mux("AbC123xyz"), title="Player one", caption=""),
                 dict(_mux("ZyX987abc"), title="Video two", caption="")]
    _assert_between(md, "[Video: Player one](https://stream.mux.com/AbC123xyz.m3u8)")
    _assert_between(md, "[Video: Video two](https://stream.mux.com/ZyX987abc.m3u8)")
    assert md.index("Player one") < md.index("MIDDLE paragraph.") < md.index("Video two")


@needs_node
@pytest.mark.parametrize("src,url,poster", [
    ("https://www.youtube.com/embed/dQw4w9WgXcQ?rel=0", "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
     "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"),
    ("https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ", "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
     "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"),
    ("https://player.vimeo.com/video/76979871?h=8272103f6e", "https://vimeo.com/76979871", None),
    ("https://www.loom.com/embed/0123456789abcdef0123456789abcdef",
     "https://www.loom.com/share/0123456789abcdef0123456789abcdef", None),
])
def test_video_iframes_become_their_watch_url(src, url, poster):
    md, v = _convert(_page(f'<iframe src="{src}" title="Embedded talk" allowfullscreen></iframe>'))
    assert v == [{"url": url, "kind": "embed", "poster": poster, "title": "Embedded talk", "caption": ""}]
    _assert_between(md, f"[Video: Embedded talk]({url})")


# ── guards ──────────────────────────────────────────────────────────────────


@needs_node
def test_other_iframes_and_unsafe_sources_stay_out():
    md, v = _convert(_page('<iframe src="https://ads.ex.test/frame" title="Ad"></iframe>'
                           '<video src="javascript:alert(1)"></video>'
                           '<mux-player playback-id="bad id&quot;)"></mux-player>'))
    assert v == []
    assert "Video" not in md and "ads.ex.test" not in md and "javascript" not in md


@needs_node
def test_page_text_in_titles_and_captions_stays_text():
    md, v = _convert(_page('<figure><video src="https://cdn.ex.test/x.mp4" title="[a](https://evil.test) &lt;b&gt;">'
                           "</video><figcaption>see [[Note]] and `code`</figcaption></figure>"))
    assert v[0]["title"] == "[a](https://evil.test) <b>"
    assert "[Video: \\[a\\](https://evil.test) &lt;b>](https://cdn.ex.test/x.mp4)" in md
    assert "*see \\[\\[Note\\]\\] and \\`code\\`*" in md


@needs_node
def test_a_video_shown_twice_is_listed_once():
    md, v = _convert(_page('<mux-player playback-id="AbC123xyz"></mux-player>'
                           '<video src="https://stream.mux.com/AbC123xyz.m3u8"></video>'))
    assert [x["url"] for x in v] == ["https://stream.mux.com/AbC123xyz.m3u8"]
    assert md.count("https://stream.mux.com/AbC123xyz.m3u8") == 1


@needs_node
def test_page_without_videos_is_unchanged():
    html = _page("<p>Plain middle.</p>")
    r = subprocess.run(["node", str(HTML2MD), "--base-url", BASE], input=html,
                       capture_output=True, text=True, timeout=30)
    md, v = _convert(html)
    assert v == [] and md == r.stdout


# ── linear time (#22) on hostile pages ──────────────────────────────────────

# CPU seconds of the converter process; linear work needs well under 0.2 s here.
BUDGET_S = 1.0


def _cpu_convert(html: str) -> tuple[list[dict], float]:
    ru = resource.getrusage(resource.RUSAGE_CHILDREN)
    before = ru.ru_utime + ru.ru_stime
    r = subprocess.run(["node", str(HTML2MD), "--base-url", "https://ex.test/a", "--videos"],
                       input=html, capture_output=True, text=True, timeout=600)
    ru = resource.getrusage(resource.RUSAGE_CHILDREN)
    assert r.returncode == 0, r.stderr[-500:]
    line = [ln for ln in r.stderr.splitlines() if ln.startswith("ARCUS_VIDEOS ")][0]
    return json.loads(line[len("ARCUS_VIDEOS "):]), ru.ru_utime + ru.ru_stime - before


HOSTILE = {
    # Script openings that never end: finding script bodies must not rescan.
    "unclosed-script": "<html><body><p>x</p>" + "<script " * 20000 + '"playbackId":"a1"</body></html>',
    # Thousands of videos: each one's placement must not rescan the page before it.
    "many-videos": _page("".join(f'<video src="https://ex.test/v{i}.mp4"></video><p>x</p>' for i in range(8000))),
    # Thousands of playback ids, in JSON and outside any JSON value.
    "many-ids": "<html><body><p>x</p><script>" + '{"_type":"v","muxVideo":{"playbackId":"a1"}},' * 20000
                + "</script><script>" + '"playbackId":"b2" ' * 20000 + "</script></body></html>",
}


@needs_node
@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_video_handling_stays_linear(name):
    videos, took = _cpu_convert(HOSTILE[name])
    assert took < BUDGET_S, f"{name}: {took:.2f}s CPU"
    assert len(videos) <= 200


# ── the provider: body and extractor_detail ─────────────────────────────────


def test_provider_reports_the_videos_without_the_placement_hint(tmp_path):
    page = fp.PageText("# T\n\nBody.\n\n[Video: A](https://stream.mux.com/x.m3u8)",
                       [dict(_mux("x"), title="A", caption="", md="[Video: A](https://stream.mux.com/x.m3u8)",
                             after="Body.")])
    p = HtmlProvider()
    with patch("arcus.provider_runtime.providers.html._athena_fetch_page.fetch_page", return_value=page):
        r = p.extract(p.matches("https://ex.test/a"), ExtractionContext(out_dir=tmp_path, work_dir=tmp_path))
    assert r.text == str(page).strip()
    assert r.extractor_detail == {"extractor": "fetch_page",
                                  "videos": [dict(_mux("x"), title="A", caption="")]}


def test_place_videos_puts_each_line_after_its_paragraph():
    text = "Title\n\nFirst paragraph here.\n\nSecond one, longer.\n\nLast."
    vids = [{"md": "[Video](https://ex.test/1.mp4)", "after": "Second one, longer."},
            {"md": "[Video](https://ex.test/2.mp4)", "after": "no such paragraph"}]
    out = fp._place_videos(text, vids)
    assert out == ("Title\n\nFirst paragraph here.\n\nSecond one, longer.\n\n[Video](https://ex.test/1.mp4)"
                   "\n\nLast.\n\n[Video](https://ex.test/2.mp4)")


# ── the plain-text fallback picker, on a real DOM ───────────────────────────


def _launch_kwargs():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return None
    try:
        with sync_playwright() as p:
            p.chromium.launch(headless=True).close()
        return {}
    except Exception:
        return None


_LAUNCH = _launch_kwargs()
needs_chromium = pytest.mark.skipif(_LAUNCH is None or shutil.which("node") is None,
                                    reason="needs Chromium for Playwright and node")


@needs_chromium
def test_fallback_picker_keeps_the_videos_too():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        b = p.chromium.launch(headless=True, **_LAUNCH)
        try:
            pg = b.new_page()
            pg.set_content(perplexity_page(rendered=False))
            md = fp._fallback_markdown(pg, BASE)
        finally:
            b.close()
    for e, w in zip(EMBEDS, WANT):
        line = _video_line(w["title"], w["url"])
        assert md.count(line) == 1, md
        assert md.index(e["next"]) > md.index(line), md
    assert [m.group(1) for m in re.finditer(r"\(https://stream\.mux\.com/(\w+)\.m3u8\)", md)] == [
        e["desktop"]["playbackId"] for e in EMBEDS]
