"""A small Markdown reader for the tests: what in a note is live?

Written from the CommonMark 0.31 text (blocks: chapter "Phase 1" of the
parsing strategy; code spans, links and escapes: chapter 6), with GFM tables
and bare addresses, and on purpose not from arcus's own final_markdown: it
strips the containers and reads what is left, as a real reader does. HTML is
not parsed: a "<" before a letter, "/", "!" or "?" counts as live.

Obsidian reads some of it otherwise, and what is live there is live here:
- inline code is no protection. An earlier "*", "_", "$", "==", "%%", "~~" or
  "[" that finds its partner inside the backticks ends the code, so the text
  between backticks is looked at as if it weren't code (_broken_code), and the
  text between two codes as if it were (queries);
- "$$", "%%" and a link definition can swallow a code block's opening fence.
  That alone counts as live (swallowed), and the note is also read without
  what they take;
- a checkbox or a footnote's name can stand before a fence;
- a line four columns in is inline code for Live Preview, and that code ends
  behind some signs (cut_queries).
"""

from __future__ import annotations

import re

import yaml

PLAIN = frozenset("bash c cpp css go html java javascript js json markdown python ruby rust sh sql ts vue yaml".split())
_PUNCT = set("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")


def live(md: str) -> list[str]:
    """Everything in md that a reader, Obsidian's own link syntax, Dataview or
    Templater would act on. [] for an inert note. Links and images to http(s)
    and to a figure beside the note are fine."""
    found = ["templater: " + md[m.start():m.start() + 20] for m in re.finditer("<%", md)]
    without, crossed = swallowed(md)
    found += crossed + swallowed(md, anywhere=True)[1]
    for text in {md, without, _NAMES.sub(r"\n\1", md)}:
        found += _live(text)
    return found + cut_queries(md) + fields(md) + formulas(md)


ZERO_WIDTH = "\u200b"
_DOLLAR = re.compile(r"(?<!\\)(?:\\\\)*\$")


def open_dollars(md: str) -> list[str]:
    """Every "$" in text (not in code) that isn't escaped: a formula could begin there."""
    found = []
    for text in (text for kind, _, text in leaves(md) if kind == "text"):
        i = 0
        while i < len(text):
            run = re.compile("`+").match(text, i)
            if text[i] == "\\":
                i += 2
            elif run:
                end = re.compile(rf"(?<!`)`{{{len(run.group())}}}(?!`)").search(text, run.end())
                i = end.end() if end else run.end()
            else:
                if text[i] == "$":
                    found.append(ascii(text[max(0, i - 10):i + 20]))
                i += 1
    return found


# What can be gone when a formula is drawn, besides everything that isn't visible ASCII:
# a prime, a colon, a code's backtick, a quote's ">" at a line's beginning; an escape's
# backslash as well, so what stands before it counts.
GOES = "'`>:"


def formulas(md: str) -> list[str]:
    """What could work as a formula. Obsidian runs one in MathJax before Dataview
    reads the drawn note, and it writes there what stands nowhere in the source:
    "$\\def\\x#1{(k#1#1 v)}\\x:$" gives "(k:: v)", so do "$(k: : v)$" and
    "$x{k:b':v}$". MathJax isn't part of these tests (it is Obsidian's); what its
    4.1.3 joins was asked outside of them. The rule here is wider than that list.
    Text has no "$" that isn't escaped (open_dollars). But neither the backslash nor
    code is trusted: each "$" counts, whatever stands before it. No "$$", with or
    without backslashes between; and between two "$" of a paragraph no command,
    and no two colons with a blank or one of GOES right before the second, but in a
    table's "| :-". Only a line of nothing but spaces ends a paragraph: behind
    four of them a ">" is text."""
    found = ["two dollars: " + ascii(md[max(0, m.start() - 10):m.end() + 10]) for m in re.finditer(r"\$\\*\$", md)]
    parts, now = [], ""
    for line in md.split("\n"):
        if line.strip(" "):
            now += line + "\n"
        else:
            parts.append(now)
            now = ""
    for part in [*parts, now]:
        inside = part[part.find("$") + 1:part.rfind("$")] if part.count("$") > 1 else ""
        found += ["a command: " + ascii(m.group()) for m in re.finditer(r"\\[A-Za-z]+", inside)]
        colons = [m.start() for m in re.finditer(":", inside)]
        for a, b in zip(colons, colons[1:]):
            before = inside[a:b].rstrip("\\")[-1]
            stays = "!" <= before <= "~" and before not in GOES
            if not (stays or before == ZERO_WIDTH or re.search(r"\|[ \t]{1,3}\Z", inside[a + 1:b])):
                found.append("two colons: " + ascii(inside[max(0, a - 10):b + 5]))
    return found


