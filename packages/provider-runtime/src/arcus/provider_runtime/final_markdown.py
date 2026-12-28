"""The last step on every captured text: finished markdown in, inert markdown out.

Each provider already escapes its source's text. Later steps then remove, join
or replace characters (page chrome, placeholders, line ends), and whatever they
take out can put a dangerous sequence back together. So :func:`final_markdown`
runs last, on the finished text: ``ExtractionResult`` (text and segments),
``fetch_page``, ``fetch_x_tweet`` and the writer all call it, and nothing
changes the text afterwards.

- Everywhere: no "<%" (Templater runs it anywhere in a file), nor any spelling
  that renders as one (Templater goes over the rendered note too): a zero-width
  space goes between the two signs (break_templater). Text has "&lt;" as well,
  so that dropping the invisible character alone doesn't bring it back.
- No formula from a source is drawn: every "$" in text is escaped, and shows as
  "$"; and should a reader find one in spite of that, or in code, nothing in it
  works (:func:`_break_formulas`). A formula is a program, with macros. Obsidian runs it in MathJax before
  Dataview reads the drawn note, and what it writes there, in attributes and in
  error messages, can hold signs that stand nowhere in the source.
- Nothing from a source is trusted because of where it stands. What can start
  something is made inert in every line, also in code (:func:`_everywhere`,
  :func:`_in_fence`); how the blocks and lists are read below only decides how a
  note looks. The price: a zero-width space in some code samples (a tag, "![",
  "$=", "`=", a line that begins with "=", an indented one that begins with an
  address and a "=", a "=" in or below "[name]: address", one behind four columns
  of blank; and between two "$" of a paragraph, where a formula could be, a
  command like "\\n" and a colon behind a blank, see _DOUBLE).
- A line of fenced code gets the same rule for "=" as any other, since Obsidian
  can lose a fence that arcus sees. Fenced code is otherwise kept exactly. The
  blocks are read as CommonMark does, and nothing in front of one stays open that
  a reader (Obsidian above all) carries on into it. arcus writes a fence on a
  line of its own, at the margin or in a list item. Any other line that looks
  like one is escaped, except in a whole block that is code by its indentation
  too: that is treated like inline code.
- Inline code isn't trusted to be code: Obsidian ends it where an earlier "*",
  "$", "==" or "[" finds its partner inside. Whatever would be live there gets
  a zero-width space, always: a tag, "[[", "![", "::", "%%", "$$", a link that
  doesn't go to http(s); and a "=" or "$=" behind a backtick (Dataview).
- The rest: no "<" (arcus writes no HTML of its own, so there is no tag to
  allow), no "[[", and links and images only to http(s) or to a figure arcus
  saved beside the note.
- Everywhere, in code too: no two colons side by side (:func:`_break_colons`).
  Dataview reads "[key:: value]" also from the drawn note, where every escape
  is gone, and draws the value as Markdown: everything above would act there.

The frontmatter's values get the same treatment as inline code
(:func:`inert_value`): a table draws them as Markdown.

Text that is inert already comes back unchanged, so a second run changes
nothing; a text that was changed is read twice for that, a few three times. The
time grows about with the text's length, a little faster for long runs of
backticks and deeply indented fences.
"""

from __future__ import annotations

import re

from .providers._shared.markdown_text import (
    GAP,
    SAFE_FENCE_LANGS,
    STAYS,
    ZERO_WIDTH_SPACE,
    _code_spans,
    break_templater,
)

__all__ = ["final_markdown", "inert_value"]

MAX_OPEN = 100      # lists and quotes inside each other; what is deeper is read as text

# White space, for a character class; a line's end is none of it. _ANY is what
# some reader or Python takes for it: for all that is skipped in front of a sign
# or an address, since more skipped is more broken. _BLANK is JavaScript's, for
# where Live Preview stops or counts. In front of an address that is left alone
# only a space and a tab may stand. Where readers disagree whether a character is
# blank, the result has to be inert for both.
_BLANK = r" \t\x0b\x0c\r\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
_ANY = _BLANK + r"\x1c-\x1f\x85"

# A text that begins with a line "---" would begin with a note's properties, should
# someone write it into a file as it is: Obsidian looks for the next "---" also
# inside a code block, and reads what stands behind that one as a new line. "***"
# draws the same line. Blank lines count too, since a caller may cut them off.
_PROPERTIES = re.compile(rf"([\r\n{_ANY}]*+)---(?=[{_ANY}]*?(?:[\r\n]|\Z))")

# What may stand before a line's own text: list and quote markers, a checkbox,
# the name of a footnote or a callout; white space of any kind (Live Preview).
# For Obsidian a list's number has any length (nine digits at most in CommonMark),
# and a checkbox any one character in it, also a "]".
# Here more is safe: a "=" or a fence is broken behind whatever is skipped. In
# _BRACKET, the one other place that skips checkboxes and names, less is.
_MARKERS = rf"(?:[>{_ANY}]|(?:[-*+]|\d++[.)]|\[(?:\]|[^\]\n]*+)\][-+]?)[{_ANY}]|\[[^\]\n]*+\]:)*+"
_FENCE = re.compile(r"(`{3,}|~{3,})(.*)", re.S)
_FENCE_LIKE = re.compile("(" + _MARKERS + r")(`{3,}|~{3,})(.*)", re.S)
_HEADING = re.compile(r"#{1,6}(?: |$)")
_UNDERLINE = re.compile(r"(?:=+|-+) *$")
_BULLET = re.compile(r"[-*+](?= |$)")
_NUMBER = re.compile(r"([0-9]{1,9})[.)](?= |$)")
# A table's second line, taken as widely as any reader might.
_TABLE_RULE = re.compile(r"(?=[ \t|:]*-)[ \t|:-]++$")
# A paragraph that starts with "[" and isn't one of these, a link to http(s),
# is taken for a link definition ("[name]: address"; the name may span lines).
_LINK = re.compile(r"\[(?:\\(?:[^\]]|\](?![(:]))|`++[^`]*+`++|[^\[\]\\`])*+\]\(https?://", re.I)

