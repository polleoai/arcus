"""slide_deck — reveal.js HTML slide decks → clean, depth-aware per-slide text.

reveal.js renders each slide from a ``<section>`` in the *static* server HTML,
but the page does not look like an article: readability-based extractors (the
generic html2md path) either return empty or leak raw HTML entities
(``&middot;`` / ``&amp;`` / ``&#NN;``) and concatenated headings. The slide text
is fully present in the served HTML, so a section-walker recovers it — no
browser needed (proven against provos.org's embedded ironcurtain.dev decks).

Scope: reveal.js specifically (``class="reveal"`` + >= 3 ``<section>``). Other
slide hosts (Google Slides, SlideShare, slides.com) paint to canvas/JS and are
not statically extractable — out of scope; they fall through.

reveal.js nests vertical slides: ``<section><section>…</section></section>``.
Only LEAF sections (no nested ``<section>``) are real slides; the wrapping
parent is a vertical stack. Because of that nesting a flat regex can't reliably
split slides — this uses a depth-aware ``HTMLParser`` leaf-section walk.

Ported into arcus from athena's ``bin/lib/slide_deck.py`` (shipped as a
temporary athena-side fallback in 1.6.1). Single-URL, vault-unaware extraction
is arcus's domain per the athena/arcus split, so it lives here now; athena drops
its copy once a released arcus extracts decks cleanly.

  looks_like_slide_deck(html)        -> bool
  parse_slides(html)                 -> list[str]        (leaf-slide texts, in order)
  parse_deck(html, url=...)          -> Deck | None      (title + slides + markdown)
  extract_slide_deck(html, url=...)  -> str | None       (markdown, or None if not a deck)
  fetch_html(url)                    -> str | None        (static GET, no browser)
"""

from __future__ import annotations

import html as _html
import re
import urllib.request

from arcus.provider_runtime import url_guard
from arcus.provider_runtime.final_markdown import final_markdown
from arcus.provider_runtime.providers._shared.markdown_text import (
    address_text,
    break_field_seps,
    escape_md_text,
)
from dataclasses import dataclass
from html.parser import HTMLParser

from .._shared.html_table import span, table_blocks

_REVEAL_ROOT_RE = re.compile(r'class\s*=\s*["\'][^"\']*\breveal\b', re.IGNORECASE)
_SECTION_OPEN_RE = re.compile(r"<section\b", re.IGNORECASE)
_MIN_SLIDES = 3
_INDENT = "\ue005"          # list indentation (#31), spaces once a slide's text is clean
_LIST_MAX_DEPTH = 10
_LIST_MAX_NUMBER = 999999999


def _list_number(v):
    """An <ol> start / <li> value attribute as a list number, or None."""
    if v is None or not re.fullmatch(r"\s*[+-]?\d{1,12}\s*", v):
        return None
    return min(max(int(v), 0), _LIST_MAX_NUMBER)

_SKIP_TAGS = {"script", "style", "aside"}
_LINEBREAK_END = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6",
                  "ul", "ol", "pre", "blockquote", "tr", "figcaption", "section"}