# Two colons that come together in a formula: between them only what isn't visible
# ASCII, a quote's or a code's sign, a backslash, a sign with its prime, a comment.
_TOGETHER = re.compile(r":(?:[^!-~\u200b]|[>`\\]|[^:\n\u200b]?['\u2019]|%[^\n]*\n)*:")


def formulas_when_cut(md: str) -> list[str]:
    """A list item that a block's link shows by itself: Obsidian cuts as many signs off
    each line as the item is indented. Our own mark can be among them, and so can the
    backslash before a "$": each "$" counts here."""
    found = []
    for n in range(1, 7):
        for part in re.split(r"\n *\n", md):            # cut behind: a line that is empty then may end the formula or not
            part = "\n".join(line[n:] for line in part.split("\n"))
            inside = part[part.find("$") + 1:part.rfind("$")] if part.count("$") > 1 else ""
            found += [f"{n} letters off: " + ascii(m.group()) for m in _TOGETHER.finditer(inside)]
    return found


def formulas_in_values(note: str) -> list[str]:
    """A property that a dashboard draws, on its own or joined with others: they may
    have the "$" that this one hasn't, and end with a colon. So no backslash is without
    U+200B behind it, and all colons are apart, the first one too."""
    found, todo = [], [yaml.safe_load(note.split("\n---", 1)[0])] if note.startswith("---") else []
    while todo:
        value = todo.pop()
        if isinstance(value, dict):
            todo += [*value.keys(), *value.values()]
        elif isinstance(value, list):
            todo += value
        elif isinstance(value, str):
            if re.search(r"\\(?!\u200b)", value) or "$$" in value or formulas("$: " + value.replace("$", "S") + " $"):
                found.append("in a value: " + ascii(value[:80]))
    return found


def left_for_a_browser(note: str) -> list[str]:
    """What a browser's HTML parser would act on or drop in the note once it is
    drawn: a "<" that begins a tag, an end tag, a comment or a Templater command,
    and U+0000. No test here uses a browser: that nothing of this is left in a
    whole note, its properties and code included, stands in for one."""
    return [ascii(note[max(0, m.start() - 10):m.start() + 20]) for m in re.finditer(r"<(?=[A-Za-z/!?%])|\0", note)]


def fields(md: str) -> list[str]:
    """Where a Dataview field could begin: "::" in the note as it is written, in
    code blocks too, or as it is drawn. Dataview looks for "[key:: value]" and
    "(key:: value)" once more in the drawn note, where no backslash, entity or
    "%%comment%%" is left, and draws what it takes for the value as Markdown."""
    drawn = re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", re.sub(r"%%.*?%%", "", md))
    drawn = re.sub(r"&(?:colon;|#0*58;?|#x0*3a;?)", ":", drawn, flags=re.I)
    return ["field: " + ascii(text[max(0, m.start() - 10):m.start() + 12]) for text in {md, drawn} for m in re.finditer("::", text)]


def _live(md: str) -> list[str]:
    found = []
    for kind, info, text in leaves(md):
        if kind == "fence":
            if info.split() and info.split()[0] not in PLAIN:
                found.append("language: " + info)
            # Live Preview reads these by another mode, which can hold a block of a third one.
            elif info in ("markdown", "vue"):
                found += [f"in {info}: {x}" for x in _live(text) if x.startswith("language")]
                found += [f"in {info}: a template in pug"] * bool(re.search(r"<template\s[^>]*\blang=.?pug", text))
            continue
        runs = list(re.finditer("`+", text))
        found += ["query: " + text[m.end():m.end() + 20] for m in runs[:-1]
                  if re.match(r"(?:\n[ >]*|[\s\ufeff])*\$?=", text[m.end():])]
        for reading in readings(text):
            for bare in (False, True):
                found += inline(reading, bare)
    return found