_ESCAPED_LT = re.compile(r"(?<!\\)((?:\\\\)*)\\<")
_WIKILINK = re.compile(r"(?<!\\)((?:\\\\)*)\[(?=\[)")
# Two colons, however each is spelled, are Dataview's "::", in the note as it is
# written or as it is drawn: there a backslash, an entity's spelling and an Obsidian
# comment ("%%...%%") between them are gone. Nothing else is: tags stay in what
# Dataview reads. In an address the second colon is written "%3A". In a title or an
# alt text a backslash goes first, then an entity is read: "\&colon\;" is one.
_COLON = r"(?::|&(?:colon\\?;|\\?#(?:0*+58|x0*+3a)(?:\\?;)?))"
_COLONS = re.compile(rf"{_COLON}(?=\\?{_COLON}|\\?%%)", re.I)
_ESCAPED_COLON = re.compile(r":\\(?=:)")
_COLONS_IN_ADDRESS = re.compile(rf"({_COLON})\\?{_COLON}", re.I)
_TO_ADDRESS = re.compile(r"(?<=\]\()[ \t\n]*+https?://(?:[^\s<>()]|\([^\s<>()]*+\))*+|(?<=\]:)[ \t\n]*+https?://[^\s<>]*+", re.I)
# Behind a "]": no link to http(s), nor to what place_figures writes,
# "<slug>.figures/figure-01-p3.png".
# Only a space, a tab and a line's end are skipped there: what else Python takes
# for white space (U+0085, U+001C to U+001F) is part of the address for a reader.
_FOREIGN = (r"(?=\([ \t\n]*+(?!https?://|[^\s()<>\[\]\\/%:]{1,255}\.figures/figure-\d{1,9}(?:-p\d{1,9})?\.png\))"
            r"|:[ \t\n]*+(?!https?://))")
_TARGET = re.compile(r"(?<!\\)((?:\\\\)*)\]" + _FOREIGN, re.I)
# In inline code: a sign, before what makes it dangerous.
_IN_CODE = re.compile(r"<(?=[A-Za-z/!?])|[\[!](?=\[)|%(?=%)|\$(?=\$)|\]" + _FOREIGN, re.I)
# What can start something, wherever it stands.
# Dataview takes a piece that starts with "=" or "$=" for a query. "$=" runs
# JavaScript, and Obsidian cuts a line into pieces at more places than can be
# listed, so it is broken wherever it stands (_break_equals). A plain "=" is in
# too much honest code for that: it is broken where a piece can begin. That is
# at the start of a line (but for a heading's underline, "==" or longer) ...
_BEGINS_QUERY = re.compile(r"^" + _MARKERS + rf"(?:#{{1,6}}[{_ANY}]++)?+(?==)(?!={{2,}}+[{_BLANK}]*+$)", re.M)
# ... and behind four columns of white space (a tab may be that many), wherever
# they stand in the line: Dataview runs a whole code block that begins with a "=",
# and Obsidian begins a line anew at more places than can be listed (behind the
# "%%" that ends a comment, say). In a fence too, though honest code is aligned
# like that, for two reasons. Obsidian may take the fence's lines for text. And
# Dataview reads fields from code blocks too: a dashboard draws the value of
# k:: "    =x" as a text of its own, which is such a block then. No code block needs
# less in front of its "=" than a tab or four columns ...
_BEHIND_COLUMNS = re.compile(rf"(?<![{_BLANK}])(?=[{_BLANK}]{{0,3}}\t|[{_BLANK}]{{4}})[{_BLANK}]++(?==)(?!={{2,}}+[{_BLANK}]*+$)", re.M)
# ... and in a line four columns in. Live Preview reads such a line as code by
# its indentation, whatever block it is in for others. That code goes on behind
# maths at its start, and is cut once more: behind a sign or an address that
# stands first there. None of these has white space in it, so such a "=" stands
# in or right behind the line's first word, or a word that a "$" is in, and that
# word has one of the characters without which nothing is cut (_break_deep).
# A tab counts as 4 columns. The rest behind the "$$" that ends maths from an
# earlier line, and behind more maths right there, is read like a line of its own.
# So is a field's quoted value, should an editor ever show one by itself.
_DEEP = re.compile(rf"(?:^|(?<=[$\"]))(?=[{_BLANK}]{{0,3}}\t|[{_BLANK}]{{4}})")
_DEEP_LINE = re.compile(_DEEP.pattern, re.M)
_EMPTY = re.compile(rf"[{_BLANK}]*+\Z")
_WORDS = re.compile(rf"(?<![{_BLANK}])[{_BLANK}]*+([^{_BLANK}]++)")
_SPLITS_IN = re.compile(r"(?<=%%)=|(?<=\\)=|(?<=\^\[)=|(?<=\[\^)=|(?<=\[\[)=")
_SPLITS_BEHIND = re.compile(r".@|[:/]|www|(?:%%|\\|\^\[|\[\^|\[\[)\Z", re.I)
# A definition ("[name]: address") is cut at more places than can be listed: its
# name is read like a line of its own; and while backticks from an earlier line
# stay open, a piece begins behind the address, wherever a reader ends it, and
# behind the title, which any sign may end. Address and title may stand in the
# lines below, up to a blank one. So from a line that may be one to the next
# blank line every "=" is broken, but in an http(s) address. In there one behind
# a sign is written another way, sign or "=" (an invisible character would lead
# to another page); but not in the address right behind the name, as far as Live
# Preview takes it for one (_break_near).
_DEFINITION = re.compile(rf"(?:[>{_BLANK}]|(?:[-*+]|\d++[.)])[{_BLANK}])*+\[(?:[^\]\\]|\\.|\](?!:))*+\]:")
_OWN_ADDRESS = re.compile(rf"[>{_BLANK}]*+\[(?:[^\]\\]|\\.)*+\]:[{_BLANK}]*+"
                          rf"(https?://(?:[^{_BLANK}()<>]|\([^{_BLANK}()<>]*+\))*+)", re.I)
