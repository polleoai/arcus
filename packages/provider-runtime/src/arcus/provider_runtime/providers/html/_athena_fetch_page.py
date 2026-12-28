#!/usr/bin/env python3
"""Fetch page content via Playwright for JS-heavy or paywalled sites.

Usage: python3 fetch-page.py <url>

Navigates to the URL, waits for content to render, extracts the main
text content from the DOM. Used as a fallback when html2md/curl fail.

Exit codes:
  0 — success (text content on stdout)
  1 — failure (error message on stderr)
"""

import bisect
import contextlib
import re
import secrets
import sys
import urllib.request

from arcus.provider_runtime import fetch_policy, fetch_rules, url_guard
from arcus.provider_runtime.final_markdown import final_markdown
from arcus.provider_runtime.providers._shared.html_table import table_blocks
from arcus.provider_runtime.providers._shared.markdown_text import break_field_seps, escape_md_text, markdown_url


class PageText(str):
    """A page's markdown (a plain str to every caller) that also carries the
    page's embedded videos (#29) and audio (#32): `videos` and `audio` are
    lists, in document order, of {url, kind, poster, title, caption, md, after,
    n}: md is the item's lines in the body, after the text of the paragraph
    before it (a placement hint); n is its place among both lists."""

    def __new__(cls, text, videos=(), audio=()):
        obj = super().__new__(cls, text)
        obj.videos = list(videos)
        obj.audio = list(audio)
        return obj


def _final(result):
    """The last step on what this module's callers get (final_markdown): a
    page's text, with its videos' and audio's lines, or None."""
    if not isinstance(result, str):
        return result
    if not isinstance(result, PageText):
        return final_markdown(result)
    return PageText(final_markdown(result), *(
        [{**m, 'md': final_markdown(m['md'])} if isinstance(m.get('md'), str) else m for m in media]
        for media in (result.videos, result.audio)))