class _DeckParser(HTMLParser):
    """Collect the text of leaf <section>s (one per real slide), in order."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.slides: list[str] = []
        self._section_depth = 0
        # Per open section: did it contain a nested <section>? (→ not a leaf)
        self._has_child: list[bool] = []
        self._buf: list[str] = []          # text buffer for the innermost section
        self._skip = 0                     # >0 while inside script/style/aside
        # Open tables (#30), innermost last: rows of cells, caption and stray text.
        self._tables: list[dict] = []
        # Open lists (#31), innermost last; `over` counts lists past the depth cap.
        self._lists: list[dict] = []
        self._lists_over = 0
        self._last_li: tuple[list[str], int] | None = None   # the last item marker emitted
        self._resume: str | None = None   # indent for text after a child list

    def _emit(self, s: str) -> tuple[list[str], int]:
        """Text goes to the open table cell, caption or stray text, else the slide.
        Returns where it went (a list item's marker may be rewritten later)."""
        target = self._target()
        target.append(s)
        return target, len(target) - 1

    def _target(self) -> list[str]:
        if not self._tables:
            return self._buf
        t = self._tables[-1]
        if t["cell"] is not None:
            return t["cell"]
        return t["caption"] if t["in_caption"] else t["stray"]

    def _list_tag(self, tag: str, attrs, end: bool) -> bool:
        """List structure (#31): a child list is indented under its parent item
        by the parent marker's width, an <ol> is numbered (start, value and
        reversed honoured). True when the tag was a list part."""
        if tag in ("ul", "ol"):
            if not end:
                if len(self._lists) >= _LIST_MAX_DEPTH:
                    self._lists_over += 1
                    return True
                a = dict(attrs or [])
                ordered = tag == "ol"
                start = _list_number(a.get("start")) if ordered else None
                self._lists.append({"ordered": ordered, "reversed": ordered and "reversed" in a,
                                    "n": 1 if start is None else start, "counted": start is not None,
                                    "width": 0, "items": 0, "marks": []})
                return True
            if self._lists_over:
                self._lists_over -= 1
            elif self._lists:
                lst = self._lists.pop()
                if lst["reversed"] and not lst["counted"]:
                    # Counted down from the number of items, known only now.
                    n = len(lst["marks"])
                    for target, i, value, lead in lst["marks"]:
                        n = value if value is not None else n
                        target[i] = lead + f"{max(n, 0)}. "
                        n -= 1
                # A blank line after a list (#26): text right after it would
                # otherwise be a lazy continuation of its last item. After a
                # child list, text that follows is its parent item's, indented.
                self._emit("\n" if self._lists else "\n\n")
                if self._lists:
                    self._resume = _INDENT * sum(o["width"] for o in self._lists)
            self._last_li = None
            return True
        if tag != "li":
            return False
        if end:
            return True
        self._resume = None
        lst = self._lists[-1] if self._lists else None
        target = self._target()
        # An item holding only a list: the child's first item on the parent's line
        # ("- - a"); a bare "-" on its own line would underline the text above.
        same_line = (lst is not None and lst["items"] == 0 and len(self._lists) > 1
                     and self._last_li is not None and self._last_li[0] is target
                     and self._last_li[1] == len(target) - 1)
        # A new line per item; the first item of a top-level list keeps the
        # blank line it always had before it.
        at_line_start = bool(target) and target[-1].endswith("\n") and (
            len(self._lists) > 1 or (lst is not None and lst["items"] > 0))
        lead = ("" if at_line_start else "\n") + _INDENT * sum(o["width"] for o in self._lists[:-1])
        if same_line:
            lead = ""
        if lst is None or not lst["ordered"]:
            marker = "-"
        else:
            value = _list_number(dict(attrs or []).get("value"))
            if value is not None:
                lst["n"] = value
            marker = f"{max(min(lst['n'], _LIST_MAX_NUMBER), 0)}."
            lst["n"] += -1 if lst["reversed"] else 1
            # A child list can interrupt its parent's text only if it starts at 1
            # (CommonMark); otherwise a blank line goes before it.
            if (not same_line and len(self._lists) > 1 and lst["items"] == 0
                    and (marker != "1." or (lst["reversed"] and not lst["counted"]))):
                lead = "\n" + lead
        target, i = self._emit(lead + marker + " ")
        self._last_li = (target, i)
        if lst is not None:
            lst["items"] += 1
            lst["width"] = len(marker) + 1
            if lst["ordered"]:
                lst["marks"].append((target, i, value, lead))
        return True

    def _close_cell(self, t: dict) -> None:
        if t["cell"] is not None:
            text = "".join(t["cell"])
            t["row"][-1].update(text=text, block=_clean(text))
            t["cell"] = None

    def _close_table(self) -> None:
        t = self._tables.pop()
        self._close_cell(t)
        before = [_clean("".join(t["caption"])), _clean("".join(t["stray"]))]
        rows = t["rows"]
        if t["layout"]:
            md = "\n\n".join(b for b in before + [c["block"] for r in rows for c in r] if b)
        else:
            md = table_blocks(rows, before)
        self._emit("\n\n" + md + "\n\n")

    def _table_tag(self, tag: str, attrs, end: bool) -> bool:
        """Table structure (#30); True when the tag was a table part."""
        if tag == "table":
            if not end:
                if self._tables:
                    self._tables[-1]["layout"] = True
                if len(self._tables) >= 8:
                    self._tables[-1]["depth"] += 1
                    return True
                self._tables.append({"rows": [], "row": None, "cell": None, "caption": [],
                                     "in_caption": False, "stray": [], "layout": False, "depth": 0})
            elif self._tables and self._tables[-1]["depth"]:
                self._tables[-1]["depth"] -= 1
            elif self._tables:
                self._close_table()
            return True
        if not self._tables or tag not in ("tr", "td", "th", "caption", "thead", "tbody", "tfoot"):
            return False
        t = self._tables[-1]
        if tag in ("thead", "tbody", "tfoot"):
            return True
        if tag == "caption":
            self._close_cell(t)
            t["in_caption"] = not end
            return True
        self._close_cell(t)
        if tag == "tr":
            t["row"] = None
            if not end:
                t["row"] = []
                t["rows"].append(t["row"])
            return True
        if end:
            return True
        t["in_caption"] = False
        if t["row"] is None:
            t["row"] = []
            t["rows"].append(t["row"])
        a = dict(attrs or [])
        t["row"].append({"text": "", "block": "", "colspan": span(a.get("colspan")),
                         "rowspan": span(a.get("rowspan"), 1 << 30)})
        t["cell"] = []
        return True

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self._skip += 1
            return
        if tag == "section":
            if self._has_child:
                self._has_child[-1] = True   # parent now has a child → not leaf
            # Starting a new innermost section: flush the parent's buffer (it
            # belongs to a non-leaf and is discarded once a child opens).
            if self._section_depth >= 1:
                self._buf = []
            self._section_depth += 1
            self._has_child.append(False)
            self._buf = []
            return
        if self._skip or self._section_depth == 0:
            return
        if self._table_tag(tag, attrs, False) or self._list_tag(tag, attrs, False):
            return
        if tag == "br":
            self._emit("\n")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
            return
        if tag == "section":
            if self._section_depth == 0:
                return
            while self._tables:
                self._close_table()
            is_leaf = not self._has_child[-1]
            if is_leaf:
                text = _clean("".join(self._buf))
                if text:
                    self.slides.append(text)
            self._has_child.pop()
            self._section_depth -= 1
            self._buf = []
            return
        if self._skip or self._section_depth == 0:
            return
        if self._table_tag(tag, None, True) or self._list_tag(tag, None, True):
            return
        if tag in _LINEBREAK_END:
            self._emit("\n")

    def handle_data(self, data):
        if self._skip or self._section_depth == 0:
            return
        # Already decoded (convert_charrefs); page text stays text (#23).
        data = data.replace(_INDENT, "")
        if data.strip():
            self._last_li = None
            if self._resume is not None:
                self._emit("\n" + self._resume)
                self._resume = None
        self._emit(escape_md_text(data))


def _clean(text: str) -> str:
    """Normalise a slide's accumulated text: trim lines, collapse blank runs.
    The text is already decoded and escaped (handle_data): no second unescape."""
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    out: list[str] = []
    for ln in lines:
        if not ln and (not out or not out[-1]):
            continue
        out.append(ln)
    # List indentation (#31) is a mark until here, so the trims above keep it.
    return break_field_seps("\n".join(out).strip()).replace(_INDENT, " ")  # pieces joined: no "::" (#25)


def looks_like_slide_deck(html_text: str) -> bool:
    """True when `html_text` is a reveal.js deck worth section-walking."""
    if not html_text:
        return False
    if not _REVEAL_ROOT_RE.search(html_text):
        return False
    return len(_SECTION_OPEN_RE.findall(html_text)) >= _MIN_SLIDES


def deck_title(html_text: str) -> str:
    """Return the page <title> (whitespace-collapsed, decoded once, escaped as
    markdown text) or ""."""
    t = _title_text(html_text or "")
    if t is None:
        return ""
    return escape_md_text(_html.unescape(re.sub(r"\s+", " ", t)).strip())


def _title_text(html_text: str) -> str | None:
    """The first <title …>…</title> text, found with str.find (linear): a
    lazy .*? regex rescanned the page from every unclosed <title>."""
    low = html_text.lower()
    i = low.find("<title")
    while i != -1:
        nxt = low[i + 6:i + 7]
        if not (nxt.isalnum() or nxt == "_"):  # the \b after "title"
            gt = low.find(">", i + 6)
            if gt == -1:
                return None
            end = low.find("</title>", gt + 1)
            return None if end == -1 else html_text[gt + 1:end]
        i = low.find("<title", i + 6)
    return None


def parse_slides(html_text: str) -> list[str]:
    """Return the cleaned text of each LEAF slide, in document order.

    Empty list when `html_text` is not a reveal.js deck, or when the depth-aware
    walk recovers fewer than `_MIN_SLIDES` real slides.
    """
    if not looks_like_slide_deck(html_text):
        return []
    parser = _DeckParser()
    try:
        parser.feed(html_text)
    except Exception:
        return []
    slides = [s for s in parser.slides if s]
    return slides if len(slides) >= _MIN_SLIDES else []


@dataclass(frozen=True)
class Deck:
    """A parsed reveal.js deck: title, per-slide leaf texts, and rendered md."""

    title: str
    slides: list[str]
    markdown: str


def parse_deck(html_text: str, url: str = "") -> Deck | None:
    """Return a `Deck` (title + leaf slides + markdown) or None if not a deck."""
    slides = parse_slides(html_text)
    if not slides:
        return None
    title = deck_title(html_text)
    return Deck(title=title, slides=slides, markdown=_render_markdown(title, slides, url))


def _render_markdown(title: str, slides: list[str], url: str) -> str:
    """Render leaf slides as `# title` + `> Slide deck …` + `## Slide N` blocks.

    Output shape (kept identical to athena's slide_deck so downstream markdown
    consumers see no change across the athena→arcus handoff)::

        # <deck title>

        > Slide deck · N slides · <url>

        ## Slide 1
        …text…
    """
    parts: list[str] = []
    if title:
        parts.append(f"# {title}")
    meta = f"> Slide deck · {len(slides)} slides"
    if url:
        meta += f" · {address_text(url)}"  # the caller's, but it may come from anywhere
    parts.append(meta)
    for i, slide in enumerate(slides, 1):
        parts.append(f"## Slide {i}\n\n{slide}")
    return "\n\n".join(parts).strip()


def extract_slide_deck(html_text: str, url: str = "") -> str | None:
    """Return a markdown rendering of a reveal.js deck, or None if not a deck."""
    deck = parse_deck(html_text, url)
    return final_markdown(deck.markdown) if deck else None


def fetch_html(url: str, timeout: int = 15) -> str | None:
    """Lightweight GET of `url` returning decoded HTML, or None on any failure.

    Deliberately NOT a browser: reveal.js slide text lives in the static
    server-rendered ``<section>``s (proven against provos.org), so urllib is
    enough and avoids a Playwright spin-up. Soft-fails on every error class so
    deck recovery can never break the surrounding extraction.
    """
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0 Safari/537.36"
                )
            },
        )
        with url_guard.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "html" not in ctype and ctype:
                return None
            raw = resp.read(5_000_000)  # 5 MB cap — deck HTML is a single page
        charset = "utf-8"
        m = re.search(r"charset=([\w-]+)", ctype)
        if m:
            charset = m.group(1)
        return raw.decode(charset, errors="replace")
    except url_guard.UrlRefusedError:
        raise  # a refusal is never a soft failure
    except Exception:
        return None