_ADDRESS_OR_EQUALS = re.compile(rf"(https?://[^{_BLANK}<>]*+)|(?<!\u200b)=", re.I)
_BEHIND_SIGN = re.compile(r"\\?([!%*:\[\\\]^_|~])=|(?<=[\"#'()=])=")
# ... but for these two: with a backtick open from above, the emphasis that began in
# the name ends there.
_ENDS_EMPHASIS = re.compile(r"\\?([*_])=")
_AFTER_MAIL = re.compile(r"(?<=.)@[\w.\[\]-]++(?==)")
# In an address a "$" is written another way: a backslash or an invisible character
# there would lead to another page. In a link's own address every "$". In one that
# stands in text, not behind a bracket, a quote, a "*", a "|" or a backslash, which
# may have ended it. A "%" before it is written "%25", the two would be "%%24" else.
_ADDRESS = re.compile(r"https?://[^\s<>]*+", re.I)
_DOLLAR = re.compile(r"(?<=[\w&?/=.,~+;:!@#^%-])\$++")
_BEFORE_DOLLAR = re.compile(r"(?<!%)%++(?=\$)")
_OPEN_DOLLAR = re.compile(r"(?<!\\)((?:\\\\)*+)\$")
# The escape alone isn't trusted: Obsidian heeds no backslash inside of a link in a
# footnote, finds a "$" again in the rest of a link that is cut, and shows a list item
# by itself without the first letters of its lines. In code and in properties there is
# none, it would show. So between any two "$" of a paragraph, whatever they stand in
# and whether escaped or not, no formula may work. Only a line of nothing
# but spaces ends a paragraph: one with a tab doesn't, and one with a ">" is no quote's
# behind four spaces. "$$" is taken apart: with it, a formula goes on to the note's end,
# partner or not. No command works; and no two colons come
# together: MathJax writes a formula's source into the note once more, without its
# blanks (of any kind), its comments, and without a sign that carries a prime
# ("x{k:b':z}" gives "{k::z}"). Whatever it leaves out, right before the second colon
# stands a blank or a prime then (asked of some 500,000 formulas). So the character
# stands there, where no prime can take it away; behind the first colon one could
# ("{:\u200b':}"). Not in "| :---", a table's line: nothing takes the "|" away. What
# a reader takes away counts as a blank too: a quote's ">" at a line's beginning, a
# backtick, a backslash (the mark goes before it, "\\:" is an escape). So STAYS is
# every visible sign but these, the prime and the colon itself. A list item shown by
# itself can lose its lines' first letters, the mark with them, and whole lines. So
# one more stands behind a colon or a prime that is the last of its line that stays,
# or the last before a comment, if there is a colon anywhere below: see GAP.
_DOUBLE = re.compile(r"\$(?=\\*+\$)")
_PARAGRAPHS = re.compile(r"(\n *+\n)")
_COMMAND = re.compile(r"\\(?=[A-Za-z])")
_LOOSE_COLON = re.compile(rf"(?<![{STAYS}\\\u200b])(?<!\|[ \t])(?<!\|[ \t]{{2}})(?<!\|[ \t]{{3}})(\\*+:)")
_PRIME = re.compile("(['\u2019])(?!\u200b)")
# A second layer, since no formula from a source is drawn. Obsidian 1.15.1's MathJax
# (4.1.3) makes a link of the first, to file: too; the second can hold one, and the
# others write a sign by its number, so also a "<" right before a "%". Behind another
# backslash they are none: a page's text, a path. "\U" takes its number in braces, or
# one sign: with a letter or a digit behind it, it writes no "<".
_MACRO = re.compile(r"\\(?=href(?![A-Za-z]))|(?<!\\)(?:\\\\)*+\\(?=(?:mmlToken|unicode|char)(?![A-Za-z])|U(?![ \t]*[0-9A-Za-z]))")
_FENCE_WORD = re.compile(rf"((?<!`)`{{3,}}+|(?<!~)~{{3,}}+)([{_ANY}]*+)([^\s`~]++)")
# In a fenced block, should a reader lose its fence: a tag, a picture or an
# embed, and a link to what isn't http(s). Its scheme is looked for in the first
# 256 signs, for the time that takes; an address longer than that counts as one.
_SCHEME = rf"[ \t]*+(?!<?https?://)[{_ANY}]*+[^ \t\n):&\\%]{{0,255}}+[^ \t\n)]"
_IN_FENCED = re.compile(rf"<(?=[A-Za-z/!?])|!(?=\[)|\](?=(?:\(|:)(?:[{_ANY}]*+$|{_SCHEME}))", re.M)
# "x[0]:" at a line's end stays, but not above what may be an address: for
# Obsidian a "[" in an earlier line can begin such a definition's name.
_DEFINES_BELOW = re.compile(rf"(?<!\\)(?:\\\\)*+\](?=:[{_ANY}]*+\n[ \t>]*+(?!<?https?://)[>{_ANY}]*+"
                            r"[^ \t\n()\[\]{}\"':&\\%]{0,255}+(?:[:&\\%][^ \t\n]|[^ \t\n()\[\]{}\"':&\\%]))")
