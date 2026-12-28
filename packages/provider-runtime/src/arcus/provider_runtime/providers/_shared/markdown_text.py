"""Page text -> markdown text that shows exactly that text (#23).

Text taken from a page (or a post, or a slide) must never become markup in the
note: "<img src=...>" or "![x](url)" shown as text on the page must not turn
into a live tag, embed, link or [[wikilink]] that Obsidian renders, and
fetches, when the note is opened. Mirrors escapeText in html2md.mjs.
"""

from __future__ import annotations

import re

_ENTITY_START = re.compile(r"&(?=#?[A-Za-z0-9]+;)")
# Every visible ASCII sign but the colon and what can be gone when a note is drawn: a
# prime (in a formula), a quote's ">", a backtick, an escape's backslash. See
# final_markdown, which puts an invisible character into a gap: what stands between
# the last such sign and a colon, a "%" (what follows one is a comment for a formula)
# or the end of a line. A gap can be empty. It is read once, for the time that takes.
STAYS = r"!-&(-9;-=?-\[\]-_a-~"
GAP = re.compile(rf"(?<![^{STAYS}:])(?:[^{STAYS}:\n]*+\n[^{STAYS}:]*+|[^{STAYS}:]*+(?=[:%]))")
_GAP_MARK = re.compile("(?<=['\u2019])\u200b")
# Also what the last step (final_markdown) puts into such text: "\\$", "\\%" and an
# invisible character before a "=" or a ":", between two colons or "$", between a
# colon and a "%%", behind the backslash of a TeX command, and behind a backtick or "<".
_UNESCAPE = re.compile(r"\\([\\\[\]`~:$%])|\u200b(?==|\\*:)|(?<=\$)\u200b(?=\\*\$)|(?<=\\)\u200b(?=[A-Za-z])|(?<=[`<])\u200b|&(?:(lt);\u200b|(lt|gt|amp);)")
# A ":" that a second ":" follows: Dataview's inline field separator (#25).
_FIELD_SEP = re.compile(r":(?=:)")
# A line that would open a fenced block (see escape_md_text).
_FENCE_LINE = re.compile(r"^((?:[ \t>]|[-*+][ \t]|\d++[.)][ \t])*)(`{3,}|~{3,})", re.M)
_UNESCAPED = {"lt": "<", "gt": ">", "amp": "&"}

ZERO_WIDTH_SPACE = chr(0x200B)
# "<%" as arcus writes it: Templater runs "<% ... %>" anywhere in a note, code
# and frontmatter included. In text its "<" is "&lt;" besides, so that a tool
# that undoes one of the two (unescapes, or drops invisible characters) doesn't
# bring it back.
TEMPLATER = "<" + ZERO_WIDTH_SPACE + "%"
# However the two signs are written, whatever invisible stands between them, and
# with emphasis or a backtick there, which a rendered note doesn't show.
_TEMPLATER_OPEN = re.compile(
    "(<|&(?:lt|#0*60|#x0*3c);?)[\u00ad\u034f\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufe00-\ufe0f\ufeff]*+"
    r"(?=[\\*_~=`\[\]]*+(?:%|&(?:percnt|#0*37|#x0*25);?))", re.I)


def break_templater(md: str) -> str:
    """md with a zero-width space in every "<%", also one that only renders as
    such ("&lt;%", "<&#37;", "\\<%"). Text that shows an entity stays ("&amp;lt;%")."""
    return _TEMPLATER_OPEN.sub(r"\1" + ZERO_WIDTH_SPACE, md) if "%" in md or "&" in md else md


def escape_md_text(s: str) -> str:
    """Decoded text -> markdown showing that text.

    Escapes "\\" first (so no text backslash can undo an escape), "`" (no code
    spans, so no Dataview inline queries, and no backtick fences), "&" where it
    would start an entity, "<" (no tags, autolinks, HTML blocks or Templater
    "<% %>"), and "[" / "]" (no links, embeds, reference links or wikilinks).
    ">" stays: without "<" it starts no markup (at most a quote at the start
    of a line). "~" too, so no tilde fence can form even when escaped pieces
    are joined later (parser data chunks, tweet items). A line that would
    still open a fence gets its run escaped as a second line of defence.
    Last, every "::" becomes ":\\:" (renders "::"): Dataview reads "[k:: v]",
    "(k:: v)" and "k:: v" from the raw text, escapes or not (#25). It reads the
    drawn note too, where this is "::" again: the last step (final_markdown)
    puts an invisible character there instead.
    """
    s = s.replace("\\", "\\\\").replace("`", "\\`").replace("~", "\\~")
    s = _ENTITY_START.sub("&amp;", s)
    s = s.replace("<", "&lt;").replace("[", "\\[").replace("]", "\\]")
    s = _FENCE_LINE.sub(r"\1\\\2", s)
    return break_templater(_FIELD_SEP.sub(r":\\", s))