# White space for JavaScript, but for a line's end.
JS_BLANK = " \t\x0b\x0c\r\xa0\u1680" + "".join(map(chr, range(0x2000, 0x200b))) + "\u2028\u2029\u202f\u205f\u3000\ufeff"
_WORD = rf"[^{JS_BLANK}\n<>()\[\]\\,;:@\"`]"
# Where Live Preview ends a piece of such code, taken a little more widely than it does.
_CUT = re.compile(
    r"%%|\\|\^\[|\[\^|!?\[\["
    r"|(?:[a-z][a-z0-9.+-]*:|www\d*\.|[a-z0-9.-]+\.[a-z]+/)"
    rf"(?:[^{JS_BLANK}\n()<>]|\([^{JS_BLANK}\n()<>]*\))+"
    rf"|{_WORD}+@(?:(?:[a-z0-9-]+\.)+[a-z]+|\[[\d.]+\])", re.I)
_QUERY_NEXT = re.compile(rf"[{JS_BLANK}]*=(?!=)")


def cut_queries(md: str) -> list[str]:
    """The queries at a cut in a line that Live Preview reads as code by its
    indentation (4 columns of any white space, a tab being 4), whatever block
    the line is in. Such code goes on behind maths, and is cut once more behind
    the first other sign. What follows the "$$" that ends maths from an earlier
    line, and any maths right behind it, is read like a line of its own."""
    found = []
    for line in md.split("\n"):
        if "=" not in line:
            continue
        for at in (0, *(m.end() for m in re.finditer(r"\$", line))):
            body = line[at:].lstrip(JS_BLANK)
            blank = line[at:len(line) - len(body)]
            if len(blank) + 3 * blank.count("\t") < 4:
                continue
            starts = [0] + ([m.end() for m in re.finditer(r"\$", body)][1:] if body[:1] == "$" else [])
            for start in starts:
                cut = _CUT.match(body, start)
                for end in (start, *([cut.end()] if cut else ())):
                    if _QUERY_NEXT.match(body, end):
                        found.append("query behind a cut: " + ascii(body[:end + 20]))
    return found + _behind_definitions(md.split("\n")) + _block_queries(md.split("\n"))


# While backticks from an earlier line stay open, a line is code for Live
# Preview; but the address of a definition ("[name]: address") is none, nor its
# title, and behind each of them, behind the name's "[" and behind a marker a
# piece begins. Any sign may end the title, and address and title may stand in
# the lines below, up to a blank one.
_DEFINES = re.compile(rf"(?:[{JS_BLANK}>]|(?:[-*+]|\d+[.)]|\[[^\]\n]*\][-+]?)[{JS_BLANK}])*\[(?:[^\]\\]|\\.)*\]:")
_WAITS = re.compile(rf"\]:[{JS_BLANK}]*\Z")
_OWN_ADDRESS = re.compile(rf"[{JS_BLANK}>]*\[(?:[^\]\\]|\\.)*\]:[{JS_BLANK}]*"
                          rf"(https?://(?:[^{JS_BLANK}()<>]|\([^{JS_BLANK}()<>]*\))+)", re.I)
_PIECE_BEGINS = re.compile(rf"(?:^|[{JS_BLANK}\]#!\[*_\\<>`\"'(~:=|$%^)])=(?!=)")


# What may stand in front of a code block on its own line, for Obsidian's reading
# view: a number of any length, a checkbox with any one character in it, also "]".
_ONE_MARKER = re.compile(rf"[{JS_BLANK}>]+|(?:[-*+]|[0-9]+[.)]|\[.\]|\[![^\]\n]+\][-+]?)(?=[{JS_BLANK}])|\[\^[^\]\s]+\]:")


def _block_queries(lines: list[str]) -> list[str]:
    """Dataview also runs a whole code block whose text begins with "=". What
    follows the "%%" that ends a comment is read like a line of its own; there it
    is code behind a tab or four columns of blank."""
    found = []
    for line in lines:
        for begin in (0, *(m.end() for m in re.finditer("%%", line))):
            at = begin
            while m := _ONE_MARKER.match(line, at):
                at = m.end()
            blank = line[len(line[:at].rstrip(JS_BLANK)):at]
            if re.match(r"\$?=(?!=)", line[at:]) and (not begin or "\t" in blank or len(blank) > 3):
                found.append("query at a line's start: " + ascii(line[:40]))
    return found