_COLON_LAST = re.compile(r":[ \t]*\Z")
_AT_START = re.compile(rf"(?:[>{_ANY}]|(?:[-*+]|\d++[.)])[{_ANY}])*+")

# A code block can be three of these in a row: two, then a space between.
_FENCE_RUN = re.compile(r"``(?=`)|~~(?=~)")
# Dataview trims with JavaScript's trim(), which also takes U+FEFF; a quote's
# ">" at the start of a further line is no part of the code.
_QUERY = re.compile(rf"`(?=(?:\n[ \t>]*+|[{_ANY}])*+\$?=)")

# The same outside _prose, but never behind a closing fence, which would not
# close with anything after it.
_LOST_QUERY = re.compile(r"(?<!``)" + _QUERY.pattern)

# What can carry a reader across a code block (_close_openers).
_COMMENT = re.compile(r"(\\.)|(%{2,})")
_CODE_BEGINS = re.compile(r"""(?:(?:^|[ \t])[(\["'*_|>]*|`[/,+&;-]?)\Z""")     # what may stand right before inline code (_sure_code)
_LINE_START = re.compile(_MARKERS)
# The "[" that may begin a definition's name, behind what stands in front of it.
# Here less is safe: a bracket that is skipped stays open. So a checkbox is only
# one that is closed for sure ("[\]" isn't, and Obsidian looks for the next "]"),
# and a callout, which no code block stands in, isn't skipped at all. With "[^" no
# definition begins for Obsidian, so a footnote's name may be skipped however it ends.
_BRACKET = re.compile(
    r"^(?:[ \t>]|[-*+][ \t]|\d++[.)][ \t]|\[\^[^\]\n]*+\]:[ \t]*+|\[(?:\]|[^\]\\\n])\][ \t])*+(?=\[(?!\^))", re.M)
_CLOSING = re.compile(r"\\.|(\])", re.S)
_DEFINED = re.compile(rf"\]:(?=([\n{_ANY}]*+)https?://)", re.I)
_TITLE = re.compile(rf"""[^ \t\n]*+[\n{_ANY}]*+["'(]?""")         # from the address on ...
_TITLE_END = re.compile(r"""\\[^\n]|(["')])""")
_BEGINS_TITLE = re.compile(rf"""(?<=[\n{_ANY}])["'(]""")      # ... each that may begin it


def final_markdown(md: str) -> str:
    """Finished markdown -> the same markdown with nothing in it that can run or
    embed a note or a file, and no link that leads to anything but http(s) (Obsidian
    makes a "mailto:" of a mail address by itself). No formula is drawn. Pictures
    from the web stay, and Obsidian loads them. See the module's text. For a text
    without properties of its own: a "---" that would begin some is made a "***". Each text is inert by itself: two of them joined on one line may not be."""
    if not md:
        return md
    md = md.replace("\0", "\ufffd")       # a browser drops it from the drawn note; CommonMark says this, too
    md = _PROPERTIES.sub(r"\1***", md, count=1) if _PROPERTIES.match(md) else md
    # What was changed can make a line another kind of line: a broken fence is
    # text, and what followed it too; a "=" behind an invisible character
    # underlines nothing. So a changed text is read again until nothing changes:
    # the second time, for very few texts the third (four is only a bound).
    for _ in range(4):
        done = _pass(md)
        if done == md:
            break
        md = done
    return md


def _pass(md: str) -> str:
    out: list[str] = []
    text: list[str] = []        # the blocks of text since the last code block
    block: list[str] = []       # the lines of the open one
    comments, definitions = "%%" in md, "]:" in md

    def end_block() -> None:
        if block:
            text.append(_prose("\n".join(block), comments))
            block.clear()

    for kind, line in _blocks(md.replace("\r\n", "\n").replace("\r", "\n").split("\n")):
        if kind != "more":
            end_block()
        if kind in ("new", "more"):
            block.append(line)
            continue
        if text:
            out.append(_close_openers("\n".join(text), definitions))
            text.clear()
        out.append(break_templater(_in_code(line) if kind == "indented" else _in_fence(line)))
    end_block()
    return _everywhere("\n".join(out + text))


def _behind_columns(s: str) -> str:
    return _BEHIND_COLUMNS.sub(lambda m: m.group() + ZERO_WIDTH_SPACE, s) if "=" in s else s


def _break_colons(s: str) -> str:
    """No field for Dataview (see _COLONS): an invisible character between two colons."""
    return _COLONS.sub(lambda m: m.group() + ZERO_WIDTH_SPACE, s) if ":" in s or "&" in s else s


def _in_fence(line: str) -> str:
    # A block in a list item is part of the item's text for Dataview, and a field that
    # begins in the block may end behind it. This line is all there is of that rule for
    # fenced code; it costs a character in every "std::string".
    line = _break_colons(line)
    begins, open_ = _AT_START.match(line).end(), []
    partner = {}            # "]" -> its "[" on this line
    for m in re.finditer(r"\\.|[\[\]]", line):
        if m.group() == "[":
            open_.append(m.start())
        elif m.group() == "]" and open_:
            partner[m.start()] = open_.pop()

    def sign(m: re.Match) -> str:
        # "x[0]:" at a line's end defines nothing: no definition has a letter, a
        # digit, ")" or "]" right in front of its "[". A "]" without a partner on
        # this line may. (An address in the next line: _DEFINES_BELOW.)
        q = partner.get(m.start(), 0)
        if (m.group() == "]" and _COLON_LAST.match(line, m.end()) and q and line[begins] != "["
                and (line[q - 1].isalnum() or line[q - 1] in "_)]")):
            return m.group()
        return m.group() + ZERO_WIDTH_SPACE

    return _IN_FENCED.sub(sign, line)