def _html2md(html, base_url):
    """html2md on rendered HTML (never fetches): (markdown, videos, audio), or None."""
    import os, subprocess, json
    here = os.path.dirname(os.path.abspath(__file__))
    html2md = os.path.join(here, 'html2md.mjs')
    if not os.path.isfile(html2md):
        return None
    try:
        result = subprocess.run(
            ['node', html2md, '--base-url', base_url, '--videos'],
            input=html.encode('utf-8', 'replace'), capture_output=True, timeout=30,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if result.returncode != 0:
        return None
    # Bytes, decoded here: text mode would turn a "\r" into a line end after
    # html2md has placed its code by the line ends it saw.
    out, err = (b.decode('utf-8', 'replace') for b in (result.stdout, result.stderr))
    media = {'ARCUS_VIDEOS': [], 'ARCUS_AUDIO': []}
    for line in err.split('\n'):
        name, _, rest = line.partition(' ')
        if name in media:
            try:
                got = json.loads(rest)
            except ValueError:
                got = []
            media[name] = [v for v in got if isinstance(v, dict) and isinstance(v.get('md'), str)]
    return out, media['ARCUS_VIDEOS'], media['ARCUS_AUDIO']


def _norm(s):
    return re.sub(r'[\W_]+', '', (s or '').lower())


def _place_videos(text, videos):
    """Put each video's lines after the paragraph that preceded it on the page
    (the first one at or after the previous video's place whose text holds the
    end of that paragraph), or at the end; in order (#29). The plain-text
    fallback reads the page's text, which has no trace of a player."""
    paras = text.split('\n\n')
    start = 0
    for v in videos:
        tail = _norm(v.get('after'))[-80:]
        at = -1
        if tail:
            for i in range(start, len(paras)):
                if tail in _norm(paras[i]):
                    at = i
                    break
        if at == -1:
            paras.append(v['md'])
            start = len(paras)
        else:
            paras.insert(at + 1, v['md'])
            start = at + 2
            # The figure caption the page showed as text is now under the video.
            cap = _norm(v.get('caption'))
            nxt = _norm(paras[start]) if start < len(paras) else ''
            if cap and nxt and cap in nxt and len(nxt) <= len(cap) + 20:
                del paras[start]
    return '\n\n'.join(paras)


class BrowserNotInstalledError(RuntimeError):
    """Playwright's bundled Chromium is missing on this machine."""

    def __init__(self, detail=""):
        msg = ("Playwright's Chromium browser is not installed: run "
               "`playwright install chromium` (in the environment arcus runs in)")
        super().__init__(msg + (f". Detail: {detail}" if detail else ""))


def _launch_browser(p, **kwargs):
    """Launch headless Chromium (a seam so tests can pick the channel).

    A missing browser build raises BrowserNotInstalledError, whose message
    names the fix; it propagates to the provider's error field."""
    try:
        return p.chromium.launch(headless=True, **kwargs)
    except Exception as e:
        if "Executable doesn't exist" in str(e):
            raise BrowserNotInstalledError(str(e).splitlines()[0]) from e
        raise


class _GuardSession:
    """One guarded browser fetch: the guard snapshot, its guard proxy, and
    the per-context refusal records."""

    def __init__(self, guard=None, proxy=None):
        self.guard = guard
        self.proxy = proxy
        self.states = []
        self.nav_urls = []  # main-frame URLs, for robots.txt after redirects (#37)
        self.rules_refused = []  # navigations robots.txt stopped before they were sent

    @property
    def launch_kwargs(self):
        return url_guard.guarded_launch_kwargs(self.proxy) if self.proxy else {}


def _guarded_launch_kwargs(proxy):
    return url_guard.guarded_launch_kwargs(proxy)


def _new_page(browser, session, **kwargs):
    """Open a page. With a caller URL guard set (arcus.provider_runtime.
    url_guard), the page lives in its own context whose every request is
    checked by full URL, and the browser was launched through the session's
    guard proxy (which checks every connection, redirect hops included).
    Service workers are blocked so none can bypass the route.
    Without a guard this is exactly `browser.new_page(**kwargs)`.
    """
    ua = fetch_policy.current_user_agent()
    if ua is not None:  # the caller's agent: header and navigator.userAgent (#38)
        kwargs = {**kwargs, "user_agent": ua}
    if session.guard is None:
        page = browser.new_page(**kwargs)
    else:
        context = browser.new_context(service_workers="block", **kwargs)
        state = url_guard.install_browser_guard(context, session.guard, session.proxy)
        session.states.append(state)
        state.page = page = context.new_page()
    if fetch_rules.rules_active():
        _install_rules_route(page, session)
    if fetch_rules.robots_active():
        page.on("framenavigated",
                lambda fr: session.nav_urls.append(fr.url) if fr.parent_frame is None else None)
    return page


def _install_rules_route(page, session):
    """robots.txt and the rate limit (#37) for every main-frame navigation
    the page starts, before it is sent: a disallowed one is aborted (and
    raised after the fetch), and each one takes its rate-limit turn. Other
    requests fall through to the guard's route, if any. The browser follows
    redirects itself, so a redirect's target is checked after the fact
    (``_check_navigations``).

    Playwright runs route handlers in its own greenlet, which has its own
    contextvars context, so the caller's policy and guard scopes are captured
    here and the check runs in a copy of them."""
    import contextvars
    captured = contextvars.copy_context()

    def handler(route, request):
        main = request.is_navigation_request()
        if main:
            try:
                main = request.frame.parent_frame is None
            except Exception:  # noqa: BLE001 — frame unknown: check it anyway (fail closed)
                main = True
        if main:
            try:
                captured.copy().run(fetch_rules.before_request, request.url)
            except fetch_rules.RobotsDisallowedError as e:
                session.rules_refused.append(e)
                route.abort("blockedbyclient")
                return
        route.fallback()

    page.route("**/*", handler)


def _set_agent(page, default_ua):
    """The page's User-Agent header: the caller's (fetch policy) if set, else
    this path's own default."""
    page.set_extra_http_headers({"User-Agent": fetch_policy.current_user_agent() or default_ua})


def _run_guarded(fn, url, *args):
    """Run a browser fetch under the current guard (snapshotted here).

    Guarded: a per-fetch guard proxy is started first (failure to start =
    the fetch fails; there is no unproxied fallback), the fetch runs with the
    snapshot scoped to this thread, and afterwards a refused page navigation
    or a proxy that stopped mid-fetch raises UrlRefusedError — even where
    the fetch code itself would have swallowed the failure.
    """
    fetch_rules.refuse_in_text_only(url, "the browser")
    fetch_rules.refuse_browser_in_gate_mode(url, "the browser")
    guard, override, upstream = url_guard._snapshot()
    # robots.txt up front (no browser for a disallowed page); the page's own
    # rate-limit turn is taken by the navigation route, when it is sent.
    fetch_rules.check_robots(url)
    if guard is None:
        session = _GuardSession()
        try:
            result = fn(url, session, *args)
        finally:
            _check_navigations(session)
        return result
    url_guard.check_url(url, guard)
    with url_guard.GuardProxy(guard, upstream=upstream) as proxy:
        session = _GuardSession(guard, proxy)
        with url_guard.using_url_guard(guard, urlopen=override, upstream_proxy=upstream):
            try:
                result = fn(url, session, *args)
            except Exception:
                for s in session.states:
                    s.raise_if_refused(url)
                if proxy.failed:
                    raise url_guard.UrlRefusedError(url, "guard proxy stopped during the fetch")
                _check_navigations(session)
                raise
        for s in session.states:
            s.raise_if_refused(url)
        if proxy.failed:
            raise url_guard.UrlRefusedError(url, "guard proxy stopped during the fetch")
        _check_navigations(session)
    return result


def _check_navigations(session):
    """robots.txt for every page the browser ended up on (it follows
    redirects itself): a disallowed one refuses the fetch after the fact.
    A navigation the route stopped before it was sent is raised first."""
    if session.rules_refused:
        raise session.rules_refused[0]
    for nav in session.nav_urls:
        if nav.startswith(("http://", "https://")):
            fetch_rules.check_robots(nav)


def _is_x_url(url):
    """Detect X.com / twitter.com tweet URLs."""
    return bool(re.match(r'https?://(www\.)?(x\.com|twitter\.com)/[^/]+/status/\d+', url))


def _strip_tweet_header_items(items):
    """Strip leading header-chrome items from a per-tweet item list.

    Each X tweet article DOM walks as something like:
        text("Harrison Chase\\n@hwchase17\\n")
        img(<avatar/banner>)
        text("Your harness, your memory\\n107\\n680\\n3.9K\\n1.9M\\nAgent harnesses...")

    Approach: find the first text item whose content has a substantive
    body line (> 80 chars OR ends with prose punctuation), strip header
    chrome from THAT item, and drop everything before it. The avatar
    image between header text items gets dropped too.
    """
    METRIC_RE = re.compile(r'^[\d.,]+(K|M|B)?$')
    HANDLE_RE = re.compile(r'^@[A-Za-z0-9_]+$')
    DATE_RE = re.compile(r'^[A-Z][a-z]+ \d+(, \d{4})?$')

    NAME_RE = re.compile(r"^[A-Z][\w'.-]*( [A-Z][\w'.-]*){0,3}$")  # "Harrison Chase"

    def _is_chrome_line(s):
        if not s: return True
        if HANDLE_RE.match(s) or METRIC_RE.match(s): return True
        if s in ('·', 'Article', 'Views', 'Show this thread'): return True
        if DATE_RE.match(s): return True
        return False

    # Build a flattened view of all lines across all text items.
    flat_lines = []  # (item_idx, line_idx, line_str)
    for idx, item in enumerate(items):
        if item['type'] != 'text': continue
        for li, ln in enumerate(item.get('value', '').split('\n')):
            flat_lines.append((idx, li, ln.strip()))

    # Two-phase scan:
    #  Phase 1: identify the title (line right before/after the metrics
    #           row) — this is the tweet headline like "Your harness,
    #           your memory" — keep it as a body lead.
    #  Phase 2: identify the body start (first long prose line after the
    #           metrics row).
    title_pos = None      # (item_idx, line_idx) of the title line
    metrics_seen = False
    body_pos = None       # (item_idx, line_idx) of first body prose
    for k, (idx, li, s) in enumerate(flat_lines):
        if not s: continue
        if HANDLE_RE.match(s) or _is_chrome_line(s) and METRIC_RE.match(s):
            metrics_seen = metrics_seen or METRIC_RE.match(s)
            continue
        if _is_chrome_line(s): continue
        if NAME_RE.match(s):
            follow_strs = [fl[2] for fl in flat_lines[k+1:k+8] if fl[2]]
            if any(HANDLE_RE.match(fs) for fs in follow_strs[:3]):
                continue
        # Short non-prose line followed by metrics → this is the title.
        # Keep it (we'll emit as the body's lead) but continue scanning.
        if not metrics_seen and len(s) < 80 and s[-1:] not in '.!?…":':
            follow_strs = [fl[2] for fl in flat_lines[k+1:k+8] if fl[2]]
            if any(METRIC_RE.match(fs) for fs in follow_strs[:4]):
                if title_pos is None:
                    title_pos = (idx, li, s)
                continue
        # First substantive body line.
        body_pos = (idx, li)
        break

    if body_pos is None:
        return items  # safe fallback

    body_text_idx, body_line_idx = body_pos
    out = []
    # If we found a title, emit it as the body lead (bolded so it
    # visually stands out as the tweet's headline).
    if title_pos:
        out.append({'type': 'text', 'value': f"**{title_pos[2]}**\n"})
    # Emit the body-start text item with its header lines stripped.
    body_item = items[body_text_idx]
    body_lines = body_item['value'].split('\n')
    stripped = '\n'.join(body_lines[body_line_idx:]).rstrip()
    if stripped:
        out.append({'type': 'text', 'value': stripped + '\n'})
    out.extend(items[body_text_idx + 1:])
    return out


def _strip_engagement_metrics(text):
    """Remove tweet engagement metric clusters from anywhere in body.

    Rows of short numeric / view-count lines aren't part of the tweet
    content; they're X's UI chrome (replies / reposts / likes / views,
    "Read N replies", "Show this thread"). Strip clusters of 2+
    consecutive metric lines wherever they appear:

      14
      99
      622
      136K        ← strip these 4

      1.9M
      Views
      107
      680
      3.9K
      10K
      Read 107 replies   ← strip these 7

    Mid-body clusters (e.g., between a parent tweet and an embedded
    quote-card's body) get cleaned too. Standalone single-number lines
    embedded in prose are NOT touched (they could be legitimate prose
    figures).
    """
    if not text:
        return text
    METRIC = re.compile(r'^[\d.,]+(K|M|B)?$')
    DATE = re.compile(r'^[A-Z][a-z]+ \d+(, \d{4})?$')
    # Tweet timestamp footer: "7:50 AM · Apr 11, 2026" — X chrome. Matched on one
    # stripped line, never with re.M: the possessive \s*+ would eat a "\n" that $ needs.
    TIMESTAMP_FOOTER = re.compile(r'^\d+:\d+\s*[AP]M\s*·\s*[A-Z][a-z]+\s*\d++,?\s*+\d*+$')
    # X page footer copyright: "© 2026 X Corp."
    COPYRIGHT_FOOTER = re.compile(r'^©\s*20\d\d\s*X Corp\.?$')
    KEYWORDS = {
        'Views', 'Show this thread',
        # X long-form / Premium upsell chrome.
        'Want to publish your own Article?',
        'Upgrade to Premium',
        'Subscribe',
        # X page footer items (when capture descends past tweet body
        # into the page chrome — common for innerText fallback).
        '|', 'Terms of Service', 'Privacy Policy', 'Cookie Policy',
        'Accessibility', 'Ads info', 'More', 'Blog', 'Careers',
        'Brand Resources', 'Advertising', 'Marketing',
        'X for Business', 'Developers', 'News', 'Settings',
        'About', 'Download the X app', 'Help Center',
    }
    READ_REPLIES = re.compile(r'^Read \d+ repl(y|ies)$')

    def _strip_quote_prefix(s):
        # Strip leading blockquote markers (`> ` or `>`) so metric
        # detection works on quoted X cards too. Returns (stripped,
        # quote_prefix_str). Re-applying the prefix preserves the quote
        # context for non-metric lines.
        m = re.match(r'^(>\s*)+', s)
        return (s[m.end():] if m else s, m.group(0) if m else '')

    def _is_metric_line(s):
        unquoted, _ = _strip_quote_prefix(s.strip())
        unquoted = unquoted.strip()
        if not unquoted: return False
        if METRIC.match(unquoted): return True
        if unquoted in KEYWORDS or unquoted == '·': return True
        if READ_REPLIES.match(unquoted): return True
        if DATE.match(unquoted): return True
        if TIMESTAMP_FOOTER.match(unquoted): return True
        if COPYRIGHT_FOOTER.match(unquoted): return True
        return False

    def _is_blank_or_quote_blank(s):
        # `>` (quote-blank) and `` (true blank) both count as separators
        # between metric clusters in blockquoted content.
        return s.strip() in ('', '>')

    lines = text.split('\n')
    out = []
    i = 0
    while i < len(lines):
        run_end = i
        run_count = 0
        j = i
        while j < len(lines):
            if _is_metric_line(lines[j]):
                run_count += 1
                run_end = j
                j += 1
            elif _is_blank_or_quote_blank(lines[j]) and run_count > 0 and j + 1 < len(lines) and _is_metric_line(lines[j + 1]):
                j += 1
            else:
                break
        if run_count >= 2:
            i = run_end + 1
            continue
        out.append(lines[i])
        i += 1
    return re.sub(r'\n{3,}', '\n\n', '\n'.join(out)).strip() + '\n'


# A list item line: its indent, marker, and the space after the marker.
_LIST_ITEM_RE = re.compile(r'^( *)([-*+]|\d{1,9}[.)])( +|$)')
_FENCE_OPEN = re.compile(r'^ *(`{3,}|~{3,})')


def _code_fence_lines(text):
    """(line, in_code) for each line of markdown, in_code being True for a
    fenced code block's lines, its fences included. A fence may be indented
    (code inside a list item); a block left open runs to the end, as in
    CommonMark."""
    fence = None
    for line in text.split('\n'):
        if fence is None:
            m = _FENCE_OPEN.match(line)
            # A backtick fence's info string can't hold a backtick (CommonMark).
            if m and not (m.group(1)[0] == '`' and '`' in line[m.end():]):
                fence, at = m.group(1), m.start(1)
            yield line, fence is not None
        else:
            body = line.strip()
            # The closing fence: the same character, at least as long, and
            # indented at most 3 spaces past the opening fence's indent.
            if (body and set(body) == {fence[0]} and len(body) >= len(fence)
                    and len(line) - len(line.lstrip(' ')) <= at + 3):
                fence = None
            yield line, True


def _outside_code(text, fn):
    """text with fn applied to each run of lines outside fenced code blocks."""
    out, run, code = [], [], []
    for line, in_code in _code_fence_lines(text):
        if in_code:
            if run:
                out.append(fn('\n'.join(run)))
                run = []
            code.append(line)
        else:
            if code:
                out.append('\n'.join(code))
                code = []
            run.append(line)
    if run:
        out.append(fn('\n'.join(run)))
    if code:
        out.append('\n'.join(code))
    return '\n'.join(out)


# Lines equal to one of these labels are page chrome on docs/app sites,
# unless the page's own content says them (#34; see _KEEP_CONTENT_LABELS_JS).
_CHROME_LINES = frozenset({
    'Skip to main content',
    'Search...',
    'Search',
    '⌘K',
    '⌘KAsk AI',
    'Ask AI',
    'Navigation',
    'On this page',
    'On this page-',
    'Table of contents',
    'Edit this page',
    'Was this page helpful?',
    'Yes',
    'No',
    'Suggest edits',
    'Last updated',
    # Interactive tutorial / app widgets
    'Start',
    'Mark Complete',
    'Mark as Complete',
    'Mark as Read',
    'Continue',
    'Next', 'Previous',
    '×',  # modal close button
    # GitHub gist / repo page chrome
    'Show Gist options',
    'Embed',
    'Select an option',
    'Embed this gist in your website.',
    'Copy sharable link for this gist.',
    'Clone using the web URL.',
    'Learn more about clone URLs',
    'No results found',
    'Share',
    'Clone via HTTPS',
    'Instantly share code, notes, and snippets.',
    'Code',
    'Revisions',
    'Stars',
    'Forks',
})

# Article text equal to a one-word chrome label (#34): a FAQ answer "Yes", a
# "Code" heading, a list item "Continue". (Phrases like "Was this page
# helpful?" or a gist's tagline are never article text and are always dropped.)
# Each heading, paragraph, list item or FAQ entry whose whole text is such a
# label gets a mark at its end, unless it is hidden (outside a <details>),
# nothing but a link (pagination), part of a control (a button, menu, toolbar,
# tab list, search box, form, dialog or navigation), or beside buttons in a
# small widget. _strip_spa_chrome keeps the lines carrying the mark, then
# removes the mark. The mark is new for each page (_keep_mark), so that no page's
# source can hold it: taking it out would join the text on both sides of it. (A
# script of the page can read it once it is there; the last step comes after.)
_CONTENT_LABELS = sorted(label for label in _CHROME_LINES if re.fullmatch(r'[A-Za-z]+', label))


def _keep_mark():
    """Three random private-use characters of plane 15: html2md keeps them,
    and they count as no letter or digit."""
    return ''.join(chr(0xF0000 + secrets.randbelow(0xFFFE)) for _ in range(3))


_KEEP_CONTENT_LABELS_JS = """([labels, mark]) => {
  const L = new Set(labels);
  const CONTENT = 'p, li, h1, h2, h3, h4, h5, h6, dt, dd, summary, figcaption, blockquote';
  const CONTROL = 'button, [role=button], [role=menu], [role=menubar], [role=menuitem],'
    + ' [role=listbox], [role=option], [role=toolbar], [role=tablist], [role=tab],'
    + ' [role=navigation], [role=search], [role=dialog], nav, form, menu, select';
  const BESIDE = ':scope > button, :scope > [role=button], :scope > input, :scope > select';
  const text = (el) => (el.textContent || '').replace(/\\s+/g, ' ').trim();
  let n = 0;
  for (const el of document.body.querySelectorAll(CONTENT)) {
    // The source text, as html2md reads it (CSS text-transform aside).
    if (!L.has(text(el))) continue;
    // Hidden text is chrome (a closed dropdown), except a FAQ answer inside a
    // collapsed <details>, which html2md still converts.
    if (!el.getClientRects().length && !el.closest('details')) continue;
    if (el.closest(CONTROL)) continue;
    if (el.querySelector('button, [role=button], input, select')) continue;
    // An item that is nothing but a link is navigation (Previous / Next).
    const only = el.children.length === 1 ? el.firstElementChild : null;
    if (only && only.tagName === 'A' && text(only) === text(el)) continue;
    const box = el.parentElement;  // a small widget with its own buttons
    if (box && box.querySelector(BESIDE) && text(box).length < 200) continue;
    el.append(mark);
    n += 1;
  }
  return n;
}"""


# A heading's anchor on Mintlify sites: zero-width spaces right behind the "#"s.
_HEADING_ANCHOR = re.compile(r'^((?:[ \t>]|[-*+][ \t]|\d{1,9}[.)][ \t])*#{2,6} )\u200b+')


def _strip_spa_chrome(text, keep_mark=None):
    """Strip SPA navigation chrome that html2md captures along with body
    content. Common across docs sites (Mintlify, Docusaurus, GitBook,
    Nextra, Vercel) — they all render a header/sidebar/search-bar shell
    that gets included in `inner_text`/`outerHTML` extraction.

    Strips, by line-anchored pattern:
      * "Skip to main content"
      * "Search..."
      * `⌘K` keyboard hint (and `Ctrl+K`)
      * "Ask AI" button label
      * "Navigation" sidebar header
      * "On this page" TOC header (before TOC bullets)
      * Bare hash-anchor invisible header markers like `## ​Title`
        (Mintlify uses zero-width-space prefix on auto-anchored headings)

    `keep_mark` is what _KEEP_CONTENT_LABELS_JS put behind the page's own text
    that reads like chrome: such a line stays, the mark goes.

    Doesn't truncate — strips line-by-line, preserving everything that
    isn't recognized chrome.
    """
    if not text:
        return text

    # Multi-line gist Star/Fork blocks. Several forms observed:
    #   Form A: - [Star\n1,088\n(1,088)](url)You must be signed in...
    #   Form B: - [Star\n1,088](url)You must be signed in...
    #   Form C: - [Star\n45    ← truncated (no closing bracket/paren/auth-suffix)
    # Form C happens when the html2md converter couldn't close the link.
    # Strip ALL of them; the count line and any orphan brackets get
    # caught too. Has to run BEFORE line-by-line processing because the
    # content spans line boundaries.
    def _drop_gist_chrome(text):
        text = re.sub(
            r'-\s*\[(Star|Fork)\s*\n[\d,]+\s*\n\([\d,]+\)\][^\n]*You must be signed[^\n]*\n?',
            '', text,
        )
        text = re.sub(
            r'-\s*\[(Star|Fork)\s*\n[\d,]+\][^\n]*You must be signed[^\n]*\n?',
            '', text,
        )
        # Form C: truncated `- [Star\n45` with no closing bracket. Match the
        # opener line + the next line containing only a number (with optional
        # K/M/B suffix). Conservatively limit to the case where the next
        # line is JUST a number — won't false-positive on real prose.
        text = re.sub(
            r'-\s*\[(Star|Fork)\s*\n[\d,]+(K|M|B)?\s*\n',
            '', text,
        )
        # GitHub gist "Save ... to your computer" and embed-script lines —
        # both contain the gist hash but the prefix/suffix differs by user
        # and gist. Strip by anchoring on the stable "Save"/"Clone this
        # repository" prefixes. Match with optional leading bullet/whitespace.
        # [-* \t]*, not [-*\s]*: a prefix spanning lines rescanned every
        # run of blank and "---" lines from each line start (quadratic).
        text = re.sub(r'^[-* \t]*Save [\w./]+ to your computer and use it in GitHub Desktop\.\s*$\n?',
                      '', text, flags=re.MULTILINE)
        text = re.sub(r'Clone this repository at <script src="[^"]+"></script>\s*\n?', '', text)
        # "Learn more about clone URLs" markdown link — appears as a
        # standalone line in gist captures, sometimes twice (modal + main).
        # [^)\n]++: the target ends on its line (a target never spans lines),
        # so an unclosed link is not scanned to the end of the page from
        # every line that opens one (quadratic).
        text = re.sub(r'^\[Learn more about clone URLs\]\([^)\n]++\)\s*$\n?',
                      '', text, flags=re.MULTILINE)
        return text

    # Code blocks are left as written (#31).
    text = _outside_code(text, _drop_gist_chrome)

    CHROME_LINES = _CHROME_LINES
    # Also drop tutorial-progress strings like "0/10 completed",
    # "3/10 completed", etc.
    PROGRESS_RE = re.compile(r'^\d+/\d+ (completed|done|read)$')
    # Empty `### ` headings (from interactive modal scaffolds)
    EMPTY_HEADING_RE = re.compile(r'^#+\s*$')
    # GitHub gist Star/Fork count chrome lines like:
    #   - [Star
    #   1,088
    #   (1,088)](https://gist.github.com/login?...)You must be signed in...
    # These collapse to a multi-line link with parenthesized count and
    # a "You must be signed in" suffix. Detect by the suffix string
    # since it's stable across all gists.
    GIST_AUTH_SUFFIX = re.compile(r'You must be signed in to (star|fork) (a|this) gist')
    SPA_NAV_LINK_LINES_DROP_AFTER_HEADER = False  # off by default
    out = []
    for line, in_code in _code_fence_lines(text):
        if in_code:
            # A fenced code block is the page's content as written: no line
            # of it is chrome, and its indentation is meaning (#31).
            out.append(line)
            continue
        if keep_mark and keep_mark in line:
            out.append(line.replace(keep_mark, ''))  # the page's own text (#34)
            continue
        s = line.strip()
        # Also detect chrome lines with leading markdown markers
        # (`- Embed`, `# Select an option`, `* Share`).
        s_unmarked = re.sub(r'^[-*+]\s+', '', s)
        s_unmarked = re.sub(r'^#+\s+', '', s_unmarked)
        if s in CHROME_LINES or s_unmarked in CHROME_LINES: continue
        if PROGRESS_RE.match(s): continue
        if EMPTY_HEADING_RE.match(s): continue
        # GitHub gist Star/Fork action chrome — drop entire line
        # containing the auth-redirect suffix.
        if GIST_AUTH_SUFFIX.search(line): continue
        # Mintlify's zero-width-space-prefixed anchored headings — strip
        # the ZWSP so the heading reads cleanly. Only that one: others are the
        # page's, or split a "::" or an inline query in code (html2md).
        line = _HEADING_ANCHOR.sub(r'\1', line)
        out.append(line)
    out2 = []
    # Leading indentation in prose that just happened to be indented in the
    # HTML is reduced (4+ spaces would read as a code block). Indentation that
    # nests (#31) is kept: a list item under an open item, and an item's own
    # paragraphs, media and code at its content column. cols holds the open
    # items' content columns, outermost first.
    cols = []
    for line, in_code in _code_fence_lines('\n'.join(out)):
        indent = len(line) - len(line.lstrip(' '))
        nested = bool(cols) and 0 < indent <= cols[-1]
        if in_code:
            if indent == 0:
                cols = []  # code at the margin ends any list
            out2.append(line)
            continue
        if not line.strip():
            out2.append(line)
            continue
        item = _LIST_ITEM_RE.match(line)
        if item:
            if indent and not nested:
                # A bullet with no open item to nest under: one level.
                body = line.lstrip()
                line = '- ' + body[2:].lstrip() if body.startswith('- ') else body
                indent = 0
            while cols and cols[-1] > indent:
                cols.pop()
            # Content starts after the marker's spaces (1 to 4; with more, or
            # none, one space belongs to the marker).
            gap = len(item.group(3))
            cols.append(indent + len(item.group(2)) + (gap if 1 <= gap <= 4 else 1))
            out2.append(line)
            continue
        if indent == 0:
            cols = []
        elif (at := bisect.bisect_left(cols, indent)) < len(cols) and cols[at] == indent:
            del cols[at + 1:]  # cols ascend: a binary search keeps this linear
        elif (line.startswith('    ') and not line.startswith('     ')) or line.startswith(' ' * 8):
            line = line.lstrip()
            cols = []
        out2.append(line)
    text = _outside_code('\n'.join(out2), lambda t: re.sub(r'\n{3,}', '\n\n', t))
    return text.replace(keep_mark, '') if keep_mark else text


def _truncate_at_x_chrome(text):
    """Cut tweet body at the first X.com page-chrome marker.

    Tweet captures sometimes descend past the actual tweet body into X's
    page chrome — `Trending in ...`, `What's happening`, `New to X?`,
    `Read N replies`, the page footer, etc. Cluster-based metric strip
    handles dense chrome blocks but misses single-line markers that
    indicate "everything past here is page chrome." This function finds
    the EARLIEST such marker and truncates.

    Patterns matched (regex, multi-line):
      * `Trending in [A-Z][a-z]+` (any country/region)
      * `^What.s happening$` and similar trending headers
      * `^Politics · Trending$` and other category markers
      * `Read \d+ repl(y|ies)`
      * `^New to X\?` (signup prompt)
      * `^Don.t miss what.s happening`
      * Page footer: `^© 20\d\d X Corp` (catches the boundary even when
        cluster strip didn't)
    """
    if not text:
        return text
    # Optional leading bullet marker `- ` to catch chrome lines that
    # earlier passes incorrectly bulleted.
    BL = r"^(-\s+)?"
    patterns = [
        BL + r"Trending in [A-Z][\w ]+$",
        BL + r"Trending now$",
        BL + r"What['’]s happening$",
        BL + r"Who to follow$",
        BL + r"Relevant people$",
        BL + r"Politics · Trending$",
        BL + r"Sports · Trending$",
        BL + r"Entertainment · Trending$",
        BL + r"Read \d+ repl(y|ies)$",
        BL + r"New to X\?$",
        BL + r"Don['’]t miss what['’]s happening",
        BL + r"© 20\d\d X Corp",
        BL + r"Sign up with Apple",
        BL + r"Sign up with Google",
        BL + r"Sign up now to get your own",
        BL + r"Create account$",
        BL + r"By signing up, you agree to the Terms",
        r"^Show more$\nTerms",
    ]
    cuts = []
    for p in patterns:
        m = re.search(p, text, re.MULTILINE)
        if m:
            cuts.append(m.start())
    if cuts:
        return text[:min(cuts)].rstrip() + '\n'
    return text


def _bullet_lists_after_colon(text):
    """Detect prose lists that follow a colon-ending lead-in.

    Pattern:
        Thank you to a few people for review and thoughts:
        Sydney Runkle, who is doing a lot of great Deep Agents and memory work
        Viv Trivedy, who is a leading voice on agent harnesses
        ...

    The colon-ending line strongly signals "list follows." Each
    subsequent non-blank line that's medium-length (15-300 chars) and
    doesn't have terminal sentence-ending punctuation followed by a
    capital starter (i.e., is a single coherent item) gets bulleted.
    Stop when we hit a blank line or a line that looks like prose
    paragraph (long with terminal punctuation followed by capitalized
    next line).
    """
    if not text:
        return text
    lines = text.split('\n')
    out = []
    i = 0
    while i < len(lines):
        cur = lines[i]
        out.append(cur)
        cur_stripped = cur.rstrip()
        # Lead-in: line ending with `:` (excluding markdown header `:` cases)
        if cur_stripped.endswith(':') and len(cur_stripped) > 10 and len(cur_stripped) < 200:
            j = i + 1
            list_items = []
            while j < len(lines):
                nxt = lines[j]
                nxt_stripped = nxt.strip()
                if not nxt_stripped: break
                # Don't bullet lines already starting with markdown markers
                if nxt_stripped.startswith(('- ', '* ', '> ', '#', '|')): break
                # Item: 15-300 chars, not ending in mid-sentence punctuation
                # that suggests prose continuation. Allow ending with no
                # punct, or with `.`, `,`, etc.
                if 8 <= len(nxt_stripped) <= 300:
                    list_items.append(j)
                    j += 1
                    continue
                break
            # Only convert to bullets if we found 2+ list items.
            if len(list_items) >= 2:
                for idx in list_items:
                    if not lines[idx].lstrip().startswith('- '):
                        lines[idx] = '- ' + lines[idx].strip()
                # Replay these lines into out (they were not yet appended)
                for idx in list_items:
                    out.append(lines[idx])
                i = list_items[-1] + 1
                continue
        i += 1
    return '\n'.join(out)


def _merge_inline_div_breaks(text):
    """X wraps inline content (links, individual words) in
    `<div dir="ltr">` tags. Treating those as block elements during DOM
    walk produces spurious line breaks like:
        code
        . That code is the harness
        Sarah Wooders wrote a great blog
         on why "memory isn't a plugin"
    Rejoin lines that are clearly the same prose paragraph: a line that
    looks like inline-link aftermath followed by a punctuation- or
    short-content continuation.
    """
    if not text:
        return text
    lines = text.split('\n')
    out = []
    i = 0
    while i < len(lines):
        cur = lines[i]
        while i + 1 < len(lines):
            nxt = lines[i + 1]
            cur_stripped = cur.rstrip()
            nxt_stripped = nxt.lstrip()
            if not cur_stripped or not nxt_stripped:
                break
            # Real paragraph break: cur ends with sentence punctuation +
            # next starts with a capital letter (and nxt is reasonably long).
            if (cur_stripped[-1] in '.!?…' and nxt_stripped[:1].isupper()
                    and len(nxt_stripped) > 10):
                break
            # Merge if next line starts with punctuation continuation.
            if nxt_stripped[:1] in ',;:)]':
                cur = cur_stripped + nxt_stripped
                i += 1
                continue
            # Merge if cur ends with an opening bracket.
            if cur_stripped[-1:] == '(':
                cur = cur_stripped + nxt_stripped
                i += 1
                continue
            # Merge if next line is very short (≤ 3 chars) and consists
            # of just punctuation/connector — orphaned period/comma
            # that broke off after a linked word ("there was 512k lines
            # of code\n. That code...").
            if len(nxt_stripped) <= 3 and re.match(r'^[.,;:!?\s]+\S?', nxt_stripped):
                cur = cur_stripped + nxt_stripped
                i += 1
                continue
            # Merge if cur is short and looks like a linked phrase
            # ending in a noun/verb (no terminal punctuation) AND
            # next line starts with lowercase or quote (continuing prose).
            if (cur_stripped[-1].isalnum() and
                    (nxt_stripped[:1].islower() or nxt_stripped[:1] in '"\'(' or
                     nxt_stripped.startswith('on '))):
                cur = cur_stripped + ' ' + nxt_stripped
                i += 1
                continue
            break
        out.append(cur)
        i += 1
    return '\n'.join(out)


def _resolve_tco_links(text):
    """Resolve t.co short URLs to their final destinations. X displays
    long URLs through its t.co shortener; the short form is opaque
    (`https://t.co/abc123`) — useless for archival. Resolve them at
    capture time so the local copy preserves the real link.
    """
    import urllib.request, urllib.error
    seen = set()
    for short in re.findall(_TCO_PATTERN, text):
        if short in seen: continue
        seen.add(short)
        try:
            req = urllib.request.Request(short, headers={"User-Agent": "Mozilla/5.0"})
            with url_guard.urlopen(req, timeout=8) as r:
                final = r.url
            if final and final != short:
                text = text.replace(short, escape_md_text(final))
        except (urllib.error.URLError, urllib.error.HTTPError, Exception):
            # leave unresolved on failure — including a URL-guard refusal of
            # a hop: the link stays the opaque t.co form, nothing is fetched.
            pass
    return text


def fetch_x_tweet(url):
    post = _run_guarded(_fetch_x_tweet, url)
    return {**post, 'text': _final(post['text'])}


# X.com page chrome that follows the post in the body-fallback text (the
# whole page's inner_text, so not capped by a post's length). Each marker may
# be a pattern ("Read 11 replies"); the earliest match across all markers is
# cut (earliest = most aggressive trim). Whitespace before a "\n" is
# [^\S\n]* and runs are possessive, so a run of newlines is scanned once:
# "\s*\n\s*" and a multiline "^\s*" rescanned it from every position.
_X_CHROME_PATTERNS = tuple(re.compile(p, re.MULTILINE) for p in (
    r"Don[’']t miss what[’']s happening",
    r"Log in\nSign up",
    r"About\nDownload the X app",
    r"Terms of Service",
    r"© 20\d\d X Corp",
    r"Privacy Policy[^\S\n]*+\n\s*+\|",
    r"Cookie Policy",
    r"Show more\nTerms",
    r"\bNew to X\?",
    r"Sign up now to get your own",
    r"Read \d+ repl",
    r"Show this thread",
    r"^[^\S\n]*+Sign up with Apple",
))


def _x_chrome_cut(text):
    """Text before the earliest X page-chrome marker (stripped), or the text
    unchanged when no marker is found."""
    cuts = [m.start() for p in _X_CHROME_PATTERNS if (m := p.search(text))]
    return text[:min(cuts)].strip() if cuts else text


def _fetch_x_tweet(url, _session):
    """Specialized X.com tweet fetcher returning structured output:
       {'text': str, 'images': [url, ...]}

    Walks each `<article role="article">` (one per tweet in the thread)
    and extracts BOTH its tweet text and its attached images together,
    so the returned text positions images inline near the tweet they
    belong to instead of dumping every image at the end. Same-content
    images at different formats/sizes are deduped by the stable media
    ID (e.g., `HF_xyz` portion of `pbs.twimg.com/media/HF_xyz.jpg`),
    so a screenshot served as both .jpg and .png — which used to render
    twice locally — collapses to one reference.
    """
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = _launch_browser(p, **_session.launch_kwargs)
        page = _new_page(browser, _session, viewport={"width": 1280, "height": 1500})
        _set_agent(page, "Mozilla/5.0 (Macintosh) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36")
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
        except Exception:
            browser.close()
            return {'text': '', 'images': []}
        try: page.wait_for_selector('[data-testid="tweetText"]', timeout=15000)
        except Exception: page.wait_for_timeout(3000)
        for _ in range(8):
            page.evaluate("window.scrollBy(0, 1200)")
            page.wait_for_timeout(600)
        page.wait_for_timeout(1000)

        # Per-article extraction with DOM-order walk. Each <article
        # role="article"> represents one tweet. Within an article, walk
        # text and image nodes in document order so the resulting
        # markdown places images at their actual rendered positions
        # (inline within the prose), not all at the end. The per-article
        # boundary preserves the thread/reply structure; the in-order
        # walk preserves the inline image positioning.
        per_tweet = page.evaluate("""
            () => {
                function mediaId(url) {
                    const m = url.match(/pbs\\.twimg\\.com\\/media\\/([A-Za-z0-9_-]+)/);
                    return m ? m[1] : null;
                }
                function isHeaderChrome(text, hasMetrics) {
                    // Heuristic: lines that are part of the tweet header
                    // (author name, handle, timestamp, "Article" badge,
                    // metrics row of just numbers).
                    const t = text.trim();
                    if (!t) return true;
                    if (t.match(/^@[A-Za-z0-9_]+$/)) return true;
                    if (t.match(/^[\\d.,]+(K|M|B)?$/)) return true;
                    if (t === '·' || t === 'Article') return true;
                    if (t.match(/^[A-Z][a-z]+ \\d+$/)) return true;  // "Apr 3"
                    if (t.match(/^\\d+:\\d+ [AP]M · /)) return true;  // "7:50 AM ·"
                    if (t === 'Views') return true;
                    if (t === 'Show this thread' || t.match(/^Read \\d+ repl/)) return true;
                    return false;
                }
                function walkInOrder(art) {
                    var BLOCK_TAGS = new Set([
                        'DIV','P','SECTION','LI','UL','OL',
                        'BLOCKQUOTE','H1','H2','H3','H4','H5','H6','HEADER','FOOTER'
                    ]);
                    const out = [];
                    const seen = new Set();
                    const state = {buffer: ''};
                    function flushBuffer() {
                        if (state.buffer.trim()) {
                            out.push({type:'text', value: state.buffer});
                        }
                        state.buffer = '';
                    }
                    function recurse(node) {
                        if (node.nodeType === Node.TEXT_NODE) {
                            state.buffer += node.textContent;
                            return;
                        }
                        if (node.nodeType !== Node.ELEMENT_NODE) return;
                        if (node.tagName === 'IMG') {
                            if (node.currentSrc &&
                                node.currentSrc.includes('pbs.twimg.com/media') &&
                                node.naturalWidth > 100) {
                                const id = mediaId(node.currentSrc);
                                if (id && seen.has(id)) return;
                                if (id) seen.add(id);
                                flushBuffer();
                                out.push({
                                    type:'img',
                                    url: node.currentSrc.replace(/&name=\\w+/, '&name=large'),
                                });
                            }
                            return;
                        }
                        if (node.tagName === 'BR') {
                            state.buffer += '\\n';
                            return;
                        }
                        // Skip nested article/quote-card containers — they
                        // are handled as separate top-level entries.
                        if (node !== art && node.tagName === 'ARTICLE') return;
                        // List items: X renders bullets via CSS, not in
                        // text content. Detect <li> (or div/span with
                        // computed style list-item) and prepend `- ` so
                        // the markdown reconstructs the bullets visually.
                        var isLI = node.tagName === 'LI';
                        if (!isLI && (node.tagName === 'DIV' || node.tagName === 'SPAN')) {
                            try {
                                var cs = window.getComputedStyle(node);
                                if (cs && cs.display === 'list-item') isLI = true;
                            } catch (e) {}
                        }
                        if (isLI) {
                            // Ensure we're at line start before emitting bullet.
                            if (state.buffer && !state.buffer.endsWith('\\n')) state.buffer += '\\n';
                            state.buffer += '- ';
                        }
                        const isBlock = BLOCK_TAGS.has(node.tagName);
                        for (const child of node.childNodes) recurse(child);
                        if (isBlock && state.buffer && !state.buffer.endsWith('\\n')) {
                            state.buffer += '\\n';
                        }
                    }
                    recurse(art);
                    flushBuffer();
                    // Strip the leading text section if it's pure header
                    // chrome (author/handle/timestamp/metrics row).
                    if (out.length && out[0].type === 'text') {
                        const lines = out[0].value.split('\\n');
                        let startIdx = 0;
                        let sawHandle = false, sawMetrics = false;
                        for (let i = 0; i < Math.min(lines.length, 14); i++) {
                            const ln = lines[i].trim();
                            if (!ln) { startIdx = i + 1; continue; }
                            if (isHeaderChrome(ln, sawMetrics)) {
                                if (ln.match(/^[\\d.,]+(K|M|B)?$/)) sawMetrics = true;
                                if (ln.match(/^@/)) sawHandle = true;
                                startIdx = i + 1; continue;
                            }
                            // First non-header line — done.
                            startIdx = i;
                            break;
                        }
                        if (startIdx > 0) {
                            const stripped = lines.slice(startIdx).join('\\n').trim();
                            if (stripped) out[0] = {type:'text', value: stripped + '\\n'};
                            else out.shift();
                        }
                    }
                    return out;
                }
                const articles = Array.from(document.querySelectorAll('article[role="article"]'));
                const results = [];
                for (const art of articles) {
                    const items = walkInOrder(art);
                    if (items.length) results.push({items});
                }
                return results;
            }
        """)

        # Fallback: if articles didn't yield anything, fall back to the
        # tweetText-flat selector (legacy behavior).
        legacy_tweets = []
        legacy_images = []
        if not per_tweet:
            legacy_tweets = page.evaluate("""
                () => {
                    const seen = new Set(); const out = [];
                    for (const t of document.querySelectorAll('[data-testid="tweetText"]')) {
                        const txt = (t.innerText || '').trim();
                        if (txt.length > 10 && !seen.has(txt)) { seen.add(txt); out.push(txt); }
                    }
                    return out;
                }
            """)
            legacy_images = page.evaluate("""
                () => Array.from(document.querySelectorAll('img'))
                    .filter(i => i.currentSrc && i.currentSrc.includes('pbs.twimg.com/media'))
                    .filter(i => i.naturalWidth > 100)
                    .map(i => i.currentSrc.replace(/&name=\\w+/, '&name=large'))
            """)
        body_fallback = page.inner_text("body") if (not per_tweet and not legacy_tweets) else ""
        browser.close()

    # Emit text+images per tweet, deduped by media ID across the whole
    # thread. Each tweet is an ordered list of {type: 'text'|'img', ...}
    # items walked from the article DOM in document order — so images
    # appear at their actual rendered positions inline with prose, not
    # clumped at the end of each tweet section.
    seen_media = set()
    sections = []
    all_image_urls = []

    def _render_section(items_list):
        stripped_items = _strip_tweet_header_items(items_list)
        parts = []
        for item in stripped_items:
            if item['type'] == 'text':
                val = item.get('value', '')
                if not val.strip(): continue
                val = escape_md_text(val)  # page text stays text (#23)
                val = _merge_inline_div_breaks(val)
                val = _reconstruct_broken_urls(val)
                val = _resolve_tco_links(val)
                val = _restore_paragraph_breaks(val)
                val = _truncate_at_x_chrome(val)
                val = _strip_engagement_metrics(val)
                val = _bullet_lists_after_colon(val)
                parts.append(val.rstrip())
            elif item['type'] == 'img':
                url = item['url']
                m = re.search(r'pbs\.twimg\.com/media/([A-Za-z0-9_-]+)', url)
                key = m.group(1) if m else url
                if key in seen_media: return None  # signal: dedup hit, skip section
                seen_media.add(key)
                target = markdown_url(url)
                if not target: continue
                all_image_urls.append(url)
                parts.append(f"![]({target})")
        return "\n\n".join(p for p in parts if p)

    if per_tweet:
        rendered = []  # list of (handle_or_none, section_text)
        for entry in per_tweet:
            items_list = entry.get('items', [])
            # Detect the @handle for this entry — used for inlining
            # subsequent entries at the position of their handle mention
            # in earlier entries.
            handle = None
            for it in items_list:
                if it['type'] != 'text': continue
                m = re.search(r'@([A-Za-z0-9_]+)', it.get('value', ''))
                if m: handle = m.group(1); break
            section = _render_section(items_list)
            if section: rendered.append((handle, section))

        # Inline embedded quote/card sections (entries 2+) into the
        # parent section at the position where their handle is
        # referenced. If no reference is found, fall back to appending
        # with a `---` divider.
        if rendered:
            primary_handle, primary = rendered[0]
            for sub_handle, sub_section in rendered[1:]:
                if sub_handle and f'@{sub_handle}' in primary:
                    # Inline the sub-section right after the line that
                    # mentions @handle. Use a blockquote style so the
                    # embedded card is visually distinct.
                    quoted = '\n'.join('> ' + ln if ln else '>' for ln in sub_section.split('\n'))
                    pattern = re.compile(r'(^.*@' + re.escape(sub_handle) + r'.*$)', re.MULTILINE)
                    primary, n = pattern.subn(r'\1\n\n' + quoted.replace('\\', r'\\'), primary, count=1)
                    if n == 0:
                        primary = primary + '\n\n' + quoted
                else:
                    primary = primary + '\n\n---\n\n' + sub_section
            sections.append(primary)
        text = "\n\n---\n\n".join(sections)
    elif legacy_tweets:
        text = "\n\n---\n\n".join(escape_md_text(t) for t in legacy_tweets)
        for u in legacy_images:
            m = re.search(r'pbs\.twimg\.com/media/([A-Za-z0-9_-]+)', u)
            key = m.group(1) if m else u
            if key in seen_media: continue
            seen_media.add(key)
            all_image_urls.append(u)
        text = _reconstruct_broken_urls(text)
        text = _resolve_tco_links(text)
        text = _restore_paragraph_breaks(text)
        if all_image_urls:
            text = text.rstrip() + "\n\n" + "\n\n".join(f"![]({t})" for u in all_image_urls if (t := markdown_url(u))) + "\n"
    elif body_fallback:
        m = re.search(r'\bConversation\b', body_fallback)
        text = body_fallback[m.end():].strip() if m else ""
        # Strip X.com page chrome that follows the actual tweet content.
        # Use regex search so each marker can match patterns ("Read 11
        # replies") without us pre-enumerating numbers. Pick the EARLIEST
        # match across all markers — earliest = most aggressive trim.
        text = _x_chrome_cut(text)
        if len(text) < 50: text = ""
        text = escape_md_text(text)
    else:
        text = ""

    # Body-fallback path: text was extracted from page.inner_text("body").
    # No per-article structure available; apply post-processing then
    # append any images we got from the legacy selector path.
    if text and not per_tweet and not legacy_tweets:
        text = _reconstruct_broken_urls(text)
        text = _resolve_tco_links(text)
        text = _restore_paragraph_breaks(text)
        if all_image_urls:
            text = text.rstrip() + "\n\n" + "\n\n".join(f"![]({t})" for u in all_image_urls if (t := markdown_url(u))) + "\n"

    # `images` return field gives the deduped flat list of all media URLs
    # found across the thread (caller-facing convenience; the composed
    # `text` already has them positioned correctly).
    return {'text': break_field_seps(text), 'images': all_image_urls[:8]}  # pieces joined: no "::" (#25)


_TCO_PATTERN = r'https?://t\.co/[A-Za-z0-9]+'


def _fetch_x_thread(page, url):
    """X.com tweets are JS-rendered conversations. Walk the rendered DOM,
    pull the tweet text from every `[data-testid="tweetText"]` element,
    return joined. Selecting by tweetText directly (rather than requiring
    an `<article>` wrapper) is more resilient — X has changed wrapper
    markup multiple times but the tweetText testid is stable.

    Fixes the silent-truncation case where Athena previously got only the
    oembed root tweet (or nothing) and missed every reply/follow-up in a
    thread."""
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    # Try the canonical selector. If it doesn't appear, X may have shown
    # a login wall — fall through to body-text extraction below.
    selector_found = False
    try:
        page.wait_for_selector('[data-testid="tweetText"]', timeout=15000)
        selector_found = True
    except Exception:
        page.wait_for_timeout(3000)
    # X lazy-loads thread tweets on scroll; trigger a few scrolls.
    for _ in range(10):
        page.evaluate("window.scrollBy(0, 1200)")
        page.wait_for_timeout(600)
    page.wait_for_timeout(1500)
    tweets = page.evaluate("""
        () => {
            const seen = new Set();
            const out = [];
            for (const t of document.querySelectorAll('[data-testid="tweetText"]')) {
                const txt = (t.innerText || '').trim();
                if (txt.length > 10 && !seen.has(txt)) {
                    seen.add(txt);
                    out.push(txt);
                }
            }
            return out;
        }
    """)
    if not tweets:
        # Login-wall case: tweetText didn't render, but the page often
        # still has the canonical tweet content visible in body text
        # between "Conversation" and the footer/login UI. Slice it out.
        body = page.inner_text("body") or ""
        if not body:
            return None
        # Locate the Conversation marker and the trailing footer markers.
        m_start = re.search(r'\bConversation\b', body)
        if not m_start:
            return None
        sliced = body[m_start.end():]
        # Strip from where the "Don't miss" / "Log in" / footer cluster begins.
        for marker in ("Don’t miss what’s happening",
                       "Don't miss what's happening",
                       "Log in\nSign up",
                       "About\nDownload the X app"):
            i = sliced.find(marker)
            if i != -1:
                sliced = sliced[:i]
                break
        # Strip from "More replies" or login footer if those are first.
        sliced = sliced.strip()
        if len(sliced) < 50:
            return None
        # Restore paragraph breaks — X collapses them in body innerText.
        return _restore_paragraph_breaks(sliced)
    # Reconstruct URLs that X visually breaks across lines.
    joined = "\n\n---\n\n".join(tweets)
    joined = _reconstruct_broken_urls(joined)
    return joined


def _restore_paragraph_breaks(text):
    """X tweets often render as flat inline content; `inner_text` returns
    one long block (or single-newline-separated lines). Recovery
    heuristics:

      * Inline markers (mid-paragraph): insert paragraph break before
        numbered items (`NN —`), arrow bullets (`→ `), emoji section
        headers (`🔧 Setup`), or `Update March DD,` timestamps.
      * Single-newline-between-long-lines: convert to double newline.
        This handles the X long-form article case where each paragraph
        ends up on its own line but markdown collapses them when rendered.

    Idempotent: applying twice doesn't add extra blank lines because
    each pattern checks "not already at paragraph break."
    """
    if not text:
        return text
    NOT_AT_LINE_START = r'(?<!^)(?<!\n)'
    text = re.sub(NOT_AT_LINE_START + r'(\s)(\d{1,3}\s*[—\-–]\s+\S)', r'\n\n\2', text)
    text = re.sub(NOT_AT_LINE_START + r'(\s)(→ )', r'\n\n\2', text)
    text = re.sub(NOT_AT_LINE_START + r'(\s)([\U0001F300-\U0001FAFF]\s+[A-Z][A-Za-z &/]+)', r'\n\n\2', text)
    text = re.sub(NOT_AT_LINE_START + r'(\s)(Update\s+[A-Z][a-z]+\s+\d+[, ])', r'\n\n\2', text)

    # Prose paragraph recovery: single newline between two reasonably-long
    # lines becomes a paragraph break. Markdown renders single newlines
    # as soft line breaks (or just spaces); this gives the markdown
    # renderer the explicit double newline that matches X's visual
    # paragraph spacing.
    lines = text.split('\n')
    out_lines = []
    for i, line in enumerate(lines):
        out_lines.append(line)
        if i + 1 >= len(lines): break
        next_line = lines[i + 1]
        if (line.strip() and next_line.strip() and
                len(line.strip()) > 30 and len(next_line.strip()) > 30 and
                # Don't double-up if the next line is already a list item
                not re.match(r'^\s*[-*•]\s', next_line) and
                # Don't double-up after lines ending with comma/colon (likely flowing prose)
                line.rstrip().endswith(('.', '!', '?', '"', "'", ')', ']', '…'))):
            out_lines.append('')
    text = '\n'.join(out_lines)

    # Collapse 3+ blank lines to 2.
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip() + '\n'


def _reconstruct_broken_urls(text):
    """X.com displays long URLs broken across visual lines, like:
        http://\\ngithub.com/NicholasSpisak\\n/second-brain\\n…
    Collapse those back into one URL.

    Strategy: anchor on `https://` or `http://` followed by a newline,
    then greedily consume up to 6 short URL-character lines (until we
    hit a blank line, an ellipsis sentinel, or a non-URL character).
    """
    pattern = re.compile(
        r'(https?://)\n((?:[a-zA-Z0-9._/\-?=&%#~+]+\n){1,6})',
    )
    def collapse(m):
        scheme = m.group(1)
        lines = m.group(2).splitlines()
        # Stop at the first line that's pure ellipsis or empty.
        clean = []
        for ln in lines:
            ln_stripped = ln.strip().replace('…', '')
            if not ln_stripped:
                break
            clean.append(ln_stripped)
        return scheme + ''.join(clean)
    text = pattern.sub(collapse, text)
    # Drop trailing ellipsis right after a URL.
    # (the last "…" of a URL's run, past its first character): one pass per
    # run, where "(https?://\S+)…" rescanned the rest from every "http://"
    return _URL_RUN.sub(_drop_url_ellipsis, text)


_URL_RUN = re.compile(r'https?://\S++')


def _drop_url_ellipsis(m):
    url = m.group(0)
    i = url.rfind('…')
    return url[:i] + url[i + 1:] if i > url.index('//') + 2 else url


# The rendered DOM, including open shadow roots: web components (MDN's code
# examples, many design systems) move content into shadow DOM after load, and
# outerHTML leaves it out. getHTML() inlines each root as a declarative
# <template shadowrootmode>; outerHTML is the fallback on older engines.
_RENDERED_HTML_JS = """() => {
  const roots = [];
  const walk = (r) => {
    for (const el of r.querySelectorAll('*')) {
      if (el.shadowRoot) { roots.push(el.shadowRoot); walk(el.shadowRoot); }
    }
  };
  walk(document);
  const de = document.documentElement;
  if (roots.length && typeof de.getHTML === 'function') {
    return de.getHTML({shadowRoots: roots});
  }
  return de.outerHTML;
}"""


def _render_via_html2md(page, url, deep=False):
    """Render the page in Playwright, get the post-JS HTML, pipe it
    through html2md for structure-preserving markdown extraction.

    For JS-rendered SPAs (Kaggle, Notion, GitBook, etc.), the static
    server HTML is essentially empty —
    content is hydrated client-side. Rendering first via Playwright,
    then converting the live DOM's outerHTML, gives structure-aware
    markdown (headings, lists, images, links) instead of the flat-text
    fallback that loses every semantic boundary.

    When deep=True (caller is fetch_page_deep), extend the post-idle
    wait + walk through scroll-to-bottom-and-back to trigger lazy
    hydration patterns (Microsoft Security Blog, NYT, Medium-style
    progressive-content sites that the default timing leaves with
    nav-only captures).
    """
    import os
    here = os.path.dirname(os.path.abspath(__file__))
    if not os.path.isfile(os.path.join(here, 'html2md.mjs')):
        return None
    try:
        # Three-stage wait. domcontentloaded fires when the HTML is parsed
        # (fast path for static pages). networkidle catches SPAs whose
        # article body is hydrated after DCL — Microsoft Learn / Docusaurus /
        # Mintlify-style sites previously returned only the server-rendered
        # banner because we sampled the page before hydration. Bounded at 8s
        # because many sites never reach true idle (websockets, analytics
        # polling, lazy-loaded ads). Final settle sleep covers the JS-late
        # hydration case where the network is idle but the renderer hasn't
        # painted yet.
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        try:
            page.wait_for_load_state("networkidle", timeout=10000 if deep else 8000)
        except Exception:
            pass
        if deep:
            # Long-form articles that wire up content after networkidle
            # (lazy-loaded sections, scroll-triggered fetchers).
            page.wait_for_timeout(8000)
            # Scroll-to-bottom-and-back. Triggers intersection-observer
            # based loaders (Microsoft Security Blog, NYT, Medium clones)
            # that don't render body text until the section enters the
            # viewport. Three passes: down, up, down — middle pass
            # specifically targets sites that lazy-render on FIRST view
            # rather than on every-view.
            try:
                for _ in range(2):
                    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    page.wait_for_timeout(1500)
                    page.evaluate("window.scrollTo(0, 0)")
                    page.wait_for_timeout(800)
                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                page.wait_for_timeout(2000)
            except Exception:
                pass
        else:
            page.wait_for_timeout(3500)
        mark = _keep_mark()
        try:
            page.evaluate(_KEEP_CONTENT_LABELS_JS, [_CONTENT_LABELS, mark])
        except Exception:
            pass  # labels in the article may then be dropped as chrome, as before
        html = page.evaluate(_RENDERED_HTML_JS)
    except Exception:
        return None
    # Convert the DOM the browser rendered (#13). `--base-url` resolves
    # relative hrefs/img-srcs against the page's final URL (after any
    # redirect) and never fetches: html2md's own `--url` mode would
    # download the page again, statically and outside the URL guard,
    # and convert that copy instead.
    base_url = getattr(page, 'url', None) or url
    converted = _html2md(html, base_url)
    if converted is None or len(converted[0].strip()) <= 200:
        return None
    md = _strip_spa_chrome(_resolve_relative_urls_in_markdown(converted[0], base_url), mark)
    for m in converted[1] + converted[2]:
        for k, v in m.items():
            if isinstance(v, str):
                m[k] = v.replace(mark, '')
    # The videos (#29) and audio (#32) whose lines made it into the body.
    return PageText(md, [v for v in converted[1] if v['md'] in md],
                    [a for a in converted[2] if a['md'] in md])


def _resolve_relative_urls_in_markdown(text, base_url):
    """Resolve any remaining relative image/link URLs in markdown to
    absolute URLs based on the page's source URL.

    Defense-in-depth: html2md gets `--base-url` so it should resolve at
    extraction time, but some relative paths slip through (e.g., when
    the page uses `<base href>` overrides, or html2md's resolver misses
    a corner case). This pass catches any `![alt](./foo)` or
    `![alt](../foo)` or `![alt](relative.png)` references and rewrites
    them to absolute URLs that the asset pipeline can download.

    Same treatment for `[label](./relative)` text links.
    """
    if not text or not base_url:
        return text
    import urllib.parse

    def _abs(rel):
        try:
            return urllib.parse.urljoin(base_url, rel)
        except Exception:
            return rel

    def _is_relative(u):
        if not u: return False
        if u.startswith(('http://', 'https://', 'data:', 'mailto:', 'javascript:', 'tel:', '#')):
            return False
        # Already-local asset references (`../../assets/<slug>/<sha>.ext`)
        # — these are paths into Athena's content-addressed asset store,
        # NOT relative URLs to be resolved against the page's source URL.
        # Misinterpreting them broke 5 pages by rewriting valid local
        # references to nonexistent absolute URLs.
        if '../../assets/' in u or u.startswith(('assets/', '/assets/')):
            return False
        return True

    def _resolve(text):
        # Image references
        text = re.sub(
            r'(!\[[^\[\]]*\]\()((?:[^()\s]|\([^()\s]*\))+)(\s+"[^"\n]*")?(\))',  # linear: see _visible_chars
            lambda m: m.group(1) + (_abs(m.group(2)) if _is_relative(m.group(2)) else m.group(2))
                      + (m.group(3) or '') + m.group(4),
            text,
        )
        # Inline link references — but only when the URL is clearly a path
        # (contains `/` or starts with `.`); skip plain words inside [...]()
        # like `[Letta_AI](Letta_AI)` style cross-references.
        def _link_sub(m):
            url = m.group(2)
            if _is_relative(url) and ('/' in url or url.startswith('.')):
                return m.group(1) + _abs(url) + m.group(3)
            return m.group(0)
        return re.sub(r'(\[[^\[\]]+\]\()((?:[^()\s]|\([^()\s]*\))+)(\))', _link_sub, text)

    # Code blocks show markdown as written, links included (#31).
    return _outside_code(text, _resolve)


def fetch_page(url, deep=False):
    if fetch_rules.text_only():
        if deep:
            fetch_rules.refuse_in_text_only(url, "deep capture (the browser)")
        return _final(_fetch_page_text_only(url))
    return _final(_run_guarded(_fetch_page, url, deep))


# Text-only mode (#39): the static HTML, read once over guarded urllib.
TEXT_ONLY_MAX_BYTES = 5_000_000
_TEXT_ONLY_MIN_CHARS = 200  # less article text than this: the page needs JavaScript
_HTML_TYPES = ("text/html", "application/xhtml+xml")


def _decode(raw, resp):
    charset = resp.headers.get_content_charset()
    if not charset:
        m = re.search(rb'<meta[^>]{0,200}?charset=["\']?([A-Za-z0-9_.:-]{1,40})', raw[:4096], re.I)
        charset = m.group(1).decode('ascii') if m else 'utf-8'
    try:
        return raw.decode(charset, 'replace')
    except LookupError:
        return raw.decode('utf-8', 'replace')


def _visible_chars(md):
    """Characters of prose in markdown: links and images reduced to their text."""
    # Link text stops at a bracket and a URL at an unbalanced parenthesis,
    # so a run of "[" or "(" with no closer is one linear scan, not a rescan
    # from every opener (quadratic on hostile text).
    text = re.sub(r'!\[[^\[\]]*\]\((?:[^()]|\([^()]*\))*\)', ' ', md)
    text = re.sub(r'\[([^\[\]]*)\]\((?:[^()]|\([^()]*\))*\)', r'\1', text)
    return len(re.sub(r'[\s#>*_`|-]+', '', text))


def _allow_any(_url):
    return None


def _fetch_page_text_only(url):
    """No browser and no page JavaScript: one guarded urllib GET (agent,
    upstream proxy, robots.txt and the rate limit apply), the static HTML
    through html2md --base-url and the rendered path's cleanup. A response
    that isn't a text page, or is too large, raises NotTextError; a page with
    almost no text without its scripts raises NeedsJavaScriptError."""
    url_guard._require_http(url)
    req = urllib.request.Request(url, headers={
        "Accept": "text/html,application/xhtml+xml;q=0.9,text/plain;q=0.5"})
    # Only http(s), on every hop: without a caller guard, a pass-through one
    # gives urllib's guarded path (which refuses file:, ftp:, data: and
    # redirects to them).
    scope = (url_guard.using_url_guard(_allow_any) if url_guard.get_url_guard() is None
             else contextlib.nullcontext())
    with scope, url_guard.urlopen(req, timeout=30) as resp:
        final = resp.geturl() or url
        url_guard._require_http(final)
        header = (resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        raw = resp.read(TEXT_ONLY_MAX_BYTES + 1)
    if len(raw) > TEXT_ONLY_MAX_BYTES:
        raise fetch_rules.NotTextError(url, f"larger than {TEXT_ONLY_MAX_BYTES} bytes")
    if not header:  # no type: HTML only if it starts like HTML
        head = raw[:1024].lstrip().lower()
        header = "text/html" if head.startswith((b"<!doctype html", b"<html")) else ""
    if header not in _HTML_TYPES and header != "text/plain":
        raise fetch_rules.NotTextError(url, f"not a text page ({header or 'no type'})")
    text = _decode(raw, resp)
    if header == "text/plain":
        if not text.strip():
            raise fetch_rules.NotTextError(url, "empty text")
        return PageText(_plain_text_to_markdown(text))  # escaped like any page text
    converted = _html2md(text, final)
    if converted is None:
        raise fetch_rules.NotTextError(url, "the HTML could not be converted (html2md)")
    md = _strip_spa_chrome(_resolve_relative_urls_in_markdown(converted[0], final))
    if _visible_chars(md) < _TEXT_ONLY_MIN_CHARS:
        raise fetch_rules.NeedsJavaScriptError(url)
    return PageText(md, [v for v in converted[1] if v['md'] in md],
                    [a for a in converted[2] if a['md'] in md])


def _fetch_page(url, _session, deep=False):
    """Fetch page content using Playwright. Routes X.com tweet URLs through
    a thread-aware extractor that walks every <article> on the conversation
    page; falls back to the generic main-content extractor for other URLs.

    deep=True extends timing + adds scroll-to-bottom-and-back to trigger
    lazy hydration. Use for JS-heavy articles where the default capture
    returns nav-only content (Microsoft Security Blog, NYT, Medium clones)."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = _launch_browser(p, **_session.launch_kwargs)
        page = _new_page(browser, _session)
        _set_agent(page, "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                         "AppleWebKit/537.36 (KHTML, like Gecko) "
                         "Chrome/131.0.0.0 Safari/537.36")

        # X.com tweets need thread-aware extraction.
        if _is_x_url(url):
            try:
                tweets_text = _fetch_x_thread(page, url)
                if tweets_text and len(tweets_text.strip()) > 50:
                    browser.close()
                    return _plain_text_to_markdown(tweets_text)
            except Exception:
                pass  # fall through to generic extractor

        # Generic SPA-friendly path: render via Playwright, then run
        # the rendered HTML through html2md for structure preservation
        # (headings, bullets, links, images). Falls back to plain-text
        # extraction only if this returns nothing.
        rendered_md = _render_via_html2md(page, url, deep=deep)
        if rendered_md and len(rendered_md.strip()) > 200:
            browser.close()
            return rendered_md

        page.goto(url, wait_until="domcontentloaded", timeout=20000)

        # Dismiss LinkedIn login modals if present
        try:
            dismiss = page.query_selector('[aria-label="Dismiss"], .modal__dismiss, [data-tracking-control-name="public_post_feed-join-form-dismiss"]')
            if dismiss:
                dismiss.click()
                page.wait_for_timeout(500)
        except Exception:
            pass

        # Wait for main content to render
        try:
            page.wait_for_selector("article, main, [role='main'], .article-body, .feed-shared-update-v2",
                                   timeout=10000)
        except Exception:
            page.wait_for_timeout(5000)

        md = _fallback_markdown(page, getattr(page, 'url', None) or url)
        browser.close()
        return md


# Content-root choice for the plain-text fallback (#10), mirroring html2md.mjs:
# a container holding under _THIN_ROOT_RATIO of the page's non-chrome text (on a
# page with at least _THIN_ROOT_MIN_BODY such characters) is a teaser/hero or one post of many,
# not the content root, so the next selector or the whole body is used instead.
_THIN_ROOT_RATIO = 0.3
_THIN_ROOT_MIN_BODY = 1000
# LinkedIn-specific selectors included.
_CONTENT_SELECTORS = ["article", ".feed-shared-update-v2__description", ".article-content",
                      "main", "[role='main']", ".article-body"]


# Page chrome, removed from the DOM before the text is read (#21), mirroring
# stripChrome in html2md.mjs: these elements and any element whose ARIA role is
# navigation, banner, contentinfo or dialog, with their whole subtree, inside
# the content element as well as around it. Runs after _DROP_LINK_MENUS_JS, so a
# title heading inside chrome still marks where the content starts.
_DROP_CHROME_JS = """() => {
  const TAGS = new Set(['script', 'style', 'nav', 'header', 'footer', 'aside',
                        'noscript', 'svg', 'iframe']);
  const ROLE = /^(?:navigation|banner|contentinfo|dialog)\\b/i;
  const drop = [];
  for (const el of document.body.querySelectorAll('*')) {
    if (TAGS.has(el.localName) || ROLE.test(el.getAttribute('role') || '')) drop.push(el);
  }
  for (const el of drop) el.remove();
  return drop.length;
}"""


# Visible text length of the page's chrome (outermost matches only), so the
# thin-root ratio is judged against content text, as html2md.mjs does. Once
# _DROP_CHROME_JS has run there is none left; this covers a page where it failed.
_CHROME_TEXT_JS = """() => {
  const sel = 'nav, header, footer, aside, [role=navigation], [role=banner],'
            + ' [role=contentinfo], [role=dialog]';
  let n = 0;
  for (const el of document.body.querySelectorAll(sel)) {
    if (el.parentElement && el.parentElement.closest(sel)) continue;
    n += (el.innerText || '').trim().length;
  }
  return n;
}"""


# Site menus not marked up as navigation (#19), mirroring stripLinkMenus in
# html2md.mjs: an element with at least _MENU_MIN_LINKS real links (not "#" or
# javascript:) and at most _MENU_MAX_CHARS_PER_LINK visible characters per link,
# that ends before the page's title (its first <h1> with text outside links), is
# removed from the DOM before the text is read. Blocks holding the title, link
# lists inside or after the article, and pages with no title are left alone.
_MENU_MIN_LINKS = 10
_MENU_MAX_CHARS_PER_LINK = 60
_DROP_LINK_MENUS_JS = """([minLinks, maxChars]) => {
  const RAW = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEXTAREA', 'TEMPLATE']);
  let title = null;
  for (const h of document.body.querySelectorAll('h1')) {
    const w = document.createTreeWalker(h, NodeFilter.SHOW_TEXT);
    let own = 0;
    for (let t = w.nextNode(); t; t = w.nextNode()) {
      if (!t.parentElement.closest('a')) own += t.data.trim().length;
    }
    if (own) { title = h; break; }
  }
  if (!title) return 0;
  const drop = [];
  const visit = (el) => {
    let text = 0, links = 0;
    for (const c of el.childNodes) {
      if (c.nodeType === Node.TEXT_NODE) text += c.data.replace(/\\s+/g, ' ').trim().length;
      else if (c.nodeType === Node.ELEMENT_NODE && !RAW.has(c.tagName)) {
        const r = visit(c); text += r[0]; links += r[1];
      }
    }
    if (el.tagName === 'A') {
      const href = el.getAttribute('href');
      if (href && !/^(#|javascript:)/i.test(href)) links += 1;
    }
    if (links >= minLinks && text <= maxChars * links && !el.contains(title)
        && (el.compareDocumentPosition(title) & Node.DOCUMENT_POSITION_FOLLOWING)) {
      drop.push(el);
    }
    return [text, links];
  };
  visit(document.body);
  for (const el of drop) el.remove();  // inner ones first; an ancestor then goes whole
  return drop.length;
}"""


# Tables in the plain-text fallback (#30): innerText runs a table's cells
# together. Each rendered table with no table inside it is read cell by cell,
# then replaced by a token line (OPEN<nonce>-<n>CLOSE, private-use marks) that
# _put_tables turns into a GFM table (or text blocks for a layout table) once
# the text is escaped. An outer layout table keeps its text, as before.
_MARK_TABLES_JS = """(nonce) => {
  const out = [];
  const tables = [...document.body.querySelectorAll('table')]
    .filter((t) => !t.querySelector('table') && t.getClientRects().length);
  for (const t of tables) {
    const rows = [];
    for (const tr of t.rows) {
      if (!tr.getClientRects().length) continue;  // a hidden row isn't page text
      const cells = [];
      for (const c of tr.cells) {
        const text = c.getClientRects().length ? (c.innerText || '') : '';
        cells.push({text, colspan: c.colSpan, rowspan: c.rowSpan});
      }
      rows.push(cells);
    }
    const caption = t.caption && t.caption.getClientRects().length ? (t.caption.innerText || '') : '';
    const d = document.createElement('div');
    d.textContent = '\\ue010' + nonce + '-' + out.length + '\\ue011';
    t.replaceWith(d);
    out.push({caption, rows});
  }
  return out;
}"""


_MARK_LISTS_JS = """(nonce) => {
  // Each rendered <li> starts with a token naming its indent and marker (#31):
  // a child list is indented by its parent marker's width, an <ol> numbered
  // (start, value and reversed honoured). Items that don't render on their own
  // line (inline menus) and hidden ones get none.
  const indentOf = new WeakMap();   // li -> indent of its content
  const depthOf = new WeakMap();
  const atOf = new WeakMap();       // li -> indent of its own marker
  let n = 0;
  for (const list of document.body.querySelectorAll('ul, ol')) {
    if (!list.getClientRects().length) continue;
    const parent = list.parentElement && list.parentElement.closest('li');
    const base = parent && indentOf.has(parent) ? indentOf.get(parent) : 0;
    const depth = parent && depthOf.has(parent) ? depthOf.get(parent) + 1 : 0;
    const items = [...list.children].filter((c) => c.tagName === 'LI');
    const ordered = list.tagName === 'OL';
    const reversed = ordered && list.reversed;
    let marked = false;
    let first = true;
    let num = ordered && list.hasAttribute('start') ? list.start : (reversed ? items.length : 1);
    for (const li of items) {
      if (ordered && li.hasAttribute('value')) num = li.value;
      const marker = ordered ? Math.min(Math.max(num, 0), 999999999) + '.' : '-';
      num += reversed ? -1 : 1;
      if (!li.getClientRects().length) continue;
      const d = getComputedStyle(li).display;
      if (d !== 'list-item' && d !== 'block') continue;
      // Past ten levels a list goes on at the tenth level's indent.
      const capped = depth >= 10;
      indentOf.set(li, capped ? base : base + marker.length + 1);
      depthOf.set(li, capped ? depth - 1 : depth);
      const at = capped ? atOf.get(parent) || 0 : base;
      atOf.set(li, at);
      // A child list not starting at 1 needs a blank line before it (CommonMark).
      const blank = first && depth > 0 && ordered && marker !== '1.' ? '-b' : '';
      first = false;
      li.insertBefore(document.createTextNode('\\ue012' + nonce + '-' + at + '-' + marker + blank + '\\ue013'), li.firstChild);
      n += 1;
      marked = true;
    }
    // The list's end, so the text after it starts a new block (#26).
    if (marked) list.after(document.createTextNode('\\ue014' + nonce + '-' + base + '\\ue015'));
  }
  return n;
}"""

def _put_tables(md, tables, nonce):
    """Each table token in the escaped fallback text -> its markdown (#30)."""
    if not tables:
        return md

    def one(m):
        i = int(m.group(1))
        if i >= len(tables) or not isinstance(tables[i], dict):
            return ""
        t = tables[i]
        rows = []
        for r in t.get("rows") or []:
            cells = []
            for c in r or []:
                if not isinstance(c, dict):
                    continue
                text = escape_md_text(str(c.get("text") or ""))
                cells.append({"text": text, "block": text, "colspan": c.get("colspan"),
                              "rowspan": c.get("rowspan")})
            rows.append(cells)
        caption = escape_md_text(re.sub(r"\s+", " ", str(t.get("caption") or "")).strip())
        return "\n\n" + table_blocks(rows, [caption]) + "\n\n"

    md = re.sub("\ue010" + re.escape(nonce) + r"-(\d{1,6})\ue011", one, md)  # int()-safe
    return re.sub(r"\n{3,}", "\n\n", md).strip()


def _put_lists(md, nonce):
    """Each list token in the escaped fallback text -> the item's indent and
    marker (#31); the item's text follows on the same line. One pass over the
    tokens; the whitespace around each is trimmed with str.strip (linear)."""
    n = re.escape(nonce)
    tok = re.compile("\ue012" + n + r"-(\d{1,6})-(-|\d{1,9}\.)(-b)?\ue013|\ue014" + n + r"-(\d{1,6})\ue015")
    ms = list(tok.finditer(md))
    if not ms:
        return md
    chunks = [md[:ms[0].start()]] + [md[a.end():b.start()] for a, b in zip(ms, ms[1:])] + [md[ms[-1].end():]]
    out = [chunks[0]]
    prev_item = False   # the token before was an item's, with only whitespace since
    for i, m in enumerate(ms):
        after = chunks[i + 1].lstrip()
        if m.group(2) is not None:
            marker = m.group(2) + " "
            if prev_item:
                # An item holding only a list: "- - a" (a bare "-" line would
                # underline the text above it).
                out[-1] = ""
                out.append(marker)
            else:
                # A child list not starting at 1 can't interrupt its parent's
                # text (CommonMark): a blank line before it (-b).
                out[-1] = out[-1].rstrip() + "\n\n" if m.group(3) else out[-1].rstrip(" \t")
                out.append(" " * int(m.group(1)) + marker)
            prev_item = not after
        else:
            # A list's end: a new line when another token follows, else a blank
            # line, the text after it indented as the item it is in.
            out[-1] = out[-1].rstrip()
            out.append("\n" if i + 1 < len(ms) and not after else "\n\n" + " " * int(m.group(4)))
            prev_item = False
        out.append(after)
    return re.sub(r"\n{3,}", "\n\n", "".join(out)).rstrip()

def _pick_main_text(page, tables=None, nonce=""):
    """Text of the page's content root, or None when the page has < 100 chars.
    With a `tables` list, the page's tables are read into it and left as
    tokens in the text (#30; see _MARK_TABLES_JS)."""
    try:
        page.evaluate(_DROP_LINK_MENUS_JS, [_MENU_MIN_LINKS, _MENU_MAX_CHARS_PER_LINK])
    except Exception:
        pass  # read the page as it is
    try:
        page.evaluate(_DROP_CHROME_JS)
    except Exception:
        pass  # chrome stays in the text; it is still left out of the thinness check
    if tables is not None:
        try:
            found = page.evaluate(_MARK_TABLES_JS, nonce)
            if isinstance(found, list):
                tables.extend(found)
        except Exception:
            pass  # tables read as text, as before
        try:
            page.evaluate(_MARK_LISTS_JS, nonce)
        except Exception:
            pass  # list items read as lines, as before
    body = page.inner_text("body") or ""
    body_len = len(body.strip())
    try:
        chrome_len = int(page.evaluate(_CHROME_TEXT_JS) or 0)
    except Exception:
        chrome_len = 0  # judge against the whole body, as before
    content_len = max(body_len - chrome_len, 0)
    for selector in _CONTENT_SELECTORS:
        el = page.query_selector(selector)
        if not el:
            continue
        text = el.inner_text() or ""
        n = len(text.strip())
        if n <= 100:
            continue
        if content_len >= _THIN_ROOT_MIN_BODY and n < _THIN_ROOT_RATIO * content_len:
            continue
        return text
    return body if body_len > 100 else None


def _fallback_markdown(page, base_url):
    """The plain-text fallback's markdown: the content root's text, with the
    page's embedded videos (#29) and audio (#32) placed after the paragraphs
    they followed. They are read from the DOM before the picker removes anything."""
    videos, audio = [], []
    try:
        converted = _html2md(page.evaluate(_RENDERED_HTML_JS), base_url)
        if converted is not None:
            videos, audio = converted[1], converted[2]
    except Exception:
        pass  # the text without its media
    tables, nonce = [], secrets.token_hex(8)
    text = _pick_main_text(page, tables, nonce)
    if not text:
        return None
    md = _put_lists(_put_tables(_plain_text_to_markdown(text), tables, nonce), nonce)
    media = sorted(videos + audio, key=lambda m: m.get('n') if isinstance(m.get('n'), int) else 0)
    return PageText(_place_videos(md, media), videos, audio)


def _plain_text_to_markdown(text):
    """Plain page text (innerText) -> the note's markdown: cleaned, then escaped
    so page text can't become a live tag, link or embed (#23)."""
    return escape_md_text(clean_text(text))


# A line holding nothing but a sign-in or cookie-consent control's label.
_UI_LABEL_LINE = re.compile(
    r'^[ \t]*(?:sign[ -]?(?:up|in)|log[ -]?(?:in|out)|accept(?: all)?(?: cookies)?'
    r'|reject all(?: cookies)?|allow all(?: cookies)?|(?:cookie|privacy) (?:settings|preferences)'
    r'|manage (?:cookies|preferences))(?: (?:now|here|for free))?[.!]?[ \t]*(?:\n|$)',
    re.IGNORECASE | re.MULTILINE)


def clean_text(text):
    """Clean up extracted page text."""
    text = re.sub(r'\t+', ' ', text)
    # Drop lines that are only a UI label (a "Sign in" button, an "Accept all
    # cookies" banner button). Prose mentioning these words keeps every word
    # (#33): this used to cut any line from the word to its end.
    text = _UI_LABEL_LINE.sub('', text)
    return re.sub(r'\n{3,}', '\n\n', text).strip()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python3 fetch-page.py <url> [--x-tweet]", file=sys.stderr)
        sys.exit(1)

    url = sys.argv[1]
    is_x_mode = '--x-tweet' in sys.argv

    try:
        if is_x_mode or _is_x_url(url):
            # Structured output: text on stdout, images on stderr (one URL
            # per line, prefixed with `IMG: `). Lets bash callers parse
            # both without needing JSON.
            result = fetch_x_tweet(url)
            if result['text']:
                print(result['text'])
                for img in result['images']:
                    print(f"IMG: {img}", file=sys.stderr)
                sys.exit(0)
            else:
                print("No content found (X)", file=sys.stderr)
                sys.exit(1)
        result = fetch_page(url)
        if result:
            print(result)
            sys.exit(0)
        else:
            print("No content found", file=sys.stderr)
            sys.exit(1)
    except ImportError:
        print("Playwright not installed", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