def break_field_seps(md: str) -> str:
    """Finished markdown text (no code) with every "::" written ":\\:" (#25).

    For text built from separately escaped pieces: a ":" ending one piece and
    a ":" starting the next meet only once joined.
    """
    return _FIELD_SEP.sub(r":\\", md)


def unescape_md_text(s: str) -> str:
    """Undo escape_md_text, for plain-text uses such as a metadata title, on text
    that has been through the last step or not."""
    def gap(m: re.Match) -> str:
        behind_colon = m.string[m.start() - 1:m.start()] == ":" and m.group()[:1] == ZERO_WIDTH_SPACE
        return _GAP_MARK.sub("", m.group()[behind_colon:])

    return _UNESCAPE.sub(lambda m: m.group(1) or _UNESCAPED.get(m.group(2) or m.group(3), ""), GAP.sub(gap, s))


# What an address may not keep, in a link target and as text: whitespace and
# controls, "<", ">", a backtick, a backslash that would escape what follows it
# (a link's ")" too), and the first of two "[". As markdownUrl in html2md.mjs.
_URL_UNSAFE = (r"[\s\x00-\x1f\x7f<>`{}]"
               r"|\\(?=[!-/:-@\[-`{{-~\s\x00-\x1f\x7f]|\Z)|\[(?=\[)")
_TARGET_UNSAFE = re.compile(_URL_UNSAFE.format("()"))
_ADDRESS_UNSAFE = re.compile(_URL_UNSAFE.format(""))


def _encode_url(u: str, unsafe: re.Pattern[str]) -> str:
    u = unsafe.sub(lambda m: "%%%02X" % ord(m.group(0)), u)
    return re.sub(r"(?<=:):", "%3A", u)  # no "::" field separator (#25)


def markdown_url(u: str | None) -> str | None:
    """An http(s) URL made safe inside a markdown link target, or None."""
    if not u or not re.match(r"https?://[^\s/?#]", u, re.I):
        return None
    return _encode_url(u, _TARGET_UNSAFE)


def address_text(u: str) -> str:
    """An address shown as text in a note: as given, except for characters
    that would end it or become markup, which are percent-encoded."""
    return _encode_url(u, _ADDRESS_UNSAFE)


# ── whole documents (#24) ────────────────────────────────────────────────────

def _is_figure_token(line: str) -> bool:
    # arcus's own figure markers (random per process, so a document can't forge
    # one): kept as they are for place_figures to replace with an embed.
    from arcus.provider_runtime.providers._shared import figures
    return bool(figures._TOKEN_RE.match(line)) or line.strip() == figures.PLACEHOLDER


def to_markdown_text(text: str) -> str:
    """Plain text from a captured source -> markdown that shows that text.

    Every line is escaped (escape_md_text) except arcus's figure-token lines.
    Line structure is kept, so a converter's own headings, lists and tables
    (#, -, |, **) still read as such; anything else that would be markup
    (tags, links, embeds, wikilinks, code, fences, inline queries, Templater)
    is text.
    """
    return "\n".join(ln if _is_figure_token(ln) else escape_md_text(ln) for ln in text.split("\n"))


# pandoc doesn't escape in a formula: there a backslash is the source's own.
_PANDOC_ESCAPE = re.compile(r"\\([!-/:-@\[-`{-~])|(\$\$(?:\\.|[^\\$])++\$\$|\$(?:\\.|[^\\$])++\$)", re.S)
_HTML_BREAK = re.compile(r"<br\s*/?>", re.I)
_DOCLING_ENTITY = re.compile(r"&(amp|lt|gt);")


def decode_tool_markdown(text: str, tool: str) -> str:
    """Undo a converter's own escaping, so its output is decoded exactly once.

    pandoc backslash-escapes markdown punctuation in text; docling escapes
    underscores and HTML (&lt; &gt; &amp;); pymupdf4llm writes in-cell line
    breaks as <br>. Other tiers (pdftotext, python-docx/pptx/openpyxl, zipfile,
    OCR, captions, transcripts) emit plain text.
    """
    if tool == "pandoc":
        return _PANDOC_ESCAPE.sub(lambda m: m.group(1) or m.group(2), text)
    if tool == "docling":
        text = text.replace("\\_", "_")
        return _DOCLING_ENTITY.sub(lambda m: _UNESCAPED[m.group(1)], text)
    if tool == "pymupdf4llm":
        return _HTML_BREAK.sub(" ", text)
    return text


def tool_output_to_markdown(text: str, tool: str) -> str:
    """A non-markdown source's converted text -> the note's markdown (policy 2)."""
    return to_markdown_text(decode_tool_markdown(text, tool))