def _everywhere(md: str) -> str:
    """No piece of a line is a query (see _BEGINS_QUERY), no backtick has one behind it, no formula has a
    command, and no fence names a plugin's language, whatever a reader takes the line for."""
    if "```" in md or "~~~" in md:
        md = _FENCE_WORD.sub(_break_fence, md)
    if "]:" in md:
        md = _DEFINES_BELOW.sub(lambda m: m.group() + ZERO_WIDTH_SPACE, md)
    md = _break_formulas(_MACRO.sub(lambda m: m.group() + ZERO_WIDTH_SPACE, md))
    if "=" in md:
        md = _break_equals(md)
        md = _LOST_QUERY.sub("`" + ZERO_WIDTH_SPACE, md)
    return md


def _break_formulas(md: str) -> str:
    """No formula works, should a reader find one (see _DOUBLE)."""
    if md.count("$") < 2:
        return md
    out = []
    for part in _PARAGRAPHS.split(_DOUBLE.sub("$" + ZERO_WIDTH_SPACE, md)):
        begin, end = part.find("$") + 1, part.rfind("$")
        out += (part[:begin], _apart(_COMMAND.sub("\\\\" + ZERO_WIDTH_SPACE, part[begin:end])), part[end:]) if begin < end else (part,)
    return "".join(out)


def _apart(s: str) -> str:
    """No two colons in s come together in MathJax."""
    s = _LOOSE_COLON.sub(ZERO_WIDTH_SPACE + r"\1", s)
    last = s.rfind(":")

    def gap(m: re.Match) -> str:
        if m.end() > last:
            return m.group()
        first = m.string[m.start() - 1:m.start()] == ":" and m.group()[:1] != ZERO_WIDTH_SPACE
        return ZERO_WIDTH_SPACE * first + _PRIME.sub(r"\1" + ZERO_WIDTH_SPACE, m.group())

    return GAP.sub(gap, s)


def _break_equals(md: str) -> str:
    md = md.replace("$=", "$" + ZERO_WIDTH_SPACE + "=")
    md = _BEGINS_QUERY.sub(lambda m: m.group() + ZERO_WIDTH_SPACE, md)
    md = _behind_columns(md)
    if "]:" not in md and not _DEEP_LINE.search(md):
        return md
    lines = md.split("\n")
    near = False                # a definition, or a line below one and no blank line between
    for n, line in enumerate(lines):
        near = "]:" in line and _DEFINITION.match(line) is not None or near and not _EMPTY.match(line)
        if "=" in line:
            if near and line.strip(" ="):       # else it underlines a heading
                line = _break_near(line)
            lines[n] = _break_deep(line) if _DEEP.search(line) else line
    return "\n".join(lines)


def _break_near(line: str) -> str:
    """No "=" of a line in or below a definition can begin a piece (see _DEFINITION)."""
    own = _OWN_ADDRESS.match(line)
    begin, end = own.span(1) if own else (-1, -1)

    def respelled(m: re.Match) -> str:
        return f"%{ord(m.group(1)):02X}=" if m.group(1) else "%3D"

    def equals(m: re.Match) -> str:
        if not m.group(1):
            return ZERO_WIDTH_SPACE + "="
        whole = end if m.start() == begin else m.start()
        return _ENDS_EMPHASIS.sub(respelled, line[m.start():whole]) + _BEHIND_SIGN.sub(respelled, line[whole:m.end()])

    return _ADDRESS_OR_EQUALS.sub(equals, line)


def _break_deep(line: str) -> str:
    """No "=" where Live Preview ends a piece of an indented line (see _DEEP)."""
    out, end = [], 0
    maths = cut = False         # it began with a "$"; a piece may end right behind the last word
    for w in _WORDS.finditer(line):
        word, at = w.group(1), w.start(1)
        first = _DEEP.match(line, end) is not None
        maths = maths or first and word[0] == "$"
        dollar = maths and "$" in word[first:]
        out.append(line[end:at])
        # At a line's start _BEGINS_QUERY has seen to it, behind four columns _BEHIND_COLUMNS.
        if word[0] == "=" and cut:
            out.append(ZERO_WIDTH_SPACE)
        cut = dollar or first and _SPLITS_BEHIND.search(word) is not None
        if "=" in word and (first or dollar):
            word = _AFTER_MAIL.sub(lambda m: m.group() + ZERO_WIDTH_SPACE, _SPLITS_IN.sub(ZERO_WIDTH_SPACE + "=", word))
        out.append(word)
        end = w.end()
    return "".join(out) + line[end:]


def _break_fence(m: re.Match) -> str:
    run, space, word = m.groups()
    if word.lower() in SAFE_FENCE_LANGS:
        return m.group()
    # No three in a row are left.
    return ZERO_WIDTH_SPACE.join(run[i:i + 2] for i in range(0, len(run), 2)) + space + word


# ── blocks ───────────────────────────────────────────────────────────────────