def _behind_definitions(lines: list[str]) -> list[str]:
    """Every "=" in or below a definition that stands where a piece may begin:
    at the line's start, or behind white space or a sign. Wider than Live
    Preview, which cuts only once or twice there. Not in the address right
    behind the name: that is one piece. A name with nothing behind it on its
    line waits for its address in Live Preview, across blank lines."""
    found, near, waits = [], False, False
    for line in lines:
        blank = not line.strip(JS_BLANK)
        near = bool(_DEFINES.match(line)) or near and not blank or waits and not blank
        waits = bool(_WAITS.search(line)) if near else waits and blank
        if near and line.strip(" ="):
            own = _OWN_ADDRESS.match(line)
            begin, end = own.span(1) if own else (0, 0)
            found += ["query near a definition: " + ascii(line[m.start():][:20])
                      for m in _PIECE_BEGINS.finditer(line) if not begin <= m.end() - 1 < end]
    return found


_STRING = re.compile(r'"((?:\\.|[^"\\])*)"')


def field_values(note: str) -> list[str]:
    """What Dataview (0.5.68, by its source) takes for the values of fields in the
    note's lines, code blocks included: the text behind a "::", and each quoted
    text of a list there, decoded. A dashboard draws each as a text of its own."""
    found = []
    for line in note.split("\n"):
        for mark in re.finditer("::", line):
            value = line[mark.end():].strip()
            for text in (value, value.rstrip("])").strip()):
                found.append(text)
                at = 0
                while m := _STRING.match(text, at):
                    found.append(re.sub(r'\\(["\\])', r"\1", m.group(1)))
                    comma = re.compile(r"\s*,\s*").match(text, m.end())
                    if not comma:
                        break
                    at = comma.end()
    return found


_NAMES = re.compile(r"^((?:[ >]|[-*+] |[0-9]+[.)] )*)\[[^\]\n]*\](?:: ?|[-+]? )", re.M)
# A checkbox or a callout's name ends at a "]" with no backslash in front: "[\\] y"
# is none, but an open "[". For a footnote's name Obsidian doesn't mind one.
_CONTAINERS = r"(?:[ >]|[-*+] |\d+[.)] |\[\^[^\]\n]*\]:|\[(?:[^\]\\\n]|\\.)*\](?::|[-+]? ))*"
_DEFINITION = re.compile(r"\[(?!\^)(?:\\.|[^\]\\])+\]:\s*[^\s\[\]]+(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?"
                         r"[ \t]*(?=\n|\Z)", re.S)
_MATHS = re.compile(r"\$\$+[^$\n]*\n(?:(?:[^\n]*\n)*?[^$\n]*\$\$+ *(?=\n|\Z)|.*)", re.S)
_COMMENT = re.compile(r"%%(?!%)[^%\n]*\n.*?(?:%%|\Z)", re.S)


def swallowed(md: str, anywhere: bool = False) -> tuple[str, list[str]]:
    """(md without what "$$", "%%" and link definitions take from a line's start
    on, across blank lines and fences; which code blocks they reach into). With
    `anywhere`, "$$" and "%%" without a partner on their line do so in its
    middle too (Live Preview)."""
    lines, out, fence, n = md.split("\n"), [], "", 0
    crossed: list[str] = []
    while n < len(lines):
        line = lines[n]
        body = re.sub("^" + _CONTAINERS, "", line.expandtabs(4))
        run = re.match("`{3,}|~{3,}", body)
        end = 0
        rest = ""
        if fence:
            if re.fullmatch(re.escape(fence[0]) + "{%d,} *" % len(fence), line.strip()):
                fence = ""
        elif run and not (run.group()[0] == "`" and "`" in body[run.end():]):
            fence = run.group()
        elif body[:1] in "[$%" or anywhere:
            rest = "\n".join([body, *lines[n + 1:]])
            if m := _DEFINITION.match(rest) or _MATHS.match(rest) or _COMMENT.match(rest):
                end = m.end()
            elif anywhere:
                plain = re.sub(r"\\.", "..", body)
                for sign in ("$$", "%%"):
                    if plain.count(sign) % 2:
                        stop = rest.find(sign, len(body))
                        end = len(rest) if stop < 0 else stop + 2
                        break
        if end:
            if fences := re.search(r"\n[ \t>]*(?:```[^`\n]*|~~~[^\n]*)(?=\n|\Z)", rest[:end]):
                crossed.append("a code block in: " + rest[:20] + " ... " + fences.group().strip())
            lines, n = (("x " if anywhere else "") + rest[end:]).split("\n"), 0
        else:
            out.append(line)
            n += 1
    return "\n".join(out), crossed