# ── markdown sources (#24, policy 3 and 4) ───────────────────────────────────

# Fence info strings kept on a code block from a captured .md: plain languages
# only. Anything else (dataview, dataviewjs, js-engine, query, tasks, button,
# run-js, ...) may be code an Obsidian plugin runs, so the block keeps no info.
# Never add "hypermd" or "text/x-hypermd", Obsidian's own editor mode: inline code
# in such a block is live in Live Preview. Nor "pug" or "gfm", which can hold one.
# Nor "mermaid": "#60;" is a "<" in its labels. Nor "query" or "tasks", which run.
SAFE_FENCE_LANGS = frozenset("""
bash c c# c++ clojure cmake console cpp cs csharp css csv dart diff dockerfile elixir erb erlang
go graphql groovy haskell hcl html ini java javascript js json json5 jsonc jsx julia kotlin latex
less lua makefile markdown md nginx objc ocaml perl php plaintext powershell proto ps1 python py
r rb ruby rust sass scala scss sh shell sql svelte swift tex text toml ts tsx txt typescript vue
xml yaml yml zsh
""".split())
_COLUMN0_FENCE = re.compile(r"^(`{3,}|~{3,})(.*)$")
_UNESC = r"(?<!\\)((?:\\\\)*)"
_ESCAPED_LT = re.compile(_UNESC + r"\\<")
_PAIR = re.compile(r"([\[\]])(?=[\[\]])")
# \s*+ is possessive: it can't give a space back to let the lookahead fail.
_LINK_TARGET = re.compile(_UNESC + r"\](?=\(\s*+(?!https?://))", re.I)
_REF_DEF = re.compile(_UNESC + r"\](?=:\s*+(?!https?://))", re.I)
# \s (Unicode) covers line endings, NBSP and the other spaces Dataview trims.
# Also U+FEFF: JavaScript's trim() (Dataview) strips it, Python's \s doesn't.
# A backtick run is tried once, from its first backtick or right after an
# escaped one (whose span the rest of the run opens), with a possessive run:
# a run with no "=" after it was otherwise rescanned from every backtick.
_INLINE_QUERY = re.compile(_UNESC + r"((?:\\`|(?<!`))`++)(?=[\s" + chr(0xFEFF) + r"]*+\$?=)")
# A line-leading backtick run with a backtick later on the line (#28): no
# fence by CommonMark (a backtick fence's info string can't hold a backtick),
# but an inline code span. Lines that could open a fence are _FENCE_LINE.
_LINE_LEADING_SPAN = re.compile(
    r"^((?:[ \t>]|[-*+][ \t]|\d++[.)][ \t])*)(`{3,}(?=[^\n]*`))", re.M)
# A backtick run (with the backslashes before it) or a blank line, which ends
# a paragraph and so any code span (#26).
# The lookbehind starts a match only at the first backslash of a run: without
# it a run of backslashes with no backtick was rescanned from each one.
_SPAN_TOKEN = re.compile(r"(?<!\\)(\\*)(`+)|\n[ \t]*\n")
# In a code span, where escapes are not read: "[[", "]]", "][", "[]", a
# non-http "](" / "]:", and "::" each get a zero-width space between the two.
_CODE_PAIR = re.compile(r"[\[\]](?=[\[\]])|\](?=[(:]\s*+(?!https?://))|:(?=:)", re.I)


def _code_spans(text: str) -> list[tuple[int, int]]:
    """Inline code spans in prose, as CommonMark finds them (#26).

    A backtick run opens a span that the next run of the same length in the
    same paragraph closes; with no such run it is literal text. A run after
    an odd number of backslashes has its first backtick escaped. Inside a span
    backslashes are literal, so any run of the right length closes it.
    Linear: each run is queued once per length and popped once.
    """
    from collections import defaultdict, deque

    spans: list[tuple[int, int]] = []
    runs: list[tuple[int, int, bool]] = []

    def close_paragraph() -> None:
        by_len: dict[int, deque[int]] = defaultdict(deque)
        for idx, (_, k, _esc) in enumerate(runs):
            by_len[k].append(idx)
        cursor = 0
        for idx, (s, k, esc) in enumerate(runs):
            start, size = (s + 1, k - 1) if esc else (s, k)
            if size == 0 or start < cursor:
                continue
            q = by_len[size]
            while q and q[0] <= idx:
                q.popleft()
            if q:
                end = runs[q.popleft()][0] + size
                spans.append((start, end))
                cursor = end
        runs.clear()

    for m in _SPAN_TOKEN.finditer(text):
        if m.group(2) is None:
            close_paragraph()
        else:
            runs.append((m.start(2), len(m.group(2)), len(m.group(1)) % 2 == 1))
    close_paragraph()
    return spans