def _blocks(lines: list[str]):
    """(kind, line) for each line. kind: "code" for a line of a fenced block, its
    fences included, "indented" if it is one by its indentation too (_closing);
    "new" for the first line of any other block; "more" for that block's further
    lines.

    In a text with a code block, a line that readers would take in two ways,
    one of which moves a fence, is changed so that only one is left: its marker
    is escaped, or a blank line goes before it. That is only ever a line right
    below a table or a link definition, with no blank line between.

    `open_` holds the open containers, outermost first: 0 for a quote, else a
    list item's width (its content's column, counted from its parent's)."""
    open_: list[int] = []
    first_quote = -1        # index in open_ of the outermost quote, or -1
    empty_item = False      # the innermost container is an item with nothing in it yet
    fence = margin = ""     # the open fence's run, and what stands before it
    paragraph = False       # the last block is a paragraph, which can go on
    table = definition = False      # that paragraph may be a table, or link definitions
    ruled = False           # a line since the last blank one may be a table's second
    fences = any(("```" in line or "~~~" in line) and _FENCE_LIKE.match(line) for line in lines)
    unclosed: dict[tuple[int, str], tuple[int, int]] = {}      # see _closing
    last = -1               # the closing line of such an indented block
    for n, line in enumerate(lines):
        if n <= last:
            yield "indented", line
            continue
        flat = line.expandtabs(4) if "\t" in line else line
        size = len(flat)
        start = size - len(flat.lstrip(" "))    # its first character that is no space
        blank = start == size

        # Which open containers does this line continue?
        pos = kept = 0
        if blank:
            kept = len(open_) if first_quote < 0 else first_quote
            if empty_item and kept == len(open_):
                kept -= 1               # an item can't begin with two blank lines
        for width in open_ if not blank else ():
            if width:
                if start - pos < width:
                    break
                pos += width
            else:
                if start - pos > 3 or flat[start] != ">":
                    break
                pos, start = _after_quote(flat, start, size)
                blank = start == size
            kept += 1
            if blank:                   # it goes on in the items inside this quote
                while kept < len(open_) and open_[kept]:
                    kept += 1
                break
        whole = kept == len(open_)

        if fence and whole:
            run = flat[start:].rstrip(" ")
            if (start - pos <= 3 and len(run) >= len(fence)
                    and run == fence[0] * len(run)):
                # Live Preview ends a block only at a fence just like the opening one.
                line, fence = margin + fence, ""
            yield "code", line
            continue
        fence = ""                      # its container ended, and the block with it

        if blank:
            del open_[kept:]
            first_quote = first_quote if first_quote < kept else -1
            empty_item = empty_item and whole
            paragraph = ruled = False
            # For Obsidian's reading view a tab alone on a line ends no paragraph.
            yield "new", "" if "\t" in line and first_quote < 0 else line
            continue

        # What does it open? tail[c]: from there on the line holds only c and spaces.
        tail = {c: len(flat.rstrip(c + " ")) for c in "-*_" if c in flat}
        opened: list[int] = []
        lazy = paragraph                # the last paragraph may go on without its markers
        goes_on = paragraph and whole   # ... or with them
        kind = ""
        # More than 3 spaces: indented code, or the paragraph's next line.
        while start - pos <= 3 and kept + len(opened) < MAX_OPEN:
            c = flat[start]
            if c == ">":
                pos, start = _after_quote(flat, start, size)
                opened.append(0)
                lazy = goes_on = False
                if start == size:
                    kind = "leaf"
                    break
                continue
            dashes = c in tail and tail[c] <= start and flat.count(c, start) >= 3
            if c == "#" and _HEADING.match(flat, start):
                kind = "leaf"
            elif (c in "`~" and (m := _FENCE.match(flat, start))
                    and (c == "~" or "`" not in m.group(2))):
                # In a quote or behind a list marker it will be escaped below: text.
                kind = "text" if opened or 0 <= first_quote < kept else "fence"
            elif goes_on and c in "=-" and _UNDERLINE.match(flat, start):
                kind = "underline"
                # Obsidian takes a lone "-" for a list item, not for an underline.
                if fences and not dashes and (table or definition or flat[start:].strip(" ") == "-"):
                    line, kind = _escape_at(line, c), "text"
            elif dashes:
                kind = "leaf"
            if kind:
                break
            m = _BULLET.match(flat, start) or _NUMBER.match(flat, start)
            if not m:
                break
            after = m.end()
            empty = not flat[after:after + 5].strip(" ") and not flat[after:].strip(" ")
            if goes_on and (empty or (m.lastindex and int(m.group(1)) != 1)):
                kind = "text"           # it can't interrupt a paragraph
                if fences and (table or definition):
                    line = _escape_at(line, flat[after - 1])
                break
            content = after
            while content < size and content - after < 5 and flat[content] == " ":
                content += 1
            gap = content - after if not empty and content - after < 5 else 1
            opened.append(after + gap - pos)
            pos = after + gap
            lazy = goes_on = False
            if empty:
                kind = "empty item"
                break
            start = content
            while flat[start] == " ":
                start += 1

        if kind == "fence":
            fence, margin = _FENCE.match(flat, start).group(1), line[:len(line) - len(line.lstrip())]
        elif not (kind or opened or lazy or 0 <= first_quote < kept) and (
                last := _closing(lines, n, unclosed)) >= n:
            line = _plain_language(line, _FENCE.match(flat, start).group(1))
        else:
            line = _escape_fence_like(line)
        rule = bool(paragraph and _TABLE_RULE.match(flat, start))
        ruled = ruled or "|" in line and bool(_TABLE_RULE.match(flat, start))
        if not opened and kind in ("", "text") and lazy:
            if whole or not fences or not (table or rule):
                table = table or rule
                yield "more", line        # all containers stay open
                continue
            yield "new", ""      # a table can't go on without its markers, a paragraph can
        if kind == "underline":
            paragraph = False
            yield "more", line
            continue
        del open_[kept:]
        first_quote = first_quote if first_quote < kept else -1
        if first_quote < 0 and 0 in opened:
            first_quote = kept + opened.index(0)
        open_ += opened
        empty_item = kind == "empty item"
        table = False
        if fence or last >= n:
            if ruled:
                yield "new", ""     # Live Preview takes a fence right below a table for a row
            paragraph = False
            yield ("code", _plain_language(line, fence)) if fence else ("indented", line)
            continue
        paragraph = kind in ("", "text") and start - pos <= 3
        definition = paragraph and flat[start] == "[" and not _LINK.match(_head(lines, n))
        if empty_item and fences and pos >= 4:
            # For Obsidian's Live Preview a marker alone on its line is no list
            # item, and code indented 4 or more under it ends at a blank line.
            line, empty_item, paragraph = f"{line.rstrip()} {ZERO_WIDTH_SPACE}", False, True
        yield "new", line
        if paragraph and line.endswith(ZERO_WIDTH_SPACE) and (
                m := _NUMBER.match(lines[n + 1].strip() if n + 1 < len(lines) else "")) and int(m.group(1)) != 1:
            paragraph = False
            yield "new", ""         # such a list can't begin right below text