# ── blocks ───────────────────────────────────────────────────────────────────

def _split(s: str) -> tuple[int, str]:
    body = s.lstrip(" ")
    return len(s) - len(body), body


def leaves(md: str):
    """[(kind, info, text)], kind "fence", "indented" or "text", containers stripped."""
    done: list[tuple[str, str, str]] = []
    boxes: list[list] = []      # [">"], or ["item", width, still empty]
    leaf: dict | None = None

    def close():
        nonlocal leaf
        if leaf:
            done.append((leaf["kind"], leaf.get("info", ""), "\n".join(leaf["lines"])))
        leaf = None

    for line in re.split(r"\r\n|\r|\n", md):
        rest, matched = line.expandtabs(4), 0
        for box in boxes:
            indent, body = _split(rest)
            if box[0] == ">":
                if indent > 3 or not body.startswith(">"):
                    break
                rest = body[2:] if body[1:2] == " " else body[1:]
            elif not body:
                if box[2]:
                    break
                rest = ""
            elif indent >= box[1]:
                rest = rest[box[1]:]
            else:
                break
            matched += 1
        all_matched = matched == len(boxes)

        if leaf and leaf["kind"] == "fence":
            if all_matched:
                indent, body = _split(rest)
                if indent < 4 and re.fullmatch(re.escape(leaf["char"]) + "{%d,} *" % leaf["size"], body):
                    close()
                else:
                    leaf["lines"].append(rest)
                continue
            close()

        paragraph = leaf is not None and leaf["kind"] == "text"
        new, opened = [], None
        while True:
            indent, body = _split(rest)
            if not body or indent > 3:
                break
            in_paragraph = paragraph and all_matched and not new
            fence = re.match(r"(`{3,})([^`]*)$|(~{3,})(.*)$", body)
            marker = re.match(r"([-+*]|([0-9]{1,9})[.)])( +|$)", body)
            if body[0] == ">":
                new.append([">"])
                rest = body[2:] if body[1:2] == " " else body[1:]
                continue
            if re.match(r"#{1,6}( |$)", body):
                opened = {"kind": "text", "lines": [body], "single": True}
            elif fence:
                run = fence.group(1) or fence.group(3)
                opened = {"kind": "fence", "char": run[0], "size": len(run),
                          "info": (fence.group(2) or fence.group(4) or "").strip(), "lines": []}
            elif in_paragraph and re.fullmatch(r"(=+|-+) *", body):
                opened = {"kind": "text", "lines": [], "single": True}
            elif re.fullmatch(r"(\* *){3,}|(- *){3,}|(_ *){3,}", body):
                opened = {"kind": "text", "lines": [body], "single": True}
            elif marker and not (in_paragraph and (not body[marker.end():].strip(" ")
                                                   or marker.group(2) not in (None, "1", "01"))):
                after = body[len(marker.group(1)):]
                gap = len(after) - len(after.lstrip(" "))
                if not after.strip(" ") or gap > 4:
                    gap = 1
                new.append(["item", indent + len(marker.group(1)) + gap, not after.strip(" ")])
                rest = after[gap:]
                continue
            break

        indent, body = _split(rest)
        if paragraph and not new and not opened and body:
            leaf["lines"].append(body)          # goes on, or goes on lazily
            continue
        if not (paragraph and not new and opened and not opened["lines"] and opened.get("single")):
            close()
        else:                                   # the underline of a heading
            close()
            continue
        if not body and not new and all_matched:
            if boxes and boxes[-1][0] == "item" and boxes[-1][2]:
                boxes[-1][2] = True
            continue
        del boxes[matched:]
        for box in boxes:
            if box[0] == "item":
                box[2] = False
        for box in new[:-1]:
            if box[0] == "item":
                box[2] = False
        boxes += new
        if opened:
            leaf = opened
            if opened.pop("single", False):
                close()
        elif body:
            leaf = {"kind": "indented" if indent > 3 else "text", "lines": [body]}
            if indent > 3:
                done.append(("indented", "", body))
                leaf = None
    close()
    return [d for d in done if d[0] != "indented"]


# ── text ─────────────────────────────────────────────────────────────────────