def _sanitize_inline(text: str) -> str:
    # Wikilinks/embeds, non-http links and Dataview fields (see _sanitize_prose):
    # a backslash escape outside code spans, a zero-width space inside them,
    # where an escape would show as a stray "\" (#26).
    out, pos = [], 0
    for start, end in _code_spans(text):
        out.append(_sanitize_text(text[pos:start]))
        out.append(_CODE_PAIR.sub(lambda m: m.group(0) + ZERO_WIDTH_SPACE, text[start:end]))
        pos = end
    out.append(_sanitize_text(text[pos:]))
    return "".join(out)


def _sanitize_text(text: str) -> str:
    # No [[ or ]] left anywhere in the raw text: no wikilink or embed.
    text = _PAIR.sub(r"\1\\", text)
    # Links, images and reference definitions only to http(s): any other
    # target (file:, obsidian:, javascript:, relative paths, ...) has its "]"
    # escaped, so it is no link at all.
    text = _LINK_TARGET.sub(r"\1\\]", text)
    text = _REF_DEF.sub(r"\1\\]", text)
    # No Dataview inline field (#25): Dataview reads "::" in every paragraph,
    # heading and list line, inline code included, and by its source in fenced
    # code blocks too: the last step sees to those, and to what this one leaves
    # in the drawn note (final_markdown). ":\\:" renders as "::" (in a link target, as ":").
    return _FIELD_SEP.sub(r":\\", text)


def _sanitize_prose(text: str) -> str:
    # No raw HTML, autolinks or Templater: "\<" is a literal "<", so both
    # become "&lt;" (Templater ignores markdown escapes).
    text = _ESCAPED_LT.sub(r"\1&lt;", text).replace("<", "&lt;")
    # Inline code starting with "=" / "$=" is a Dataview query.
    text = _INLINE_QUERY.sub(lambda m: m.group(1) + m.group(2) + ZERO_WIDTH_SPACE, text)
    # A fence that doesn't open at column 0 (inside a quote or list item, or
    # indented) is not kept as code: it becomes text. (Before code spans are
    # found: its escaped run opens none.) A line-leading backtick run with a
    # backtick later on the line is an inline code span, not a fence: a
    # zero-width space in front keeps it code and leaves the line starting
    # with no fence for any parser; a backslash would show the span as text (#28).
    text = _LINE_LEADING_SPAN.sub(lambda m: m.group(1) + ZERO_WIDTH_SPACE + m.group(2), text)
    text = _FENCE_LINE.sub(r"\1\\\2", text)
    return break_templater(_sanitize_inline(text))


def _frontmatter_to_block(md: str) -> str:
    # The source's own YAML frontmatter is content now (the note has its
    # own): shown as a yaml code block.
    if not md.startswith("---\n"):
        return md
    end = md.find("\n---", 4)
    if end == -1 or md[end + 4:end + 5] not in ("", "\n"):
        return md
    return "```yaml\n" + md[4:end + 1] + "```" + md[end + 4:]


def sanitize_markdown(md: str) -> str:
    """A captured markdown source -> markdown that keeps its structure but can't
    run or pull in anything (policy 3 and 4).

    A fenced block is kept verbatim only when it opens and closes at column 0,
    where no container can end it early; its info string is kept only for a
    plain language, and "<%" in it gets a zero-width space (TEMPLATER).
    Everything else is prose (_sanitize_prose). Indented code is prose too,
    and so is inline code for "<": a "<" in it shows as "&lt;", the accepted
    cost of not guessing code spans the way a renderer might not. In inline
    code spans (found as CommonMark finds them) "::", "[[" / "]]" and a
    non-http "](" get a zero-width space rather than a backslash, which a span
    would show (#26); either one breaks the markup, so a span guessed wrong is
    still safe.
    """
    lines = _frontmatter_to_block(md.replace("\r\n", "\n")).split("\n")
    out: list[str] = []
    prose: list[str] = []

    def flush() -> None:
        if prose:
            out.append(_sanitize_prose("\n".join(prose)))
            prose.clear()

    i, n = 0, len(lines)
    while i < n:
        m = _COLUMN0_FENCE.match(lines[i])
        if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
            flush()
            run, info = m.group(1), m.group(2).strip()
            lang = info.split()[0].lower() if info else ""
            out.append(run + (lang if lang in SAFE_FENCE_LANGS else ""))
            close = re.compile(r"^ {0,3}" + re.escape(run[0]) + "{" + str(len(run)) + r",}[ \t]*$")
            i += 1
            while i < n and not close.match(lines[i]):
                out.append(lines[i].replace("<%", TEMPLATER))
                i += 1
            if i < n:
                out.append(lines[i])
                i += 1
            continue
        prose.append(lines[i])
        i += 1
    flush()
    return "\n".join(out)