def _closing(lines: list[str], n: int, unclosed: dict[tuple[int, str], tuple[int, int]]) -> int:
    """Line n is indented code. If it is also a whole fenced block for a reader
    that is lenient about indentation (its closing fence has the same one, and
    nothing between has less), that closing fence's index, else -1.
    `unclosed` keeps what earlier calls looked through: (indentation, character)
    -> (shortest run without a closing fence, up to which line)."""
    body = lines[n].lstrip(" ")
    m = _FENCE.match(body)
    if not m or (body[0] == "`" and "`" in m.group(2)):
        return -1
    indent, run = len(lines[n]) - len(body), m.group(1)
    size, end = unclosed.get((indent, run[0]), (0, -1))
    if n < end and len(run) >= size > 0:
        return -1
    for k in range(n + 1, len(lines)):
        line = lines[k]
        body = line.strip(" ")
        if not body:
            continue
        inner = len(line) - len(line.lstrip(" "))
        if inner < indent:
            break
        if inner == indent and len(body) >= len(run) and body == run[0] * len(body):
            return k
    else:
        k = len(lines)
    unclosed[indent, run[0]] = (len(run), k)
    return -1


def _after_quote(flat: str, start: int, size: int) -> tuple[int, int]:
    """Past the ">" at start: (where its content begins, its first non-space)."""
    pos = start = start + 1
    while start < size and flat[start] == " ":
        start += 1
    return (pos + 1 if start > pos else pos), start


def _head(lines: list[str], n: int) -> str:
    """The first characters of the paragraph starting in line n, from its "[":
    enough for a link definition's name, which has at most 999."""
    head = lines[n][lines[n].index("["):][:1200]
    for line in lines[n + 1:n + 20]:
        if len(head) >= 1200 or not line.strip(" \t") or _FENCE_LIKE.match(line):
            break
        head += "\n" + line[:1200]
    return head


def _plain_language(line: str, run: str) -> str:
    """An opening fence with its language, if that is a plain one."""
    head, _, info = line.partition(run)
    lang = info.strip(" \t").lower()
    if not lang or lang in SAFE_FENCE_LANGS:
        return line
    first = (lang.split() or [""])[0]
    return head + run + (first if first in SAFE_FENCE_LANGS else "")


def _escape_at(line: str, c: str) -> str:
    head, _, rest = line.partition(c)
    return head + "\\" + c + rest


def _escape_fence_like(line: str) -> str:
    if "```" not in line and "~~~" not in line:
        return line
    # Behind a comment's end ("%%") a fence can open in the middle of a line.
    line = re.sub("%(?=%)", "%" + ZERO_WIDTH_SPACE, line)
    m = _FENCE_LIKE.match(line)
    # With a backtick later on the line, a run of them opens inline code.
    if not m or (m.group(2)[0] == "`" and "`" in m.group(3)):
        return line
    return m.group(1) + "\\" + m.group(2) + m.group(3)


# ── text ─────────────────────────────────────────────────────────────────────

def _prose(text: str, comments: bool) -> str:
    """A block that isn't fenced code, made inert: escaped, or between
    backticks, where an escape would show, with zero-width spaces."""
    if "`" not in text:
        return break_templater(_text(text))
    # Behind the last backtick nothing can be code, unless a comment runs on.
    end = len(text) if comments else text.rfind("`")
    text = _QUERY.sub("`" + ZERO_WIDTH_SPACE, text[:end]) + text[end:]
    out, pos = [], 0
    for start, stop in _code_spans(text):
        out += [_text(text[pos:start]), _in_code(text[start:stop])]
        pos = stop
    return break_templater("".join(out) + _text(text[pos:]))


def _in_code(s: str) -> str:
    return _break_colons(_IN_CODE.sub(lambda m: m.group() + ZERO_WIDTH_SPACE, s))


def inert_value(s: str) -> str:
    """A property's value with nothing that acts when it is drawn as Markdown
    (Dataview does in a table), and no "<%" (Templater). Only zero-width spaces
    are added (a value is plain text, so no escapes); a U+0085 goes, and so do
    other invisible characters between "<" and "%"; U+0000 becomes U+FFFD."""
    s = s.replace("\0", "\ufffd").replace("\x85", "")      # as final_markdown; YAML folds U+0085, so it wouldn't read back the same
    s = _FENCE_RUN.sub(lambda m: m.group() + ZERO_WIDTH_SPACE, s)
    s = _MACRO.sub(lambda m: m.group() + ZERO_WIDTH_SPACE, s)
    # A table draws a formula, so no command and no two colons (_DOUBLE). With or without a "$" in
    # it: a user's query may join this value with others that have one ('title + " by " + author').
    # Not covered: a query that writes a colon of its own between them, or backticks around a value
    # (the integration guide says so).
    s = _apart(re.sub(r"\\(?!\u200b)", "\\\\" + ZERO_WIDTH_SPACE, s))
    s = _behind_columns(break_templater(_QUERY.sub("`" + ZERO_WIDTH_SPACE, _in_code(s))))
    return s.replace("$=", "$" + ZERO_WIDTH_SPACE + "=")