def readings(text: str):
    """The text as a paragraph, and, if it may be a table, each cell by itself
    (a "|" after two backslashes read both ways)."""
    yield text
    rows = text.split("\n")
    if any(re.fullmatch(r"[ |:-]*-[ |:-]*", r) for r in rows[1:]):
        for cut in (r"(?<!\\)\|", r"(?<!\\)(?:\\\\)*\|"):
            for row in rows:
                yield from re.split(cut, row)


def _link_tail(s: str, i: int) -> tuple[str, int] | None:
    """Address and end of an inline link's "(address "title")" at s[i]."""
    j = i + 1
    while j < len(s) and s[j] in " \n\t":
        j += 1
    begin, depth = j, 0
    while j < len(s) and s[j] > " " and s[j] != "\x7f":
        if s[j] == "\\" and s[j + 1:j + 2] in _PUNCT:
            j += 2
            continue
        if s[j] == "(":
            depth += 1
        elif s[j] == ")":
            if not depth:
                break
            depth -= 1
        j += 1
    if depth:
        return None
    address, k = s[begin:j], j
    while k < len(s) and s[k] in " \n\t":
        k += 1
    if k > j and s[k:k + 1] and s[k] in "\"'(":
        stop = ")" if s[k] == "(" else s[k]
        k += 1
        while k < len(s) and s[k] != stop:
            k += 2 if s[k] == "\\" else 1
        k += 1
        while k < len(s) and s[k] in " \n\t":
            k += 1
    return (address, k + 1) if s[k:k + 1] == ")" else None


def _address_ok(address: str) -> bool:
    return bool(not address or re.match(r"https?://", address, re.I)
                or re.fullmatch(r"[^/:]+\.figures/figure-\d+(-p\d+)?\.png", address))


def _broken_code(code: str) -> list[str]:
    """What is live in inline code that a reader ends early."""
    danger = r"<[A-Za-z/!?]|\[\[|!\[\[|::|(?<!\\)\]\(\s*(?!https?://)"
    return ["in code: " + code[m.start():m.start() + 30] for m in re.finditer(danger, code, re.I)]


def inline(s: str, bare: bool) -> list[str]:
    """What is live in one piece of text, read from left to right. With `bare`,
    a bare web address is a link of its own (GFM) and takes in its backticks;
    it ends at ASCII white space."""
    found: list[str] = []
    brackets: list[list] = []       # [is an image, may still open a link]
    i, last = 0, ""
    while i < len(s):
        c = s[i]
        if c == "\\" and s[i + 1:i + 2] in _PUNCT and s[i + 1:i + 2]:
            last, i = "", i + 2
            continue
        if c == "`":
            run = re.compile("`+").match(s, i).group()
            end = next((m for m in re.compile("`+").finditer(s, i + len(run)) if m.group() == run), None)
            if end:
                code = s[i + len(run):end.start()].replace("\n", " ")
                if re.match(r"[\s\ufeff]*\$?=", code):
                    found.append("query: " + code[:30])
                found += _broken_code(code)
                last, i = "", end.end()
            else:
                last, i = "", i + len(run)
            continue
        if bare and not brackets and (m := re.compile(r"(?:(?:https?|ftp)://\w|www\.)[^ \t\n\x0b\x0c<]*", re.I).match(s, i)):
            if re.search(r"(?<!\\)\[\[", m.group()):
                found.append("wikilink: " + m.group()[:40])
            if "::" in m.group():
                found.append("field: " + m.group()[:40])
            last, i = "", m.end()
            continue
        if c == "<" and re.match("[A-Za-z/!?]", s[i + 1:i + 2]):
            found.append("html: " + s[i:i + 30])
        elif c == ":" and last == ":":
            found.append("field: " + s[max(0, i - 10):i + 10])
        elif c == "[":
            if last == "[":
                found.append("wikilink: " + s[i - 1:i + 30])
            brackets.append([s[i - 1:i] == "!", True])
        elif c == "]" and brackets:
            image, usable = brackets.pop()
            if (usable or image) and s[i + 1:i + 2] == "(" and (tail := _link_tail(s, i + 1)):
                address, i = tail
                if not _address_ok(address):
                    found.append("target: " + address[:60])
                if not image:
                    for b in brackets:
                        b[1] = False
                last = ""
                continue
        last, i = c, i + 1
    return found