def _text(s: str) -> str:
    if "$" in s:
        s = _TO_ADDRESS.sub(lambda m: _no_dollar(m.group()).replace("$", "%24"), s)
        s = _ADDRESS.sub(lambda m: _DOLLAR.sub(lambda d: "%24" * len(d.group()), _no_dollar(m.group())), s)
        s = _OPEN_DOLLAR.sub(r"\1\\$", s)
    if "<" in s:
        s = _ESCAPED_LT.sub(r"\1&lt;", s).replace("<", "&lt;")
    if "[" in s or "]" in s:
        # A link's text right in front of a footnote's name leaves Live Preview in a state in
        # which it sees no inline code and heeds no backslash, across blank lines and blocks.
        s = s.replace("][^", "]" + ZERO_WIDTH_SPACE + "[^")
        s = _TARGET.sub(r"\1\\]", _WIKILINK.sub(r"\1[\\", s))
        s = _TO_ADDRESS.sub(lambda m: _COLONS_IN_ADDRESS.sub(r"\1%3A", m.group()), s)
    # The backslash that earlier steps write between two colons goes.
    return _break_colons(_ESCAPED_COLON.sub(":", s))


def _no_dollar(address: str) -> str:
    return _BEFORE_DOLLAR.sub(lambda m: "%25" * len(m.group()), address)


def _close_openers(text: str, definitions: bool) -> str:
    """The text in front of a code block, with nothing open that would take a
    reader into the block (the opening fence is lost then, its content text):
    a "[" at a line's start whose "]" is only in the code ("[name]: address"),
    the title of a definition without its end, and "%%" (a comment). A "$" is only
    in code any more."""
    text = _close_titles(text)
    if definitions and "[" in text:
        # Only one behind the last "]" is open. It may stand on that one's line: "- [x] [y".
        last = max((m.end() for m in _CLOSING.finditer(text) if m.group(1)), default=0)
        line = text.rfind("\n", 0, last) + 1
        text = text[:line] + _BRACKET.sub(lambda m: m.group() + "\\" * (line + m.end() >= last), text[line:])
    if "$" in text or "%%" in text:
        text = _close_signs(text.split("\n"))
    # Right above a block, a backtick without a partner opens code for Live Preview.
    block = text[text.rfind("\n\n") + 2 if "\n\n" in text else 0:]
    if "`" in block and not block.endswith("\n"):
        if "`" in re.sub(r"\\.", "", _outside(block, _code_spans(block))):
            marker = _LINE_START.fullmatch(text, text.rfind("\n") + 1)     # an item with nothing in it yet
            text = (f"{text.rstrip(' ')} {ZERO_WIDTH_SPACE}" if marker else text) + "\n"
    return text


def _close_titles(text: str) -> str:
    """Every sign that may begin a definition's title is escaped, unless the title
    ends on the same line. An address may end at any white space or only at a
    space, tab or line's end, and a name can hold a "]: https://" too: all of
    them are looked at."""
    begins, seen = [], 0
    for m in _DEFINED.finditer(text):
        if m.end(1) >= seen:            # else in the address just looked at
            seen = _TITLE.match(text, m.end(1)).end()
            begins += [t.start() for t in _BEGINS_TITLE.finditer(text, m.end(1), seen)]
    out, done, line = [], len(text), len(text) + 1
    ends: dict[str, list[int]] = {}     # the signs on this line that aren't escaped
    for n in reversed(begins):          # the last first: what is escaped here ends no title
        if n < line:
            line = text.rfind("\n", 0, n) + 1
            stop = text.find("\n", n)
            ends = {q: [] for q in "\"')"}
            for e in _TITLE_END.finditer(text, line, stop if stop >= 0 else len(text)):
                if e.group(1):
                    ends[e.group(1)].append(e.start())
        end = ends[")" if text[n] == "(" else text[n]]
        if not end or end[-1] <= n:
            out += [text[n:done], "\\"]
            done = n
            if end and end[-1] == n:
                end.pop()
    return text[:done] + "".join(reversed(out))


def _outside(text: str, spans: list[tuple[int, int]]) -> str:
    """The text without the parts in `spans`."""
    begins, ends = [stop for _, stop in spans], [start for start, _ in spans]
    return "".join(text[a:b] for a, b in zip([0, *begins], [*ends, len(text)]))


def _sure_code(line: str) -> bool:
    """Can no reader see other inline code in this line than arcus does? If so, a "$"
    in there needs no backslash, which would show (_close_signs). It is a guess, and
    only the look depends on it: should it be wrong, a code block below shows as a
    formula, and nothing works in that (_break_formulas). The guess is yes if
    no backtick is left over or stands in the code, it has only one at each end
    (Live Preview knows no longer ones in a quote), and none is part of a word (an
    address takes it in) but of "`a`/`b`"."""
    spans, at = _code_spans(line), 0
    for start, stop in spans:
        if not _CODE_BEGINS.search(line, max(at - 1, line.rfind(" ", at, start), 0), start) or "`" in line[start + 1:stop - 1]:
            return False
        at = stop
    return "`" not in _outside(line, spans)


def _close_signs(lines: list[str]) -> str:
    """Every "%%" is escaped. A "$" is escaped in text already. In inline code the
    backslash would be seen, so it stays there, but for a line with a "%" between two
    of them (the "%" hides the rest of the line in a formula, the closing "$" with it,
    so the formula would run on into the block) that Live Preview may not take for
    code (_sure_code): one backtick that it reads otherwise, and it takes text for
    code and code for text from there on."""
    sure = True
    for n, line in enumerate(lines):
        sure = sure and ("`" not in line or _sure_code(line))
        if not sure and "$" in line and -1 < line.find("%", line.find("$")) < line.rfind("$"):
            lines[n] = line = _OPEN_DOLLAR.sub(r"\1\\$", line)
        if "%%" in line:
            lines[n] = _COMMENT.sub(lambda m: m.group(1) or "\\%" * len(m.group(2)), line)
    return "\n".join(lines)
