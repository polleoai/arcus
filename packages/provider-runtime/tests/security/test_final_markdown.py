"""The last step on every captured text (final_markdown), and that nothing goes round it.

What it does to a text on its own; that text already inert comes back as it
was, and a second run changes nothing; that random text, read by the tests' own
reader, is inert afterwards; that its time grows with the text's length; and
that every way out of arcus goes through it: ExtractionResult (also when its
text is set later), fetch_page, fetch_x_tweet, the writer.
"""

from __future__ import annotations

import json
import random
import html
import re
import subprocess
import sys
import textwrap
import time
from urllib.parse import unquote

import pytest
import yaml

from arcus.provider_runtime import ExtractionResult, Segment, SourceMetadata, writer
from arcus.provider_runtime.providers._shared import markdown_text as mt
from arcus.provider_runtime.providers.html import _athena_fetch_page as fp

from ._reader import JS_BLANK, cut_queries, field_values, fields, formulas, formulas_in_values, formulas_when_cut, live, open_dollars

try:
    from arcus.provider_runtime.final_markdown import final_markdown
except ImportError:     # 0.13.3 and before
    def final_markdown(md: str) -> str:
        return md

ZW = "\u200b"


def _pairs(md: str) -> str:
    """Between two "$" side by side stands U+200B, also where each has its backslash."""
    return re.sub(r"\\\$(?=\\\$)", lambda m: m.group() + ZW, md)


# ── what it does ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("src, want", [
    ("<b>x</b> \\<i> \\\\<u>", "&lt;b>x&lt;/b> &lt;i> \\\\&lt;u>"),
    ("[[a]] ![[b]] [[[c", "[\\[a]] ![\\[b]] [\\[\\[c"),
    ("k:: v ::: k:\\: v", f"k:{ZW}: v :{ZW}:{ZW}: k:{ZW}: v"),
    ("<% x %> `<% y`", f"&lt;{ZW}% x %> `<{ZW}% y`"),
    ("```\n<% x %> [[a]] <b> k::v\n```", f"```\n<{ZW}% x %> [[a]] <{ZW}b> k:{ZW}:v\n```"),
    ("[a](file:///x) [b](https://x.test/) ![c](x.png)",
     "[a\\](file:///x) [b](https://x.test/) ![c\\](x.png)"),
    ("[a]: ./x\n\n[b]: https://x.test/", "[a\\]: ./x\n\n[b]: https://x.test/"),
    ("a\rb\r\nc", "a\nb\nc"),
    # inline code: a zero-width space in whatever would be live without the code
    ("`<b> </b> <!-- [[a]] ![[b]] k::v $$ %%`",
     f"`<{ZW}b> <{ZW}/b> <{ZW}!-- [{ZW}[a]] !{ZW}[{ZW}[b]] k:{ZW}:v ${ZW}$ %{ZW}%`"),
    ("`[a](b.md) [a](https://x.test/) a < b <- <<`", f"`[a]{ZW}(b.md) [a](https://x.test/) a < b <- <<`"),
    # ... and behind every backtick a query may begin, but for the last one
    ("`= x` `` $=y `` `a` = b", f"`{ZW}= x` ``{ZW} ${ZW}=y `` `a`{ZW} = b"),
    ("*a `b*`$=dv.x` c`", f"*a `b*`{ZW}\\${ZW}=dv.x` c`"),
    # a fence arcus never writes is text; a plugin's language goes
    ("> ```js\n> <b>\n> ```", "> \\```js\n> &lt;b>\n> \\```"),
    ("- [ ] ```dataviewjs\n  x\n  ```", f"- [ ] \\``{ZW}`dataviewjs\n  x\n\n  ```"),
    ("[^1]: ```dataviewjs", f"[^1\\]: \\``{ZW}`dataviewjs"),
    ("> [!note]- ```js", "> [!note]- \\```js"),
    ("x\n\n    ```\n    <b>\n", "x\n\n    \\```\n    &lt;b>\n"),
    ("x\n    ```\n    <b>\n    ```", "x\n    \\```\n    &lt;b>\n    \\```"),
    ("```dataviewjs\nx\n```", "```\nx\n```"),
    ("~~~ Python title\nx\n~~~", "~~~python\nx\n~~~"),
    # code by its indentation too: readers differ on where it ends
    ("x\n\n    ```js x\n    <% y %> <b>\n    ```", f"x\n\n    ```js\n    <{ZW}% y %> <{ZW}b>\n    ```"),
    # a code block ends with its list item
    ("- a\n\n  ```\n  <b>\n<i>", f'- a\n\n  ```\n  <{ZW}b>\n&lt;i>'),
    # right below a table, readers differ on where a list begins, and with it a fence
    ("|a|b|\n|-|-|\n2. x\n   ```\n<b>\n   ```", f'|a|b|\n|-|-|\n2\\. x\n\n   ```\n<{ZW}b>\n   ```'),
    ("[a]: https://x.test/\n-\n  ```\n<b>\n  ```", f'[a]: https://x.test/\n\\-\n  ```\n<{ZW}b>\n  ```'),
    ("|a|\n|-|\n```\n<b>\n```", f'|a|\n|-|\n\n```\n<{ZW}b>\n```'),
    ("\t|a|\n|-|\n```\n<b>\n```", f'\t|a|\n|-|\n\n```\n<{ZW}b>\n```'),
    # ... or a backtick without a partner; a block's end is written as its beginning
    ("a `` b\n```\n<b>\n```", f'a `` b\n\n```\n<{ZW}b>\n```'),
    ("```\nx\n  `````\n[[a]]", "```\nx\n```\n[\\[a]]"),
    # any white space may stand before a fence, for Live Preview
    ("\xa0```dataviewjs\n*\x0c~~~js", f'\xa0\\``{ZW}`dataviewjs\n*\x0c\\~~~js'),
    # a marker alone on its line, with code far enough in below it
    ("10.\n    ```\n    x\n\n    <b>\n    ```", f'10. {ZW}\n    ```\n    x\n\n    <{ZW}b>\n    ```'),
    # Arabic digits number no list, and a no-break space is no empty item
    ("\u0661. x\n   ```\n<b>\n   ```\n<i>", f'١. x\n   ```\n<{ZW}b>\n   ```\n&lt;i>'),
    ("x\n- \xa0\n  ```\n<b>", "x\n- \xa0\n  ```\n&lt;b>"),
    # nothing stays open in front of a code block
    ("$$\n\n```\na\n$$\n<b>\n```", f'\\$\\$\n\n```\na\n${ZW}$\n<{ZW}b>\n```'),
    ("- $$\n\n$$\n\n```\n$$\n<b>\n```", f'- \\$\\$\n\n\\$\\$\n\n```\n${ZW}$\n<{ZW}b>\n```'),
    ("$$\nx % $$\n\n```\n$$\n<b>\n```", f'\\$\\$\nx % \\$\\$\n\n```\n${ZW}$\n<{ZW}b>\n```'),
    ("100%%\n\n```\n%%\n<b>\n```", f'100\\%\\%\n\n```\n%%\n<{ZW}b>\n```'),
    ("$$a % b$$ $$c$$ $5\n```\n```", "\\$\\$a % b\\$\\$ \\$\\$c\\$\\$ \\$5\n```\n```"),
    ("cost $5 $$x$$\n```\n```", "cost \\$5 \\$\\$x\\$\\$\n```\n```"),
    ("[Read\n\n```\n]: x\n<b>\n```\n\n](https://x.test/)", f'\\[Read\n\n```\n]: x\n<{ZW}b>\n```\n\n](https://x.test/)'),
    ("[a]: https://x.test/ \"t\n```\nx\"\n<b>\n```", f'[a]: https://x.test/ \\"t\n```\nx"\n<{ZW}b>\n```'),
    # ... and no sign of maths or of a comment but what every reader must see:
    # not one in the middle of a line, not one below a line of text
    ("$$a+b$$ and $$c$$\n\n```\nx\n```", "\\$\\$a+b\\$\\$ and \\$\\$c\\$\\$\n\n```\nx\n```"),
    ("[$$](https://x.test/) a $$\n\n```\n$$\n<b>\n```", f'[\\$\\$](https://x.test/) a \\$\\$\n\n```\n${ZW}$\n<{ZW}b>\n```'),
    ("a\n$$x$$\n\n```\nx\n```", "a\n\\$\\$x\\$\\$\n\n```\nx\n```"),
    ("%% a remark %%\n\n```\nx\n```", "\\%\\% a remark \\%\\%\n\n```\nx\n```"),
    # ... nor maths that a line between its two signs ends: one that leaves the
    # list item or quote, or begins a block of its own
    ("- $$\ny\n  $$\n\n```\nx\n```", "- \\$\\$\ny\n  \\$\\$\n\n```\nx\n```"),
    ("> $$\ny\n> $$\n\n```\nx\n```", "> \\$\\$\ny\n> \\$\\$\n\n```\nx\n```"),
    ("$$\n> y\n$$\n\n```\nx\n```", "\\$\\$\n> y\n\\$\\$\n\n```\nx\n```"),
    ("- $$\n  # y\n  $$\n\n```\nx\n```", "- \\$\\$\n  # y\n  \\$\\$\n\n```\nx\n```"),
    ("$$\n\xa0\ny\n$$\n\n```\nx\n```", "\\$\\$\n\xa0\ny\n\\$\\$\n\n```\nx\n```"),
])
def test_what_is_live_becomes_text(src, want):
    want = _pairs(want)
    assert final_markdown(src) == want
    assert live(want) == [] and final_markdown(want) == want


X = "<img src=https://t.example/p.gif> ![[Private note]]"


@pytest.mark.parametrize("src", [
    f"It costs $5, see `x$ {X}`", f"*a `x* {X}`", f"_a `x_ {X}`", f"**a `x** {X}`**", f"*a `x* {X}`*",
    f"100%% and `%% {X}`", f"==a `x== {X}`", f"~~a `x~~ {X}`~~", f"## $a `b$ {X}`", f"^[a `x] {X}`",
    f"[`x](https://y.test) {X}`](https://x.test/)", f"example.com/`x {X}`", f"tel:5`x {X}`",
    "*a `b*`$=dv.pages().length` x`", "$5 `b$`=date(today)` x`",
    f"$$\n\n```\na\n$$\n{X}\n```", f"%%\n\n```\na\n%%\n{X}\n```", "$$\n\n````\na\n$$\n```dataviewjs\nx\n```\n````",
    f"[Read\n\n```\n]: x\n{X}\n```\n\n](https://x.test/)",
    f"[Read\n\n```\na[0]: https://y.test/\n{X}\n```\n\n](https://x.test/)",
    "- [ ] ```dataviewjs\n  dv.x()\n  ```", "[^1]: ```dataviewjs\n    x\n    ```", "[^1]:~~~dataviewjs\n",
    "%%\nx\n# %%```dataviewjs\n",
])
def test_what_obsidian_reads_otherwise_is_inert_too(src):
    assert live(src) != []
    assert live(final_markdown(src)) == [], ascii(final_markdown(src))


@pytest.mark.parametrize("md", [
    "[a]: https://x.test/ \"t\"\n[b](https://x.test/)\n[ ] c\n\n```\nx\n```",
    "Use `x` like this:\n```\nx\n```\nand `y`",
    "costs 5, 100%% sure, [open\n\nno code block below",
])
def test_signs_that_find_their_partner_stay(md):
    assert final_markdown(md) == md


# The block reader's small steps: a tab alone on a line ends a paragraph for Obsidian too, a
# fence's line below a table or below an item with nothing in it.
@pytest.mark.parametrize("src, want", [
    ("a\n \t\n  b", "a\n\n  b"), ("- ```\n--", "- \\```\n\n--"), ("10.\t\n2. ```\n", f"10. {ZW}\n\n2. \\```\n"),
])
def test_what_readers_take_in_two_ways_is_written_in_one(src, want):
    assert final_markdown(src) == want and final_markdown(want) == want


# On a line with a "%" between two "$", a "$" that stays would open maths for Live
# Preview that runs into the code block. In inline code the backslash would be seen.
@pytest.mark.parametrize("line", [
    "Run `awk '{print $1 \"%\" $2}'` now", "`GET /users?$filter=a%20eq%20b&$select=id`", "- (`$x % $y`), *`$x % y$`* and \"`5%`\"",
    "> see [`$x % y$`](https://b.io/) `$z`", "costs \\$5 `b$`\n`$x % y$`", "| `$x % y$` | b |\n|-|-|",
])
def test_inline_code_gets_no_backslash(line):
    assert final_markdown(f"{line}\n\n```\nx\n```") == f"{line}\n\n```\nx\n```"


# Not where Live Preview may take the code for text: one backtick read otherwise is enough.
@pytest.mark.parametrize("line", [
    "https://a.io/`a` b `$x % y$`", "www.a`a` `$x % y$`", "tel:5`a` `$x % y$`", "a ` b `$x % y$`", "[a](https://b.io/`x) ` `$x % y$`", "x \\` y `$x % y$`",
    "https://a.io/`a` b\n\n`$x % y$`", "https://a.io/?q=_`a` `$x % y$`", "> `` $x % `y$ `` a", "> `` $x % y$ ``", "$x % y$ `$a % b$`",
])
def test_a_dollar_in_code_that_a_reader_may_not_see_is_escaped(line):
    out = final_markdown(f"{line}\n\n```\nx\n```")
    assert "\\$x % " in out and "y\\$" in out and final_markdown(out) == out, ascii(out)


# "<%" however it is written: Templater reads the file, and in the reading view
# the rendered note. Undoing one thing alone must not bring it back.
FIRST = ["<", "\\<", "&lt;", "&LT;", "&#60;", "&#060;", "&#x3c;", "&#X3C;"]
SECOND = ["%", "\\%", "&percnt;", "&#37;", "&#x25;"]
BETWEEN = ["", "\u200b", "\u200c", "\u2060\ufeff"]
PLACES = {"text": "a {} b", "heading": "# a {} b", "table cell": "| a | b |\n|---|---|\n| {} | c |",
          "link label": "[a {} b](https://x.test/)", "alt text": "![a {} b](https://x.test/i.png)",
          "inline code": "a `{}` b"}


def _undone(md: str) -> list[str]:
    def entities(s: str) -> str:
        return re.sub(r"&(?:#x([0-9a-f]+)|#(\d+)|(lt|percnt));", lambda m: chr(int(m[1], 16)) if m[1] else chr(
            int(m[2])) if m[2] else {"lt": "<", "percnt": "%"}[m[3].lower()], s, flags=re.I)

    def backslashes(s: str) -> str:
        return re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", s)

    return [md, entities(md), backslashes(md), entities(backslashes(md)), backslashes(entities(md)),
            *([] if "`" in md else [md.replace(ZW, "")])]


@pytest.mark.parametrize("place", sorted(PLACES))
def test_no_spelling_of_the_templater_sign_survives(place):
    for first in FIRST:
        for second in SECOND:
            for between in BETWEEN:
                out = final_markdown(PLACES[place].format(f"{first}{between}{second}+ x %>"))
                assert not any("<%" in s for s in _undone(out)), (first, between, second, ascii(out))
                assert final_markdown(out) == out


def test_no_spelling_of_the_templater_sign_survives_in_code_or_frontmatter():
    for first in FIRST:
        for second in SECOND:
            for between in BETWEEN:
                sign = first + between + second
                assert "<%" not in final_markdown(f"```\n{sign}\n```")
                text = writer._dump_yaml_frontmatter({"title": sign})
                assert not any("<%" in s for s in _undone(yaml.safe_load(text[4:-4])["title"])[:-1]), ascii(text)


def test_text_that_shows_an_entity_stays():
    assert final_markdown("write &amp;lt;% or &amp;#60;% for it") == "write &amp;lt;% or &amp;#60;% for it"
    assert mt.unescape_md_text(mt.escape_md_text("a <% b &lt;% c")) == "a <% b &lt;% c"


INERT = [
    "", "\n", f"# T\n\ntext &lt;b> \\[\\[a\\]\\] k:{ZW}: v\n",
    f'```\n#include <{ZW}a.h>\nstd:{ZW}:x y; [[ -f z ]] `date`\n```\n',
    f'- one\n\n  ````\n  <1>\n\n  ```\n  x:{ZW}:y\n  ````\n- two\n\n  9. nine `n`\n\n     ```\n     <{ZW}deep>\n     ```\n',
    f'- - a\n\n    ```\n    <{ZW}b>\n    ```\n', f'-\n  ```\n  <{ZW}b>\n  ```\n',
    "| a | b |\n| --- | --- |\n| `x\\|y < z` | `[ q ]` |\n",
    "[l](https://x.test/a?b[]=1&c=~d|e) ![p](https://x.test/i.png) ![Figure 1](a-b.figures/figure-01-p3.png)",
    "[https://x.test/](https://x.test/) `<\u200bb>`", f'`` `<{ZW}b>` `` and ```` ``` ``{ZW}`` and `~~~`',
    "```python\nx\n```\n~~~\ny\n~~~\n", f'> quote\n>\n> - `b`\n\n```\n> <{ZW}c>\n```\n',
    "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645 \u0915\u094d\u200d\u0937 \U0001f468\u200d\U0001f469 \uf015 \U000f02dc a\u2028b\x0cc",
    "\\[[Top](https://x.test/)\\] \\[[`f[0]`](https://x.test/)\\] \\[[\\[1\\]](https://x.test/)",
    "x\n\n      ```\n      a < b [c]\n\n        d:e\n      ```\n      text\n",
    "- a|b\n--|--\nc | d\n2. x\n-\n", "| a |\n|---|\n- x\n2. y\n\n`b`\n",
    "\\$" + ZW + "\\$\\\\" + ZW + "sum_{i}\\$" + ZW + "\\$ 50% a ~ b * c _d_ \\\\(x\\\\)",
]


@pytest.mark.parametrize("md", INERT)
def test_inert_text_comes_back_as_it_was(md):
    assert final_markdown(md) == md


ATOMS = {
    "blocks": ["\n", "\n", "\n\n", "  ", "    ", "- ", "-", "1. ", "2. ", "> ", "```", "```\n", "```dataviewjs\n",
               "~~~\n", "# ", "---", "===", "<i>", "[[n]]", "x", "|", "|-|", "\n|-|-|\n", "`", "=", "\t", "\r"],
    "inline": ["`", "``", "[", "]", "](", "![", "(", ")", '"', "\\", "https://x.test/", " ", "<i>", "[[n]]", "x",
               "|", "\\|", "\n", "=", "$=", "\n|-|-|\n", "::", ":", "\\:", "&colon;", "&#058", "%%c%%", "<%", "file:x", ZW, "\ufeff", "&lt;"],
    "obsidian": ["\n", "\n", "\n\n", "$", "$$", "$$\n", "%%", "%%\n", "==", "*", "_", "~~", "`", "``", "```\n", "```js\n", "- ",
                 "> ", "[^1]: ", "- [ ] ", "[a]: https://x.test/", "[", "]: ", "](", ")", '"', "<i>", "[[n]]", "x", " ", "    ", "<%", "$="],
    # white space and digits that are none for Markdown
    "wide": ["\n", "\n", "\n\n", "  ", "   ", "- ", "-", "2. ", "\u0661. ", "\u0662) ", "\xa0", "\u3000", "\x0b", "\x0c", "\x85",
             "\x1c", "\u2028", "> ", "```", "```\n", "<i>", "[[n]]", "x", "|", "\n|-|-|\n", "`", "https://x.test/", "[a]: https://x.test/"],
}


@pytest.mark.parametrize("kind", sorted(ATOMS))
def test_random_text_is_inert_afterwards_and_twice_is_once(kind):
    rnd = random.Random(20261225)
    was_live = 0
    for _ in range(4000):
        src = "".join(rnd.choices(ATOMS[kind], k=rnd.randint(3, 18)))
        out = final_markdown(src)
        assert live(out) == open_dollars(out) == formulas_when_cut(out) == [], (ascii(src), ascii(out))
        assert final_markdown(out) == out, ascii(src)
        was_live += bool(live(src))
    assert was_live > 1000      # the reader does see something


# ── its time ─────────────────────────────────────────────────────────────────

HOSTILE = {
    "backticks": "'` ' * (N // 2)", "backtick runs": "' '.join('`' * i for i in range(1, int((2 * N) ** 0.5)))",
    "brackets": "'[' * N", "links": "'[a](' * (N // 4)", "open links": "'[`](' * (N // 4)",
    "titles": "'[a](b \"' * (N // 7)", "addresses": "'https://x.test/`' * (N // 16)",
    "lists": "'- ' * (N // 2)", "deep list": "''.join('  ' * i + '- a\\n' for i in range(int(N ** 0.5)))",
    "blank lines in a deep list, quoted": "'> ' + '- ' * (N // 4) + 'a\\n' + '>\\n' * (N // 4)",
    "signs": "'$ $$ ' * (N // 5) + '\\n```\\n'", "signs a line": "('$$ a\\n%%\\n' * (N // 8)) + '```\\n'",
    "open brackets": "'[a\\n' * (N // 3) + '```\\n'", "definitions with titles": "'[a]: https://x (b\\n' * (N // 18) + '```\\n'",
    "blank lines in a deep list": "'- ' * (N // 4) + 'a' + '\\n' * (N // 2)",
    "quotes": "'> ' * (N // 2)", "quoted lists": "'> - ' * (N // 4)", "fences": "'```\\n' * (N // 4)",
    "indented fences": "'x\\n\\n' + '      ```a\\n' * (N // 11)",
    "definitions": "'[a\\n' * (N // 3)", "backslashes": "'\\\\\\\\`' * (N // 3)", "queries": "'`=` ' * (N // 4)",
    "words behind maths in an indented line": "'    $a$ ' + 'b$ =' * (N // 4)", "mail in an indented line": "'    $' + 'a@$=' * (N // 4)",
    "maths ends in a line": "'$$    =' * (N // 7)", "lines below a definition": "'[a]: b\\n' + '\"=\\n' * (N // 3)",
    "addresses below a definition": "'[a]: b\\n' + 'https://a]=_= =' * (N // 15)", "a definition's long address": "'[a]: https://' + '(b)=' * (N // 8) + '(=' * (N // 4)",
    "comments and brackets": "'%%[' * (N // 3) + '='", "comments and blanks": "'%%  ' * (N // 4) + '='", "a long number": "'1' * N + '.  ='", "numbers": "'12345678901. ' * (N // 13) + '='",
    "names that don't end": "('[a]' * 50 + '\\n') * (N // 151)", "one long name": "'[' * N + ']:='",
    "names": "('[' * 50 + ']:\\n') * (N // 53)", "titles without an end": "'[a]: b ' + '\"   ' * (N // 4)",
    "addresses in one word": "']:https://' * (N // 10) + ' \"t\\n```\\n'", "titles in one word": "']:https://\\xa0\"' * (N // 12) + '\\n```\\n'",
    "a line of titles": "']: https://a\\xa0\" ' * (N // 14) + '\\n```\\n'", "a line of ends": "']: https://a \"' + '\\\\\"' * (N // 3) + '\\n```\\n'",
    "blanks before titles": "(']:https://a' + ' ' * 50) * (N // 63) + '\\n```\\n'", "subscripts": "'x[0]:\\n' * (N // 6)",
    "colons": "':' * N", "colons as entities": "'&colon;' * (N // 7)", "zeros in an entity": "'&#' + '0' * N", "zeros in many": "'&#0' * (N // 3)", "colons in addresses": "'](https://a::b' * (N // 14)",
    "colons in code": "'```\\n' + 'a::' * (N // 3)", "codes with dollars": "'`$a` % ' * (N // 7) + '\\n```\\n'", "codes in one word": "'`$%a`/' * (N // 6) + '$\\n```\\n'", "lines of codes": "'`$%a$` b\\n' * (N // 9) + '```\\n'",
    "closed brackets": "'- [x] ' * (N // 6) + '[a\\n```\\n]: x'", "blanks in a fence": "'```\\n' + '    =' * (N // 5)", "long words in a fence": "'```\\n' + '](aaaaaaaa' * (N // 10)",
    "table": "'|a|b|\\n|-|-|\\n' + '`|' * (N // 2)", "targets": "'](   ' * (N // 5)",
    "percents in a link": "'[a](https://x.test/' + '%' * N + 'a$)'", "percents in an address": "'https://x.test/' + '%' * N + 'a$ b'", "percents and dollars in an address": "'[a](https://x.test/' + '%$' * (N // 2) + ')'",
    "dollars in a link": "'[a](https://x.test/' + '$' * N + ')'", "backslashes in an address": "'https://x.test/' + '\\\\' * N + 'a$ b'", "ampersands in a link": "'[a](https://x.test/' + '&$' * (N // 2) + ')'",
    "dollars": "'$' * N", "dollars in code": "'```\\n' + '$' * N + '\\n```'", "backslashes in code": "'```\\n$' + '\\\\' * N + 'a $\\n```'", "primes in code": "'```\\n$' + \"b':\" * (N // 3) + '$\\n```'",
    "primes and no colon": "'```\\n$:' + \"'\" * N + '$\\n```'", "primes and blanks": "'```\\n$' + \"' \" * (N // 2) + '$\\n```'", "quote signs": "'`$' + '>' * N + '$`'",
    "a colon and blanks in code": "'```\\n$:' + ' ' * N + 'x$\\n```'", "colons and blanks in code": "'```\\n$' + ':  ' * (N // 3) + '$\\n```'", "commands in code": "'```\\n$' + '\\\\a' * (N // 2) + '$\\n```'",
    "blanks behind a deep line": "'    a@b=' + ' ' * N", "blanks behind a deep line in code": "'```\\n    a@=' + '\\xa0' * N + '\\n```'",
    "paragraphs with dollars": "'$\\n>\\n' * (N // 4)", "blanks and dollars": "'`$ ' * (N // 3)", "percents and dollars in code": "'`$%`' * (N // 4) + '\\n```\\n'",
}
SIZE = 2_000_000    # characters
LIMIT = 40          # seconds of processor time; the slowest takes 3 here
MEMORY = 1500       # MB, the whole process; the hungriest takes 400 here


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_the_last_step_is_linear(name):
    code = textwrap.dedent(f"""
        import resource, sys, time
        from arcus.provider_runtime.final_markdown import final_markdown
        def cost(N):
            s = {HOSTILE[name]}
            t = time.process_time(); final_markdown(s); return time.process_time() - t
        small, large = cost({SIZE} // 8), cost({SIZE})
        assert large < {LIMIT}, large
        assert large < 24 * max(small, 0.05), (small, large)     # 8 times the text; 64 if quadratic
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (2 ** 20 if sys.platform == "darwin" else 2 ** 10)
        assert peak < {MEMORY}, peak
    """)
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-600:]


# A page's first line or a deck's title goes the other way as a whole, before it is cut.
WRITTEN = {
    "marks behind primes": "('\\'' + ZW) * (N // 2)", "marks behind colons": "(':' + ZW) * (N // 2)", "marks, then blanks": "('\\'' + ZW) * (N // 4) + ' ' * (N // 2)", "marks, then a comment": "('\\'' + ZW) * (N // 2) + '%%'",
    "primes, written": "final_markdown('$' + '\\'' * (N // 2) + ':$')", "primes and blanks, written": "final_markdown('$' + '\\' ' * (N // 3) + ':$')", "colons, written": "final_markdown('$' + ': ' * (N // 4) + '$')",
    "escapes, written": "final_markdown('$' + '\\\\:' * (N // 3) + '$')", "dollars, written": "final_markdown('$' * (N // 3))", "quote signs, written": "final_markdown('$' + '>' * (N // 2) + ':$')",
    "backslashes and a comment": "':' + ZW + '\\\\' * N + '%'", "backticks, written": "final_markdown('$' + '`' * (N // 2) + ':$')",
}


@pytest.mark.parametrize("name", sorted(WRITTEN))
def test_the_way_back_is_linear(name):
    def cost(N):
        s = eval(WRITTEN[name], {"N": N, "ZW": ZW, "final_markdown": final_markdown})
        start = time.process_time()
        mt.unescape_md_text(s)
        return time.process_time() - start
    small, large = cost(50_000), cost(400_000)
    assert large < 5 and large < 24 * max(small, 0.01), (small, large)          # 8 times the text; 64 if quadratic


# ── no way round it ──────────────────────────────────────────────────────────

BAD = "<b> [[n]] k:: v <% x %>"


def _result(text: str = "x", segments=(), **kw) -> ExtractionResult:
    return ExtractionResult(
        status="success", kind="text", extractor_detail=kw.get("detail", {}),
        metadata=SourceMetadata(source=kw.get("source", "s"), source_id="s", title=kw.get("title", "T"), slug="t",
                                author=kw.get("author")),
        text=text, segments=list(segments), extracted_at="2026-01-01T00:00:00+00:00")


def test_a_result_holds_only_inert_text():
    r = _result(BAD, [Segment(1, 2, BAD), Segment(3, 4, "fine")])
    assert live(r.text) == [] and [live(s.text) for s in r.segments] == [[], []]
    assert (r.segments[0].start_ms, r.segments[0].end_ms, r.segments[1].text) == (1, 2, "fine")


def test_text_set_later_goes_through_the_last_step_too():
    r = _result()
    r.text, r.segments = BAD, [Segment(0, 0, BAD)]
    assert live(r.text) == [] and live(r.segments[0].text) == []


def test_the_writer_runs_it_again(tmp_path):
    r = _result(BAD, title=f"{BAD}\n\n```dataviewjs\nx\n```")
    r.segments.append(Segment(0, 0, BAD))       # in place: no assignment sees it
    r.__dict__["text"] = BAD
    md, js = writer.write_success(tmp_path, "t", r)
    note, payload = md.read_text(encoding="utf-8"), json.loads(js.read_text(encoding="utf-8"))
    assert "<%" not in note and live(note.split("---\n", 2)[2]) == []
    assert live(payload["text"]) == [] and live(payload["segments"][0]["text"]) == []


def test_fetch_page_returns_inert_text(monkeypatch):
    entry = {"url": "https://x.test/v", "kind": "mp4", "md": BAD, "title": "<% plain %>"}
    monkeypatch.setattr(fp, "_run_guarded", lambda *_a: fp.PageText(BAD, [entry], [dict(entry)]))
    got = fp.fetch_page("https://x.test/")
    assert isinstance(got, fp.PageText) and live(got) == []
    assert live(got.videos[0]["md"]) == [] and live(got.audio[0]["md"]) == []
    assert got.videos[0]["title"] == "<% plain %>"      # plain text, for the metadata
    monkeypatch.setattr(fp, "_run_guarded", lambda *_a: BAD)
    assert live(fp.fetch_page("https://x.test/")) == []
    monkeypatch.setattr(fp, "_run_guarded", lambda *_a: None)
    assert fp.fetch_page("https://x.test/") is None


def test_fetch_x_tweet_returns_inert_text(monkeypatch):
    monkeypatch.setattr(fp, "_run_guarded", lambda *_a: {"text": BAD, "images": ["i"]})
    got = fp.fetch_x_tweet("https://x.com/a/status/1")
    assert live(got["text"]) == [] and got["images"] == ["i"]


# ── frontmatter ──────────────────────────────────────────────────────────────

def mt_values(value):
    if isinstance(value, dict):
        return {mt_values(k): mt_values(v) for k, v in value.items()}
    if isinstance(value, list):
        return [mt_values(v) for v in value]
    if not isinstance(value, str):
        return value
    return re.sub(r"<(?=\\*%|[A-Za-z/!?])", "<" + ZW, value.replace("\\", "\\" + ZW)).replace("[[", "[" + ZW + "[").replace("\x85", "")


VALUES = ["<% x %>", "a <%* tR %> b: c", "'<%' \"<%\"", "\\<% \\\\<%", "a\n<% b\n\n---\n<%", "<%<%<<%", "<% " + "w " * 90,
          "\u2028<%\x85\t<%", "- <%", "x" * 200 + "<%" + "y" * 200, "<", "%>", "< %", "plain", "yes", "1", "[[n]]", ""]


@pytest.mark.parametrize("value", VALUES)
def test_frontmatter_reads_back_and_has_nothing_to_run(value):
    data = {"title": value, "n": 3, "none": None, value + "k": [value, {"k": value, value + "2": [value]}]}
    text = writer._dump_yaml_frontmatter(data)
    assert "<%" not in text
    assert text.startswith("---\n") and text.count("\n---\n") == 1
    read = yaml.safe_load(text[4:text.index("\n---\n")])
    assert read == mt_values(data)
    # A tool that rewrites the properties doesn't bring it back.
    assert "<%" not in yaml.safe_dump(read, allow_unicode=True)


# Dataview draws a property's value as Markdown when a table shows it: page text
# there (title, author, address, an error's text) must be as inert as in the body.
DRAWN = [f"{X}", "![[Private note]]", "[[n]]", "`= dv.x()`", "`$=dv.x()`", "a `` $= x ``", "[a](javascript:alert(1))",
         "![a](file:///etc/passwd)", "k:: v", "<iframe src=https://t.example/></iframe>", "%% x", "$$ x",
         "a\n\n```dataviewjs\ndv.x()\n```", "a\n\n~~~dataview\nlist\n~~~", "[a]: ./x"]


@pytest.mark.parametrize("value", DRAWN, ids=ascii)
def test_a_property_that_a_table_draws_is_inert(value, tmp_path):
    r = _result(title=value, author=value, source=value, detail={"k": value, "l": [value]})
    md, js = writer.write_success(tmp_path, "t", r)
    front = yaml.safe_load(md.read_text(encoding="utf-8").split("---\n")[1])
    for got in (front["title"], front["author"], front["source"], front["extractor_detail"]["k"],
                front["extractor_detail"]["l"][0]):
        assert live(got) == [], ascii(got)
        assert got.replace(ZW, "") == value.replace(ZW, "")     # nothing else is changed
        assert writer._note_value(got) == got
    assert json.loads(js.read_text(encoding="utf-8"))["metadata"]["title"] == value      # the JSON keeps it
    writer.write_failure_stub(tmp_path, slug="f", source=value, source_id=value, kind="html", title=value,
                              exit_code=1, extractor_attempted=["x"], error=value)
    front = yaml.safe_load((tmp_path / "f.md").read_text(encoding="utf-8").split("---\n")[1])
    for key in ("source", "source_id", "title", "error"):
        assert live(front[key]) == [], (key, ascii(front[key]))


# ── no formula from a source is drawn ────────────────────────────────────────

# The first two act on version 8: MathJax writes "::", then Dataview reads the note.
FORMULAS = ["(see $: :$ ![[Note]])", "$\\def\\x#1#2{\\text{(k#1#1 !#2#2Note]])}}\\x:[$", "$\\def\\x#1#2{\\text{(k#1#1 #2=q#2)}}$ and $\\x:`$",
            "$$\\newcommand\\x[2]{\\begin{(k#1#1 !#2#2N]])}}\\x:[$$", "$x$", "$$x$$", "$5 and $6", "5 $", "$", "$$", "$$$x$$$", "$a % b$", "a$b$c", "$\\ce{A : : B}$", "$\\\\$x$",
            # MathJax drops U+00A0; a line with a tab ends no paragraph for "$"; "$$" needs no partner
            "$:\u00a0:$", "$: \u00a0 :$", "$a\n\t\n: :$", "$: :\n \t\nb$", "$a\n>\t\n\\x:$", "$$\n\\x: :", "$$: :\n\nb", "$$\\x: :$", "$$: :\\$\\$", "$:\x0b:$", "$:\x85:$", "$:\u3000:$"]
TEXT_PLACES = ["{}", "- {}", "- [ ] {}", "> {}", "# {}", "| {} | b |\n|-|-|\n| c | {} |", "[{}](https://a.io)", "![{}](https://a.io/i.png)", "[t](https://a.io \"{}\")", "[t]: https://a.io '{}'",
               "[^1]: {}", "a ^[{}] b", "> [!note] {}\n> b", "[a {}", "*a {}", "==a {}", "%%a {}", "`a {}", "`a` {} `b`", "\\\\{}", "a\n\n$$\n{}\n$$\n\n```\nx\n```", "$$\n\n{}"]


@pytest.mark.parametrize("place", TEXT_PLACES, ids=ascii)
def test_no_formula_is_drawn(place):
    for formula in FORMULAS:
        src = place.replace("{}", formula)
        out = final_markdown(src)
        assert open_dollars(out) == formulas(out) == [] and final_markdown(out) == out, (ascii(src), ascii(out))
        assert open_dollars(final_markdown(mt.sanitize_markdown(src))) == [], ascii(src)


def test_an_escaped_dollar_stays():
    for md in ("\\$5 and \\$6", "a \\\\\\$ b", "costs 5 €", "`$x$` and `$HOME`"):
        assert final_markdown(md) == md
    assert final_markdown("a \\\\$ b \\$") == "a \\\\\\$ b \\$"


# Should a reader take code for text, no command works between two "$", and no two colons
# meet; a macro from an earlier formula is a command too. Elsewhere code stays as it is.
@pytest.mark.parametrize("around", ["`{}`", "``{}``", "```\n{}\n```", "~~~tex\na\n{}\nb\n~~~", "- a\n\n  ```\n  {}\n  ```", "x\n\n    {}", "x\n\n    ```\n    {}\n    ```", "a `$` {} `$`",
                                    "```\n$$\n```\n{}\n\n```\n$$\n```"], ids=ascii)
def test_no_formula_works_that_only_a_lost_code_block_shows(around):
    for formula in FORMULAS:
        out = final_markdown(around.replace("{}", formula))
        assert formulas(out) == [] and final_markdown(out) == out, (formula, ascii(out))


# Both parsers, asked: a line of spaces ends what one "$" begins, and a quote's ">" where
# it is one. Behind four spaces it is text, so arcus takes no line with a ">" for an end.
@pytest.mark.parametrize("line", ["    >", "      > >", ">", "\t", " \t", "\t\t", ">\t", "> \t", "\x85", "x"], ids=ascii)
@pytest.mark.parametrize("block", ["```\n$a\n{}\n\\x: :$\n```", "> ```\n> $a\n> {}\n> \\x: :$\n> ```", "- ```\n  $a\n  {}\n  \\x: :$\n  ```", "x\n\n    $a\n    {}\n    \\x: :$"], ids=ascii)
def test_what_ends_no_formula(block, line):
    out = final_markdown(block.replace("{}", line))
    assert formulas(out) == open_dollars(out) == [], ascii(out)
    if block.startswith("```"):         # elsewhere "$" is escaped, a reader may not see such a block
        assert f"\\{ZW}x:{ZW} {ZW}:$" in out, ascii(out)


@pytest.mark.parametrize("between", [chr(n) for n in (*range(9, 14), 32, 0x85, 0xA0, 0x1680, 0x2002, 0x2009, 0x2028, 0x202F, 0x205F, 0x3000, 0xFEFF, 0xAD)] + ["", " \u00a0", "\u00a0\n", "\n>\t"], ids=ascii)
def test_no_blank_joins_two_colons(between):
    out = final_markdown(f"```\n$k:{between}:$\n```")
    assert out.startswith(f"```\n$k:{ZW}") and (not between or f"{ZW}:$" in out) and formulas(out) == [] and final_markdown(out) == out, ascii(out)


# One "$$" in code that a reader takes for text would make a formula of the rest.
@pytest.mark.parametrize("src", ["`$$`", "```\necho $$ $$$\n```", "x\n\n    $$", "- a\n\n  ```\n  $$\n  ```", "`` $$ ` ``"], ids=ascii)
def test_no_two_dollars_stay_side_by_side(src):
    out = final_markdown(src + "\n\na: : b\n")
    assert "$$" not in out and formulas(out) == open_dollars(out) == [] and final_markdown(out) == out, ascii(out)


# MathJax 4.1.3 writes the source of "{k:b':z}" as "{k::z}": the sign that carries the
# prime is gone, and so is a comment. So a sign between two colons is no wall, and one
# U+200B isn't either, but right before the second colon.
@pytest.mark.parametrize("between", ["b'", "'", "''", "a b' ", "/'", "\\$'", "{b}'", "]'", "\u200b'", "x\n'", "b\u2019", "%\n", "%b\n ", "_a%\n\u3000", "\u2019''"], ids=ascii)
def test_no_prime_joins_two_colons(between):
    src = "${k:" + between + ":z}$"
    for out in (final_markdown(f"```\n{src}\n```"), writer._note_value(src.replace("\n", " "))):
        assert out[out.rindex(":") - 1] == ZW, ascii(out)
    assert formulas(final_markdown(f"```\n{src}\n```")) == []


# athena's three ways round the backslash: a link in a footnote, a link that is cut by
# emphasis from before it, and a list item shown by itself. The "$" is a sign like any
# other there, so in text nothing works between two of them either.
AROUND = ["[[[^1]:\n\\$\\$\n\\$[[a \\$: :\\$ b]]\\$[[\\$: :$", "See *a [[x* {}]] b", "See _a [[x_|{}]] b", "See ==a [[x== {}]] b", "See ~~a [x~~](https://a.io/{}) b", "**a [x** t](https://a.io \"{}\")", "%%a [[x%% {}]]",
          "`a [[x` {}]]", "<b>a [[x</b> {}]]", "[a [[x](https://a.io) {}]]", "- a\n  - (see\nx{}\nx$", "- a\n    - b\n      - (k\nabc\\{}", "[a][^1]\\{}", "[a][^1]\\$x: `: b$`", "`$x: ` : b\\$", "https://a.io/$: : b\\$",
          "[t](https://a.io/$x): : b$", "\\$x: [t](https://a.io \": b$\")", "`$\\def\\x#1{(k#1#1 v)}` \\\\x:\\$", "{}", "- {}", "> {}", "| {} | b |\n|-|-|", "# {}", "[^1]: {}"]


@pytest.mark.parametrize("around", AROUND, ids=ascii)
def test_no_formula_works_without_its_backslash(around):
    for formula in ("$: :$", "$:\u00a0:$", "$x{k:b':z}$", "$\\def\\x#1{(k#1#1 v)}\\x:$", "$$ : :", "$a$ : : $b$", "$: \n  :$"):
        src = around.replace("{}", formula)
        for out in (final_markdown(src), final_markdown(mt.sanitize_markdown(src)), final_markdown(mt.escape_md_text(src))):
            assert formulas(out) == formulas(re.sub(r"\\+(?=\$)", "", out)) == open_dollars(out) == [] and final_markdown(out) == out, (ascii(src), ascii(out))


# Two layers: a backslash before every "$" in text, and nothing that works between two
# "$" (_break_formulas). Each is taken away here and the other asked alone. The places
# are those where Obsidian sees text and arcus inline code, or the other way round.
LOST = ["(see *a `b* {}` c)", "(see _a `b_ {}` c)", "**a `b** {}`", "==a `b== {}`", "~~a `b~~ {}`", "[a `b](https://a.io) {}`", "**`**{}`", "[`](https://a.io) {}`", "![`](https://a.io) {}`", "==`=={}`", "a[^`]{}`", "[[`]]{}`",
        "`{}`", "{}", "- {}", "- a\n  - {}", "> {}", "- > {}", "x[^1]\n\n[^1]: {}"]
ENDS = ["    >", "      >", "    >>", "    > >", "            >", ">", "   >", "a", "\t", ">\t"]


@pytest.mark.parametrize("place", LOST, ids=ascii)
def test_the_second_layer_holds_alone(place):
    for end in ENDS:
        for formula in ("$x\n@\n: :$", "$: :\n@\nx$", "$k:\n@\n: v$", "$\\def\\x#1#2{\\text{(k#1#1 !#2#2N]])}}\n@\n\\x:[$", "$x$\n@\n$: :$"):
            for src in (place.replace("{}", formula.replace("@", end)), place.replace("{}", formula.replace("@", end).replace("\n", "\n    "))):
                for out in (final_markdown(src), final_markdown(mt.sanitize_markdown(src))):
                    alone = re.sub(r"\\+(?=\$)", "", out).replace("%24", "$")
                    assert formulas(out) == formulas(alone) == formulas(alone.replace("`", "")) == [] and final_markdown(out) == out, (ascii(src), ascii(out))


def test_the_first_layer_alone(monkeypatch):
    """It holds in text. It doesn't where arcus sees inline code and Obsidian text: a
    backslash would show in real code, and no invisible sign keeps a "$" from opening
    a formula. There the second layer is the only one."""
    monkeypatch.setattr(sys.modules[final_markdown.__module__], "_break_formulas", lambda md: md)
    for place in TEXT_PLACES:
        for formula in FORMULAS:
            assert open_dollars(final_markdown(place.replace("{}", formula))) == [], (place, formula)
    assert "`b* $x: :$`" in final_markdown("(see *a `b* $x: :$` c)")


# A user's query joins properties: 'title + " by " + author'. A formula may begin in one,
# work in the next, which has no "$", and end in the third.
@pytest.mark.parametrize("values", [("(see $:", ":$ ![[N]])"), ("$\\def\\x#1{(k#1#1 v)}\\x:", "Ann$"), ("A $5 deal", "\\def\\x#1{(k#1#1 v)}\\x:$"), ("A$", "\\def\\x#1{(k#1#1 v)}\\x:", "B$"),
                                    ("$", ": :", "$"), ("$x:", ":", "$"), ("$", "a:", ": $"), ("$x{k:", "b' :z}", "$"), ("$x{k:b", "\u2019:z}", "$"), ("$", "a: ", " \u00a0: b", "$")], ids=ascii)
def test_no_formula_works_in_joined_properties(values):
    notes = [writer._note_value(v) for v in values]
    for between in ("", " ", " by ", ", ", " - ", " ("):
        assert formulas("$" + between.join(notes).replace("$", "S") + "$") == [], ascii(notes)
    assert [n.replace(ZW, "") for n in notes] == list(values) and [writer._note_value(n) for n in notes] == notes


def test_what_that_costs_in_a_property():
    for v in ("A talk: part 2", "10:30: the start", "https://a.io:8080/x?a=b:c", "It's 5: a", "(1): b", "\"a\": b", "Costs $5: why?", "a/b & c, 50% off!"):
        assert writer._note_value(v) == v
    assert writer._note_value("Titre : suite") == f"Titre {ZW}: suite"


# A reader takes a quote's ">" away at a line's beginning, so it is nothing between two
# colons: in inline code over two lines, in a fence, in text, nested, in a list, in a callout.
QUOTED = ["> `{}`", "> {}", "> ```\n> {}\n> ```", "- > {}", "- > ```\n  > {}\n  > ```", "> [!note] a\n> {}", "> [!note]- `{}`", "> - {}", "[^1]: > {}", "1. > `{}`"]


@pytest.mark.parametrize("around", QUOTED, ids=ascii)
@pytest.mark.parametrize("mark", [">", "> ", ">>", "> >", " >", "  > > ", ">\t", "> > >", ""], ids=ascii)
def test_a_quotes_sign_between_two_colons_is_nothing(around, mark):
    for formula in ("$x{k:b'\n@:z}$", "$k:\n@: v$", "$k:%x\n@: v$", "$k: \n@\n@: v$", "$k\u2019:'\n@\\: v$", "$a:\n@b'\n@:c$"):
        out = final_markdown(around.replace("{}", formula.replace("@", mark)))
        assert formulas(out) == open_dollars(out) == [] and final_markdown(out) == out, ascii(out)
        drawn = re.sub(r"(?m)^[ \t>-]*", "", out)              # without what stands at a line's beginning
        for part in drawn.replace("\\", "").split("\n\n"):           # an empty line ends a formula
            assert not re.search(r"[:'\u2019][^!-=?-~\u200b]*:", part), ascii(out)


CUT = ["$k:\n: v$", "$k:%x\n: v$", "$k:\nab: v$", "$k: \nabcd: v$", "$x{k:b'\nab:v}$", "$x{k:b'%x\nabc:v}$", "$k:%\n x: v$", "ab$k:%x\nab: v\nab$", "$k:'\nx\u2019\nab: v$", "$k:>\n> ab: v$", "$k:`\nx`: v$", "$k:\n%x\n%\nx: v$",
       # lines that a cut takes whole, or all but a comment or a tab
       "ab$x{k:b'\nab%x\nab:v}$", "ab$x{k:b\u2019\nab\t\nab%\nab: v}$", "$x{k:\nab\nab\nab\nab:v}$", "$k:\nab\u00a0\nab: v$", "abc$x{k:b'\nabc%x\nabc'\nabc\t\nabc:v}$", "a$x{k:b'%\na%x y\na:v}$"]


@pytest.mark.parametrize("around", ["- {}", "- a\n  - {}", "- a\n  - b\n    - (see\n{}", "> - {}", "- `{}`", "- a\n\n  ```\n  {}\n  ```", "{}"], ids=ascii)
@pytest.mark.parametrize("formula", CUT, ids=ascii)
def test_no_formula_works_in_an_item_whose_lines_are_cut(formula, around):
    for indent in ("", "  ", "    "):
        out = final_markdown(around.replace("{}", formula.replace("\n", "\n" + ("> " if around[0] == ">" else "") + indent)))
        assert formulas_when_cut(out) == formulas(out) == [] and final_markdown(out) == out, ascii(out)


# Live Preview, with a backtick open from above (arcus breaks those, but isn't to rely
# on it): the emphasis of the name ends in the address, and a piece begins behind it.
@pytest.mark.parametrize("sign", ["*", "_"])
def test_no_piece_begins_in_a_definitions_own_address(sign):
    for name in (sign, sign + "a", f"a{sign}b"):
        out = final_markdown(f"[q]: https://q.test/\n[{name}]: https://a.test/x{sign}=dv.y")
        assert out == f"[q]: https://q.test/\n[{name}]: https://a.test/x%{ord(sign):02X}=dv.y"
    assert final_markdown("[a]: https://a.test/?a_b=1&b[]=2&c==") == "[a]: https://a.test/?a_b=1&b[]=2&c=="


def test_where_the_mark_stands():
    # a line of spaces ends a paragraph: nothing is between two "$" here; a line with a ">" may not end one
    assert final_markdown("`$a\\nb`\n  \n`c\\nd $e`") == "`$a\\nb`\n  \n`c\\nd $e`"
    assert final_markdown("> `$a\\nb`\n>\n> `c\\nd $e`") == f"> `$a\\{ZW}nb`\n>\n> `c\\{ZW}nd $e`"
    # an escaped colon behind a sign that stays: a mark behind the backslash would show it
    assert final_markdown("\\$5 a\\: b \\$6") == "\\$5 a\\: b \\$6"
    # only backslashes between two colons
    assert final_markdown("```\n$k:\\\\:v$\n```") == f"```\n$k:{ZW}\\\\:v$\n```"
    assert formulas(final_markdown("```\n$k:\\\\:v$\n```")) == []
    # without two "$" no formula is near, the command that makes a link is broken all the same
    assert writer._note_value("\\href{file:///x}{y}") == f"\\{ZW}href{{file:///x}}{{y}}"


def test_what_a_cut_costs():
    for md in ("```sh\necho \"$a:\"\necho $b\n```", "```sh\n$a # x: y\nb: c $d\n```", "`$a:$b`"):
        assert final_markdown(md) == md, ascii(final_markdown(md))
    assert final_markdown("```\n$a:\n  b: $c\n```") == f"```\n$a:{ZW}\n  b: $c\n```"
    assert final_markdown("```\n$a:\n  b $c\n```") == "```\n$a:\n  b $c\n```"


def test_what_the_second_layer_costs_in_text():
    for md in ("Cost \\$5 or \\$6: a, b: c", "it's \\$5: see http://h.io:8080/ and https://a.io \\$6", "| Plan | \\$ |\n| :--- | ---: |\n| \\$5: a | it's |", "[a](https://a.io): \\$5 [b]: c \\$6", "\\$5 \\[\\[Cost \\$5\\]\\]"):
        assert final_markdown(md).replace("\\]", "]").replace("\\[", "[") == md.replace("\\]", "]").replace("\\[", "["), ascii(final_markdown(md))
    assert final_markdown("\\$5 : a : b \\$6") == f"\\$5 {ZW}: a {ZW}: b \\$6"


def test_colons_apart_stay_as_they_are():
    for md in ("```sh\nx=$a # b: c: d\ny=$z\n```", "```sh\necho \"$H:$P:x\"\n```", "`$a: b: c$`"):
        assert final_markdown(md) == md, md
    assert final_markdown("```\n$x ? 1 : 2; a: $y\n```") == f"```\n$x ? 1 {ZW}: 2; a: $y\n```"


def test_a_colon_between_dollars_that_does_no_harm_stays():
    for md in ("`$a` [t](https://a.io/) https://b.io `$b`", "| `$a` | b |\n|:-:|:--|\n| `$b` | c |", "`$HOME:$PATH`", "```sh\nx=$a # b: c\ny=$z\n```"):
        assert final_markdown(md) == md, md


# Both parsers, asked: such a "$" stands in the middle of a formula, it ends none.
@pytest.mark.parametrize("middle", [" $", "\t$", "$5", "\u00a0$", "\\\\$", " $$ ", "\n$", "\u3000$x", "a$7"], ids=ascii)
def test_a_dollar_that_ends_no_formula(middle):
    out = final_markdown(f"```\n${{k:b{middle}':z}}$\n```")
    assert f"{ZW}:z" in out and formulas(out) == [], ascii(out)


def test_what_the_second_layer_costs():
    assert final_markdown("```sh\nx=\"$a\\n$b\"\n```") == f"```sh\nx=\"$a\\{ZW}n$b\"\n```"
    assert final_markdown("`$a\\tb$`") == f"`$a\\{ZW}tb$`"
    for md in ("```sh\necho \"$HOME\\n\"\n```", "```sh\na='\\n'\nb=$x\n\nc=\"$y\"\n```", "```php\n$a = $b['x']; // : 1\n```", "`$HOME/\\n`", "```\nC:\\new\n```", "`\\n` costs `$x`"):
        assert final_markdown(md) == md, md


@pytest.mark.parametrize("value", FORMULAS)
def test_no_property_draws_a_formula(value):
    out = writer._note_value(value)
    assert out.replace(ZW, "") == value.replace("\x85", "") and writer._note_value(out) == out
    assert formulas_in_values(f"---\nk: {json.dumps(out)}\n---\n") == []
    url = "https://x.test/odata?$filter=a:b&$select=c"
    assert writer._note_value(url).replace(ZW, "") == url and writer._note_value(url).startswith("https://x.test/odata?$filter=a")


def test_a_formula_from_pandoc_stays_whole():
    src = "Cost \\$5, $\\{x\\}\\_\\\\$ and\n\n$$\\{a\\}$$ \\*b\\*"
    assert mt.decode_tool_markdown(src, "pandoc") == "Cost $5, $\\{x\\}\\_\\\\$ and\n\n$$\\{a\\}$$ *b*"


# Shown with a value, a dashboard draws it: the "[[" is spelled with entities.
def test_a_property_embeds_no_note_with_a_formula():
    out = writer._note_value("(see $: :$ !&#91;&#91;Note]])")
    assert out == f"(see $:{ZW} {ZW}:$ !&#91;&#91;Note]])", ascii(out)


# "\\U" writes any sign by its number. Between two "$" it is a command like the others.
# Elsewhere there is no formula that could run it, so an honest path stays.
def test_u_works_in_no_formula():
    for src in ("$\\let\\x\\U a\\x{3A}\\x{3A}$", "$\\U0001F600$", "$\\U{3A}\\U 3A$", "$C:\\Users$"):
        for out in (final_markdown(f"```\n{src}\n```"), final_markdown(f"`{src}`"), writer._note_value(src)):
            assert not re.search(r"\\U", out) and out.replace(ZW, "").strip("`\n") == src, ascii(out)
    for md in ("`C:\\Users`", "```\nC:\\Users\\n '\\U0001F600'\n```", "`$HOME` or `C:\\Users`"):
        assert final_markdown(md) == md


def test_what_may_stand_between_two_inline_codes():
    for sign in "/,+&;-":
        md = f"`a`{sign}`$x % y$`\n\n```\nz\n```"
        assert final_markdown(md) == md
    for sign in ("", ".", ":", "a", "*", "!"):
        assert "\\$x % y\\$`" in final_markdown(f"`a`{sign}`$x % y$`\n\n```\nz\n```"), sign


def test_an_open_footnote_name_above_a_code_block_stays():
    block = " a\n\n```\ny]: https://b.io\n```"         # a "[" may begin a definition's name that ends in the block, "[^" doesn't
    assert final_markdown("[^1" + block) == "[^1" + block
    assert final_markdown("[1" + block) == "\\[1" + block


# From a link's text right in front of a footnote's name on, Live Preview sees no inline
# code and heeds no backslash, so "\\$" opened a formula up to the next "$" that isn't
# escaped, one in inline code. An escaped one ends none (asked of its parser).
@pytest.mark.parametrize("src", ["see [a][^1]\\$x and b$ here", "[a][^1]$x `b$`", "[a][^1] x\n\ny \\$x `$y % z$` c\n\n```\nz\n```", "![a][^1]\\$ `b$`", "[`c`][^1]\\$ `b$`", "**[a][^1]**$$x `b$$`",
                                 "- [ ][^1]\\$x [b][^2]\\$", "[a][^1][^2]\\$ `$`", "[[a]][^1]\\$\\$x\n`b$`", "][^1]$ `$`"], ids=ascii)
def test_no_link_stands_right_in_front_of_a_footnote(src):
    for out in (final_markdown(src), final_markdown(mt.sanitize_markdown(src))):
        assert "][^" not in out and open_dollars(out) == [] and final_markdown(out) == out, ascii(out)


def test_two_brackets_in_code_stay():
    for md in ("`[a-z][^b]`", "```\nre.sub(r'[a][^b]', '', s)\n```", "[^1] [^2]", "[a](https://a.io)[^1]"):
        assert final_markdown(md) == md


# athena: Live Preview heeds no backslash inside of a "[[link]]" in a footnote.
def test_an_escaped_dollar_in_a_link_opens_nothing():
    for src in ("[^1]: a [[a \\$: b]] : :$", "q[^1]\n\n[^1]: [[a|\\$]] : :$", "x ^[[[a \\$: b]] $]"):
        assert "[[" not in final_markdown(src) and open_dollars(final_markdown(src)) == []


def test_a_value_decides_no_type_and_no_anchor():
    names = ["!!python/object:x y", "!" + "a" * 300 + " \"\\x3ciframe>\"", "&a b", "*a", "? x", "- x", "{a: b}", "[a]", "| x", "> x", "@x", "%x", "a: b", "a #b", "~", "<<",
             "---", "...", "k: !aaa \"\\x3ciframe>\"", "\\x3ciframe>\u2028", "x" * 200, "\ufeff!a b", "\n!a b", "\t!a b"]
    text = writer._dump_yaml_frontmatter({"title": names[0], "d": {n: n for n in names}, "l": names, "again": names})
    tokens = list(yaml.scan(text[4:-4]))
    assert not [t for t in tokens if isinstance(t, (yaml.TagToken, yaml.AnchorToken, yaml.AliasToken))]
    assert text.count("\n---\n") == 1 and yaml.safe_load(text[4:-4])["l"] == [writer._note_value(n) for n in names]


def test_ordinary_frontmatter_is_written_as_before():
    data = {"title": "A: b's \"c\" < d", "n": [1, 2.5, True, None], "\u4e2d": {"a": "\u0645\u06cc\u200c\u062e"}}
    assert writer._dump_yaml_frontmatter(data) == "---\n" + yaml.safe_dump(
        data, default_flow_style=False, allow_unicode=True, sort_keys=False) + "---\n"


# ── addresses, and the mark on a page's own labels ───────────────────────────

@pytest.mark.parametrize("url, want", [
    ("https://x.test/a_(b)?q[]=1&r=[2]#~s|t", "https://x.test/a_%28b%29?q[]=1&r=[2]#~s|t"),
    ("https://x.test/`a`", "https://x.test/%60a%60"), ("https://x.test/a\\", "https://x.test/a%5C"),
    ("https://x.test/a\\b\\[c", "https://x.test/a\\b%5C[c"), ("https://[[n]]", "https://%5B[n]]"),
    ("https://x.test/\x01\x7f", "https://x.test/%01%7F"), ("https://x.test/::", "https://x.test/:%3A"),
])
def test_a_link_address_cannot_end_early_or_pair_a_backtick(url, want):
    assert mt.markdown_url(url) == want
    assert live(f"[a]({want}) `x` ") == []


def test_only_the_mark_of_this_page_keeps_a_label():
    mark = fp._keep_mark()
    assert mark != fp._keep_mark() and len(mark) == 3
    text = f"Yes\n\nNo{mark}\n\n\ue007Search\n\na\ue007b\n"
    assert fp._strip_spa_chrome(text, mark) == "\nNo\n\n\ue007Search\n\na\ue007b\n"


def test_only_a_headings_anchor_loses_its_zero_width_space():
    text = f"## {ZW}Head `a:{ZW}:b` {ZW}\n\nx ## {ZW} `{ZW}=q`\n\n- ### {ZW}Item\n"
    assert fp._strip_spa_chrome(text) == f"## Head `a:{ZW}:b` {ZW}\n\nx ## {ZW} `{ZW}=q`\n\n- ### Item\n"


# ── nothing is trusted because of where it stands ────────────────────────────

# Each is one line of source text that some reader may take for something else
# than final_markdown does: (the line, what may not be left of it).
SIGNS = [("<b>x</b>", "<b>"), ("![[n]]", "![["), ("![a](app://x)", "!["), ("[a](javascript:x)", "](javascript:"),
         ("`= x`", "`="), ("`$=x`", "`$="), ("```dataviewjs", "```dataviewjs"), ("~~~ dataview", "~~~ dataview")]


@pytest.mark.parametrize("line, sign", SIGNS)
def test_a_line_in_a_code_block_is_inert_by_itself(line, sign):
    once = final_markdown(f"````\n{line}\n````")
    assert sign not in once and once.startswith("````\n") and once.endswith("\n````")
    assert final_markdown(once) == once


@pytest.mark.parametrize("md", ["````\n=1+1\n````", "````\n$=dv.x()\n````", "     $=dv.x()", "$$\n= a\n$$", "> =x", "- =x"])
def test_no_line_begins_a_query(md):
    once = final_markdown(md)
    assert not re.search(r"(?m)^(?:[ >]|- )*\$?=", once), once
    assert final_markdown(once) == once


@pytest.mark.parametrize("md", ["Title\n===", "````python\nx = 1\n````\n===", "```bash\n[[ -f x ]] && a:b\n```",
                                "```js\nhandlers[k](e)\n```"])
def test_ordinary_code_and_underlines_stay(md):
    assert final_markdown(md) == md


# A broken fence turns what followed it from code into text: the result has to be
# read once more, or a second run would change it.
@pytest.mark.parametrize("src", ["|-|```<i>===|```\n> # ", "```x ![ `", "\n`\t\n|-|-|\n-```> <i>2. `",
                                 "<%```\n[^1]: <i>%%```[<i>", "   ```<i>  \x85\x1c\x1c\u3000```\u3000\n\n\x85`|"], ids=ascii)
def test_a_broken_fence_is_read_again(src):
    out = final_markdown(src)
    assert live(out) == [], ascii(out)
    assert final_markdown(out) == out, ascii(out)


def test_a_value_loses_the_line_end_that_yaml_folds():
    from arcus.provider_runtime.final_markdown import inert_value
    assert inert_value("a\x85b") == "ab"


@pytest.mark.parametrize("line", ["<\\% x", "<\\\\\\% x", "    <\\% x"])
def test_backslashes_between_the_templater_signs_dont_save_them_in_code(line):
    once = final_markdown(f"````\n{line}\n````")
    assert not re.search(r"<\\*%", once), ascii(once)
    assert final_markdown(once) == once


@pytest.mark.parametrize("line", ["[a](javascript&colon;x)", "[a](java\\script:x)", "[a](", "[a]: obsidian://x", "[a](<app:x>)"])
def test_an_address_in_a_code_block_may_not_hide_its_scheme(line):
    once = final_markdown(f"````\n{line}\n````")
    assert f"]{line.partition(']')[2]}" not in once and final_markdown(once) == once


def test_a_broken_fence_leaves_no_query_behind():
    once = final_markdown("````\n```$=x`\n````")
    assert "`$=" not in once and final_markdown(once) == once


@pytest.mark.parametrize("sign", ["`", "~"])
def test_one_long_run_takes_no_time_to_speak_of(sign):
    start = time.monotonic()
    final_markdown(sign * 200_000 + "\n")
    assert time.monotonic() - start < 2


# ── a query can begin at a piece inside a line, not only where the line does ──

# What stands in front, as found by the second reading of version 4.
FRONTS = ["", "    ", "    $a$", "    $$a$$", "    %%", "    a@b.io", "    https://a.io ", "    \\", "## ", "> ", ">  ", "- a\n\n      $a$",
          "    \u200ba@b.io", "    ==a@b.io", "    $==a@b.io", "    a@b.io \u200b"]


@pytest.mark.parametrize("front", FRONTS, ids=ascii)
@pytest.mark.parametrize("sign", ["=", "$="])
def test_no_piece_of_a_line_can_be_a_query(front, sign):
    out = final_markdown(front + sign + "dv.x()")
    assert not re.search(r"(?<![\u200b=])=(?!=)", out), ascii(out)
    assert final_markdown(out) == out


@pytest.mark.parametrize("md", ["a $= b", "```css\na[href$=\".pdf\"]\n```", "`x$=y`", "[t](https://x.test/$=1)", "| a$=b |"])
def test_the_javascript_query_sign_is_broken_wherever_it_stands(md):
    assert "$=" not in final_markdown(md), ascii(final_markdown(md))


def test_the_javascript_query_sign_is_broken_in_a_property():
    from arcus.provider_runtime.final_markdown import inert_value
    assert "$=" not in inert_value("cost a$=b")


@pytest.mark.parametrize("md", [
    "x = 1", "const a = b == c", "```python\ndef f():\n    value = g(a, b=1)\n```", "```\n    return x != 1\n```",
    "see [the page](https://x.test/?a=1&b=2)", "Title\n===", "## Head = tail",
])
def test_a_line_that_begins_with_a_word_keeps_its_equals_signs(md):
    assert final_markdown(md) == md


@pytest.mark.parametrize("md", ["It costs $5, see `\\href{file:///x}{x}$`", "$$\n\\href{file:///x}{x}\n$$", "\\href{file:///x}{x}"])
def test_no_link_that_maths_would_make(md):
    assert "\\href" not in final_markdown(md)


def test_a_property_makes_no_maths_link():
    from arcus.provider_runtime.final_markdown import inert_value
    assert "\\href" not in inert_value("$\\href{file:///x}{x}$")


@pytest.mark.parametrize("md", ["```python\nif x[0]:\n    pass\n```", "```python\nwhile d[\"k\"]:\n    y = a[1]: \n```"])
def test_a_subscript_before_a_colon_stays(md):
    assert final_markdown(md) == md


@pytest.mark.parametrize("md", ["```\n[a]: obsidian://x\n```", "```\n> [a]: app:x\n```", "```\nsee ]: app:x\n```", "```\ntext [a](app:x)\n```",
                                "```\n[[a]:\njavascript:x\n```", "```\n- [x [a]: app:x\n```",
                                "```\n\\\\[a]: app:x\n```", "```\nsee [a]: app:x\n```", "```\n1. [a][0]:\n```", "```\n1234567890. [a][0]:\n```"])
def test_a_definition_or_a_link_in_code_stays_broken(md):
    assert "\u200b" in final_markdown(md)


def test_maths_with_an_address_is_not_kept_in_front_of_code():
    assert final_markdown("$$a@b.io$$\n\n```\nx\n```").startswith(_pairs("\\$\\$"))


# ── "=" behind every kind of piece, in lines that Live Preview reads as code ─

LETTERS = "abcdefghijklmnopqrstuvwxyzABCXYZ0123456789"


def _word(r):
    return r.choice(LETTERS[:26]) + "".join(r.choices(LETTERS, k=r.randint(0, 4)))


def _tail(r):
    return _word(r) + r.choice(["", "/", "/)", "?a=1", "?a=1&b=2", "/(b)", "=", "$", ".", "/\u200b", "/%%", "@b.io"])


def _blank(r, low, high):
    return "".join(r.choices(JS_BLANK, k=r.randint(low, high)))


PIECES = {
    "maths": lambda r: r.choice(["$a$", "$$a$$", "$a b$", "$a\\$b$", "$x=1$", "$$ a = b $$", "$`$"]),
    "comment": lambda r: "%%",
    "escape": lambda r: "\\",
    "footnote": lambda r: r.choice(["^[", "[^", "[^1]", "^[a]"]),
    "wikilink": lambda r: r.choice(["[[", "![[", "[[n]]"]),
    "address": lambda r: _word(r) + r.choice([":", "://", ":///", ":/"]) + _tail(r),
    "address without a scheme": lambda r: r.choice(["www.", "www2.", "WWW.", f"{_word(r)}.io/", f"{_word(r)}.x-y.info/"]) + _tail(r),
    "mail": lambda r: (r.choice(["", "\u200b", "\xe9", "-", "a=", "$", "{"]) + _word(r) + r.choice(["", ".b", "+c", "=d", "%e"])
                       + "@" + r.choice(["b.io", "x-y.co.uk", "[1.2.3.4]"])),
    "words": lambda r: r.choice(["", "x", "x ", "-", "- ", "> ", "# ", "|", "(", "*", "`", "&amp;", "==", "= ", "\u200b", "#t ", "::"]),
}
INDENTS = [lambda r: "    ", lambda r: "    ", lambda r: "\t", lambda r: "      ", lambda r: _blank(r, 4, 6),
           lambda r: "- a\n\n      ", lambda r: "x\n\n    ", lambda r: "# $$\nx$$" + _blank(r, 4, 5), lambda r: "- a\n  - b\n\n        "]


def _line_with_a_query(r):
    line = r.choice(INDENTS)(r)
    for _ in range(r.choice([0, 0, 1, 2])):
        line += PIECES["maths"](r)
    for _ in range(r.choice([1, 1, 1, 2])):
        line += PIECES[r.choice(sorted(PIECES))](r)
    return (line + r.choice(["", "", " ", _blank(r, 1, 3)]) + r.choice(["=", "=", "$="])
            + r.choice(["dv.y", " dv.y", "dv.y+a@b.io", "a = b"]))


AROUND = {"text": "{}", "code": "```\n{}\n```", "deep code": "- b\n\n  - c\n\n    ```\n{}\n    ```",
          "code below a blank line": "~~~\n\n{}\n~~~"}


@pytest.mark.parametrize("around", sorted(AROUND))
def test_an_equals_sign_behind_any_piece_begins_no_query(around):
    rnd, was_live = random.Random(20261226), 0
    for _ in range(6000):
        src = AROUND[around].replace("{}", _line_with_a_query(rnd))
        out = final_markdown(src)
        assert cut_queries(out) == [], (ascii(src), ascii(out))
        assert final_markdown(out) == out, ascii(src)
        was_live += bool(cut_queries(src))
    assert was_live > 2000      # the reader does see them


@pytest.mark.parametrize("src", [
    "     www.a.io =dv.y", "    $a$$a$ =dv.y", "    %%\ufeff=dv.y", "    a@b.io=dv.y+a@b.io", "    ^[=dv.y", "    [^=dv.y]",
    "\xa0\xa0\xa0\xa0www.a.io =dv.y", " \u3000 \xa0\\=dv.y", "\ufeff\ufeff\ufeff\ufeffa@b.io=dv.y",
    "# a $$\n\nx$$\xa0\xa0\xa0\xa0=dv.y", "# a $$\nx$$\t$a$www.a.io =dv.y", "# a $$\nx y$$$$a    b$$$`$\t= dv.y", "# a $$\nx$$$b$\twww.a.io =dv.y", "```\n    [^=dv.y]\n```",
    "```\n\n    www.a.io =dv.y\n```", "    a=b@c.io =dv.y", "    https://a.io/?a=1 =dv.y",
    # a table goes on in an indented line for Live Preview
    "a | b\n-|-\n# c | d\n    https://a.b| =this.file.name",
], ids=ascii)
def test_no_piece_of_an_indented_line_is_a_query(src):
    assert cut_queries(src) != []
    out = final_markdown(src)
    assert live(out) == [] and final_markdown(out) == out, ascii(out)


# "hypermd" is Obsidian's own editor mode: inline code in such a block is live there,
# with any lines below, and other modes can hold one.
@pytest.mark.parametrize("src", [
    "~~~hypermd\na `=this.file.name` b\n~~~\n\nlast",
    "~~~~~markdown\n~~~hypermd\na `=this.file.name` b\n~~~\n~~~~~\n\nlast",
    "~~~~~vue\n<template lang=\"pug\">\n:hypermd\n  a `=this.file.name` b\n</template>\n~~~~~\n\nlast",
    "$$\n\n```\n$$\n~~~hypermd\na `=this.file.name` b\n~~~\n```\n\nlast",
])
def test_no_block_is_obsidians_own_editor(src):
    assert any("language" in x or "pug" in x or "code block in" in x for x in live(src)), live(src)
    out = final_markdown(src)
    assert live(out) == [] and not re.search(r"[`~]{3}\s*hypermd|<template", out) and final_markdown(out) == out, ascii(out)


def test_no_language_that_holds_live_code_is_kept():
    assert not {"hypermd", "text/x-hypermd", "pug", "gfm", "mermaid", "query", "base", "tasks"} & mt.SAFE_FENCE_LANGS
    assert final_markdown(mt.sanitize_markdown('```mermaid\ngraph TD; A["#60;%+ x"]\n```')).startswith("```\n")
    assert final_markdown('~~~mermaid\nA["#60;%+ x"]\n~~~').startswith("~~~\n")
    # A label's "$$" goes to MathJax, and "fa:fa-ban" leaves a label with nothing in its
    # place ("<fa:fa-ban%+" is "<%+" then): no spelling may bring a diagram.
    for word in ("mermaid", "Mermaid", "MERMAID", "{mermaid}", "{.mermaid}", " mermaid", "\tmermaid", "\u00a0mermaid", "mermaid x", "js mermaid", "mermaid{a}", "&#109;ermaid", "m\\ermaid",
                 "\\mermaid", "mermaid\\", "language-mermaid", "mer\u200bmaid", "\ufeffmermaid", "mermaid:x", "mermaid,", "js,mermaid", "mermaid\x85"):
        for around in ("{}", "- {}", "> {}", "1. a\n\n   {}", "- > {}", "x\n{}"):
            for run in ("```", "~~~", "`````"):
                src = around.replace("{}", f"{run}{word}\n" + 'A["$$: :$$ <fa:fa-ban%+ x"]' + f"\n{run}")
                for md in (final_markdown(src), final_markdown(mt.sanitize_markdown(src))):
                    fences = [line for line in md.split("\n") if re.match(r"^(?:[ >]|[-*+] |1\. )*(?:`{3}|~{3})", line)]
                    assert not any("ermaid" in html.unescape(line).lower() for line in fences), ascii(md)


# By Obsidian 1.15.1's MathJax (4.1.3; not run here): "\\mmlToken" can hold a link, the
# others write a sign by its number, "<" too.
@pytest.mark.parametrize("macro", ["mmlToken{mtext}{x}", "unicode{60}", "char60 \\%", "char\"3C", "U{3C}", "U {3C}", "U\t{3C}", "U#1", "U\\y", "U"])
def test_no_macro_that_writes_a_sign(macro):
    name = re.match("[A-Za-z]+", macro).group()
    for around in ("$\\{}$", "$$\n\\{}\n$$", "`\\{}`", "```\n$\\{}$\n```", "$\\\\\\{}$", "$\\def\\x#1{\\{}}\\x{%}$"):
        out = final_markdown(around.replace("{}", macro, 1) if "def" not in around else around.replace("\\{}}", "\\" + macro + "}"))
        assert f"\\{name}" not in out and f"\\{ZW}{name}" in out and final_markdown(out) == out, ascii(out)
        assert f"\\{name}" not in writer._note_value(f"$\\{macro}$")


@pytest.mark.parametrize("md", ["C:\\\\U\\\\x and \\\\char", "C:\\Users\\characters", "`\\Users`", "\\U   the character", "\\U force upper case", "`\\U0001F600` or D:\\U2\\U a", "```python\ns = \"\\U0001F600\"\n  \\U      next\n```", "```\nC:\\Users\n\\\\U\n```"])
def test_paths_and_doubled_backslashes_stay(md):
    assert final_markdown(md) == md


# In a code block whose text begins with "=", Dataview runs the block. Obsidian's
# reading view sees such blocks where CommonMark sees text.
BLOCK_FRONTS = ["1234567890.", "12345678901234567890)", "1" * 5000 + ".", "> 1234567890.", "- 1234567890.", "1234567890. - ", "1234567890. >", "x\n1234567890.",
                "%%\n%%", "%%\nx\n%%", "%%a\n\n%%", "x\n\n%%\nx %%", "> %%\n> %%", "%%\n%%- ", "%%\n%%> ", "%%\n%%1. ", "%%\n%%- [ ]", "%%\n%%[^1]:", "%%\n%% %%\n%%",
                "- []]", "- [[]", "- [%]", "- [x]", "> [!n]-", "[^1]:", "[^a%b]:", "-", "1)", ">", "- > 1."]


@pytest.mark.parametrize("front", BLOCK_FRONTS, ids=lambda f: ascii(f[:30]))
def test_no_code_block_begins_with_a_query(front):
    for blank in ("      ", "\t\t", "    \ufeff", "     \xa0\t"):
        for sign in ("=dv.y", "$=dv.x()", "= dv.y %%", "=\n      dv.y"):
            src = front + blank + sign
            out = final_markdown(src)
            assert cut_queries(src) != [] and cut_queries(out) == [] and final_markdown(out) == out, ascii(out[-80:])
            assert out.replace(ZW, "").replace("\\$", "$").endswith(blank + sign), ascii(out[-80:])        # else as it was


# The rule behind it: nothing but the four columns counts, whatever stands before them, in a fence too.
@pytest.mark.parametrize("front", ["---\na: b\n---", "any words", "x $$ y $$", "`a`", "| a |", "[b](https://x.test/)", "a: 1.", "\u2022"])
@pytest.mark.parametrize("blank", ["    ", "\t", " \t ", "\xa0\u3000\u2028 ", "    \ufeff"], ids=ascii)
def test_no_equals_sign_stands_behind_four_columns(front, blank):
    for src in (f"{front}{blank}=dv.y", f"    {front}{blank}= 1", f"- a\n\n  {front}{blank}=dv.y", f"```\n{front}{blank}=dv.y",
                f"- a\n\n  ```\n  {front}{blank}=dv.y"):
        out = final_markdown(src)
        assert out.endswith(blank + ZW + src[src.rindex("="):]) and final_markdown(out) == out, ascii(out)
    # A whole block that is code by its indentation too is no fence for every reader.
    out = final_markdown(f"x\n\n    ```\n    {front}{blank}=dv.y\n    ```")
    assert f"{blank}{ZW}=dv.y" in out and final_markdown(out) == out, ascii(out)


# At the top of a text "---" would begin properties, for a caller who writes it into a file as it is.
@pytest.mark.parametrize("top", ["---", "\n\n---", " ---", "\ufeff---", "--- ", "\r\n---\r", "---\rx", "\x85\n---", "\t\n---"], ids=ascii)
@pytest.mark.parametrize("rest", ["\n\n```\n---\t=dv.y\n```", "\ntags: x\n---", "", "\nx\n\n---\n\ny"], ids=ascii)
def test_no_text_begins_with_properties(top, rest):
    out = final_markdown(top + rest)
    assert re.match(r"\s*---", out.replace("\ufeff", "")) is None and "***" in out and final_markdown(out) == out, ascii(out)
    assert out.count("---") == rest.count("---")


@pytest.mark.parametrize("md", ["a\n\n---\n\nb", "----\nx: y\n---", "- - -\n\nx", "# a\n---", "```\n---\nx\n---\n```"])
def test_other_lines_across_stay(md):
    assert final_markdown(md) == md


@pytest.mark.parametrize("value", ["\t=dv.y", "a\n\n    =dv.y", "1234567890.\t\t=dv.y", "%%\n%%\t=dv.y", "---\na: b\n---\t=dv.y"], ids=ascii)
def test_no_property_is_a_code_block_that_begins_with_a_query(value):
    out = writer._note_value(value)
    assert f"{ZW}=dv.y" in out and out.replace(ZW, "") == value and writer._note_value(out) == out


# arcus takes the last three lines for a code block, Obsidian doesn't.
@pytest.mark.parametrize("around", ["- a\n\n  ```\nb\n  ```\n{}\n  ```", "```\n{}\n```"], ids=["lost", "code"])
@pytest.mark.parametrize("line", ["%%\nx%%\t=dv.y", "%%\n%%- [ ] \t=dv.y", "%%\n%% 1234567890.\t\t=dv.y", "1234567890.\t\t=dv.y", "%%\n%%[^1]:\t\t=dv.y"])
def test_no_code_block_begins_with_a_query_where_a_fence_may_be_lost(around, line):
    out = final_markdown(around.replace("{}", line))
    assert "=dv" in out and f"{ZW}=dv" in out and final_markdown(out) == out, ascii(out)


@pytest.mark.parametrize("number", ["1.", "123456789)", "1234567890.", "12345678901234567890)"])
def test_nothing_stays_open_in_front_of_code_behind_a_number_of_any_length(number):
    assert final_markdown(f"{number} [a\n```\nb]: https://x.test/\n```").startswith(f"{number} \\[a\n")
    assert final_markdown(f"$$\n{number} x\n$$\n\n```\nx\n```").count(_pairs("\\$\\$")) == 2


def test_what_four_columns_cost_in_a_fence():
    assert final_markdown("```\nsrc/os     = 1\nx\t= 2\nab   = 3\n```") == f"```\nsrc/os     {ZW}= 1\nx\t{ZW}= 2\nab   = 3\n```"
    assert final_markdown("x = 1 %% y = 2") == "x = 1 %% y = 2"


# A fence can be lost for Obsidian in ways arcus doesn't see. What stands in it is
# then text, or code that begins at a line's start or behind a comment's end.
LOST = {
    "long footnote": "[^1]: " + "x" * 1100 + "\n```\na\n\n{}\n```",         # Obsidian looks at a footnote's first 1,024 characters
    "footnote of words": "[^1]: " + "word " * 215 + "\n```\na\n\n{}\n```",
    "line not indented": "- a\n\n  ```\nb\n  ```\n{}\n  ```",
}


@pytest.mark.parametrize("around", sorted(LOST))
@pytest.mark.parametrize("front", ["- []]", "1. []]", "- - []]", "[^a%%b]:", "> [!a%%b]", "> [!a%%b]+", "> [!a[b]", "", "- "])
def test_no_query_in_a_fence_that_only_arcus_sees(around, front):
    for blank in ("\t\t", "      ", " \t"):
        src = LOST[around].replace("{}", f"%%\nx%%{front}{blank}=dv.y")
        out = final_markdown(src)
        assert cut_queries(src) != [] and cut_queries(out) == [] and final_markdown(out) == out, ascii(out[-60:])
        assert out.replace(ZW, "").endswith(src[-30:]), ascii(out[-60:])        # nothing else is changed there


# A definition's name with nothing behind it on its line waits for its address in
# Live Preview, across blank lines. What protects the text down there is that such a
# "]:" never stays. (Such a text acts if the backticks end on the query's line, or if
# it is the last thing in a text without a line end.)
@pytest.mark.parametrize("name", ["> [a]:", "[^a b]:", " [a]:", "> > [a]: ", "> [!n] [a]:"])
@pytest.mark.parametrize("gap", ["\n\n", "\n\n\n\n"], ids=["one", "three"])
@pytest.mark.parametrize("below", ["foo (t)", "foo \"t\"", "https://a.io (t)"])
@pytest.mark.parametrize("end", ["", "``` z", "``` z\n\nlast line"], ids=["last", "closed", "closed, a line below"])
def test_no_name_waits_for_its_address(name, gap, below, end):
    src = f"x ``` y\n{name}{gap}{below}=this.file.name{end}"
    out = final_markdown(src)
    assert cut_queries(src) != [] and cut_queries(out) == [] and final_markdown(out) == out, ascii(out)
    # The same name in a code block, in front of the text that acts.
    out = final_markdown(f"x ``` y\n\n- ```\n  {name}\n\n  x\n  ```{gap}{below}=this.file.name{end}")
    assert "]:" not in out.replace("\\]:", "") and final_markdown(out) == out, ascii(out)


@pytest.mark.parametrize("size", [1, 199, 201, 2000, 70_000])
@pytest.mark.parametrize("end", ["", "``` z"], ids=["last", "closed"])
def test_a_name_of_any_length_is_read(size, end):
    name, q = "n" * size, "=this.file.name" + end
    for src in (f"x ``` y\n> [!{name}] {q}", f"%%\nx%%> [!a[{name}] \t{q}", f"%%\nx%%> [!a[{name}]\t\t{q}", f"[^{name}]:\t\t{q}",
                f"x ``` y\n> [a]: https://a.io/{name} (t){q}", f"x ``` y\n[{name}]: https://a.io (t){q}", f"{'9' * size}.\t\t{q}"):
        out = final_markdown(src)
        assert cut_queries(src) != [] and cut_queries(out) == [] and final_markdown(out) == out, ascii(out[-60:])
        assert out.endswith(ZW + (q if not end else q.replace("``` z", f"``{ZW}` z"))), ascii(out[-60:])


# A foreign address in a code block is one however long its first word is.
@pytest.mark.parametrize("size", [0, 200, 251, 252, 253, 254, 255, 256, 257, 258, 5000])
@pytest.mark.parametrize("line", ["[a]({}app:x)", "[a]: {}app:x", "x[a]: {}app:x", "x[a]:\n{}app:x"])
def test_a_long_address_in_a_code_block_hides_no_scheme(size, line):
    for fill in "a\x01":
        out = final_markdown("```\n" + line.replace("{}", fill * size) + "\n```")
        assert not re.search(r"\](?:\(|:)", out) and final_markdown(out) == out, ascii(out[:60])


# Dataview reads fields a second time from the DRAWN note: the innerHTML of a
# paragraph, heading, list item or cell, where every escape is gone and a code block
# in the item is part of the text. So between two colons stands an invisible
# character, however they are written and wherever they stand.
COLONS = [":", "\\:", "&colon;", "&#58;", "&#058;", "&#58", "&#x3a;", "&#X03A;", "\\&colon\\;", "&\\#58\\;"]
FIELD_PLACES = ["{}", "# {}", "- {}", "> {}", "| {} | b |\n|-|-|\n| c | {} |", "`{}`", "a `b` {} `c", "```\n{}\n```",
                "- a\n\n  ```\n  {}\n  ```\n\n  b !\\[\\[n]])", "x\n\n    {}", "x\n\n    ```\n    {}\n    ```", "[{}](https://a.io)",
                "![{}](https://a.io/i.png)", "[t](https://a.io \"{}\")", "![t](https://a.io/i.png '{}')", "[t]: https://a.io \"{}\"", "$${}$$", "[^1]: {}"]


@pytest.mark.parametrize("place", FIELD_PLACES, ids=ascii)
def test_no_field_begins_in_the_drawn_note(place):
    for first in COLONS:
        for between in ("", "\\", "%%c%%", "%%%%", "%%c%%%%d%%"):
            for second in COLONS:
                src = place.replace("{}", f"(k{first}{between}{second} !\\[\\[n\\]\\])")
                out = final_markdown(src)
                assert fields(out) == [] and final_markdown(out) == out, (ascii(src), ascii(out))
                value = writer._note_value(src)
                assert fields(value) == [] and value.replace(ZW, "") == src.replace(ZW, "") and writer._note_value(value) == value, ascii(value)


# A browser drops U+0000 when it takes in the drawn note: what it kept apart would touch.
@pytest.mark.parametrize("around", ["{}", "- {}", "| {} | b |\n|-|-|", "`{}`", "```\n{}\n```", "x\n\n    {}", "- a\n\n  ```\n  {}\n  ```", "[{}](https://a.io)"], ids=ascii)
def test_no_character_that_a_browser_drops_keeps_signs_apart(around):
    for line in ("(see:\0: ![[Note]])", "`\0= q`", "`$\0=q`", "<\0%+ 1 %>", "[\0[n]]", "!\0[[n]]", "~~\0~dataview", "`\0``js-engine", "%\0%x%%", "[a]\0(file:///x)", "\0", "\0---\na: b\n---"):
        src = around.replace("{}", line)
        out = final_markdown(src)
        assert "\0" not in out and live(out) == [] and final_markdown(out) == out, (ascii(src), ascii(out))
        value = writer._note_value(src)
        assert "\0" not in value and live(value) == [], ascii(value)
    assert final_markdown("a\0b") == "a\ufffdb"          # as CommonMark says


# In a browser a tag that closes nothing, or one it doesn't know, is dropped too, over
# a line's end as well. arcus lets no tag through: every "<" in text is "&lt;".
@pytest.mark.parametrize("tag", ["</x>", "</p>", "<x>", "<x\ny>", "</x\n>", "<x a='>'>", "<x a=\">\" b>", "<!-- x -->", "<!x>", "<?x?>", "<x/>", "</ x>", "<![CDATA[x]]>"], ids=ascii)
@pytest.mark.parametrize("line", ["(see:{}: ![[Note]])", "<{}%+ 1 %>", "`{}= q`", "!{}[[n]]", "$\\{}href{{file:///x}}{{y}}$", "a <code>b{}", "a <code>"], ids=ascii)
def test_no_tag_that_a_browser_drops_keeps_signs_apart(line, tag):
    src = line.replace("{}", tag).replace("{{", "{").replace("}}", "}")
    for around in ("{}", "- {}", "```\n{}\n```", "a\n\n{}\n\nb"):
        for route in (mt.sanitize_markdown, str):
            out = final_markdown(route(around.replace("{}", src)))
            assert not re.search(r"<[A-Za-z/!?%]", out) and live(out) == [], ascii(out)


def test_two_colons_without_a_plain_one_are_seen():
    out = final_markdown("(see&#58;&#58; !\\[\\[n\\]\\])")
    assert out == f"(see&#58;{ZW}&#58; !\\[\\[n\\]\\])" and fields(out) == []
    assert writer._note_value("(see&#58;&#58; x)") == f"(see&#58;{ZW}&#58; x)"


def test_colons_in_code_and_text_look_as_they_did():
    src = "std::vector and `a::b`\n\n```cpp\nstd::vector v; // a:\\:b\n```"
    out = final_markdown(src)
    assert out.replace(ZW, "") == src and out.count(f":{ZW}:") == 3 and f"a:{ZW}\\:b" in out
    assert final_markdown("a:\\:b x\\:\\:y a: b") == f"a:{ZW}:b x\\:{ZW}:y a: b"


@pytest.mark.parametrize("address, want", [("a::b", "a:%3Ab"), ("a:\\:b", "a:%3Ab"), ("a:::b", "a:%3A:b"), ("(a::b)", "(a:%3Ab)"),
                                           ("a&colon;:b", "a&colon;%3Ab"), ("a:b", "a:b")])
def test_two_colons_in_a_links_address_lead_to_the_same_page(address, want):
    for src in ("[t](https://x.test/{})", "![t](https://x.test/{})", "[t]: https://x.test/{}", "[t](https://x.test/{} \"t\")"):
        out = final_markdown(src.replace("{}", address))
        assert out == src.replace("{}", want) and final_markdown(out) == out, ascii(out)


# Dataview reads fields from code blocks too, and a dashboard draws a field's value
# as a text of its own: there a "=" behind four columns begins a code block, a query.
@pytest.mark.parametrize("line", [
    'k:: "    =dv.y"', 'k:: "\t=dv.y"', 'k::"     \xa0=dv.y"', 'k:: "-     =dv.y"', 'k:: "1.\t\t=dv.y"', 'k:: ">     =dv.y"', 'k:: "a", "    =dv.y"',
    'k:: "\t%%=dv.y"', 'k:: "     \\\\=dv.y"', 'k:: "     https://a.io =dv.y"', 'k:: "    $a$=dv.y"',        # cut inside, were it shown in an editor
    'x [k:: "    =dv.y"] y', '(k:: "\t=dv.y")', '- k:: "    =dv.y"', 'k:: "[^a]:\t\t=dv.y"', '// k:: "\\\\", "    =dv.y"',
], ids=ascii)
def test_no_field_set_from_a_code_block_is_a_query(line):
    acts = [v for v in field_values(line) if cut_queries(v)]
    assert acts, field_values(line)
    for route in (lambda s: s, mt.sanitize_markdown):
        out = final_markdown(route(f"```\n{line}\n```"))
        assert field_values(out) == []
        # The rule for "=" holds without the one for "::", should that ever go for code.
        values = field_values(out.replace(f":{ZW}:", "::"))
        assert len(values) == len(field_values(line)) and not [v for v in values if cut_queries(v)], ascii(values)


def test_no_maths_link_in_a_fence():
    out = final_markdown("```tex\n$\\href{file:///x}{y}$ \\hrefs\n```")
    assert out == f"```tex\n$\\{ZW}href{{file:///x}}{{y}}$ \\hrefs\n```" and final_markdown(out) == out


# What Obsidian takes for the open "[" of a definition, whose name goes on to a
# "]:" in the block. A checkbox in front of it is closed; "[\\]" is no checkbox.
@pytest.mark.parametrize("front", [
    "[\\] y", "[\\]\ty", "[\\]\n", "- a\n\n  [\\] y", "- [\\]y", "[^a]: [\\] y", "[^a\\]: [\\] y",
    "- [x] [y", "- [ ]\t[y", "- [x]  [y", "* [\xa0] [y", "1. [x] [\\] y", "1234567890. [x] [y", "- []] [y", "- [x] a\n- [x] [y", "[b](https://b.io/)\n- [ ] [y",
], ids=ascii)
def test_no_bracket_stays_open_in_front_of_code(front):
    inner = "  " if front[0] in "-*1" else "    " if front[1] == "^" else ""
    for end in ("]: x", "]: https://a.io", ">]: x"):
        out = final_markdown(front + "\n\n```\na\n{}\n[[n]]\n```".replace("{}", end).replace("\n", "\n" + inner))
        above = out[:out.index("```")]
        assert re.search(r"\\\[(?:\\\]\s*y?|y|\]\] \[y)\s*\Z", above) and final_markdown(out) == out, ascii(out)
        assert not [x for x in live(out) if x.startswith("a code block in")], ascii(out)


@pytest.mark.parametrize("front", ["- [x] y", "- [ ] [y](https://b.io/)", "- [x] [a] b", "[a] b [c", "[x](https://b.io/) y"])
def test_a_bracket_that_is_closed_stays_in_front_of_code(front):
    md = front + "\n\n```\na[0]: 1\n]: x\n```"
    assert final_markdown(md).startswith(front + "\n")


@pytest.mark.parametrize("front", ["1234567890. ", "- 1234567890) ", "%%\n%%", "- []] "])
def test_no_fence_opens_behind_a_marker_that_only_obsidian_knows(front):
    out = final_markdown(f"{front}~~~\n[[n]]\n~~~")
    assert re.search(r"\\~~~\n\[|%\u200b%~~~\n\[", out) and final_markdown(out) == out, ascii(out)


# While backticks stay open, the same in and below a definition.
@pytest.mark.parametrize("src", [
    "[a]: https://a.io =dv.y", "[a]: https://a.io \"t\" =dv.y", "[^1]: https://a.io (t)=dv.y", " [a b]: https://a.io 't'\ufeff=dv.y",
    "> [a]: https://a.io =dv.y", "> [a]: https://a.io \"t\"=dv.y", " [a]: https://a.io\n\"t\" =dv.y", "> [a]: https://a.io\n> \"t\" =dv.y",
    " [a]: https://a.io\nb c =dv.y", " [a]: https://a.io\n*b*=dv.y", " [a]: https://a.io\nb :c: =dv.y", "[a]: https://a.io\n [b]: https://b.io\n_c_=dv.y", " [a]: https://a.io\nb=c==dv.y",
    "> [!note] [a]: https://a.io =dv.y", " [a]: https://a.io\n- > b > =dv.y", " [a]: https://a.io\n- [ ] b =dv.y", "x\n[a\\]b]:=dv.y", " [a]: https://a.io\nb\n>\n(t)=dv.y",
    # in the name, which is read like a line of its own; one with an escaped "]"
    "[=dv.y]: https://a.io", "[ =dv.y]: https://a.io", "[> =dv.y]: https://a.io", "[a\\] b]: https://a.io =dv.y", "[x [a\\]: =dv.y]: https://a.io",
    # the address one line down; an address that ends at a bracket or at a ">"
    "[a]:\nhttps://a.io =dv.y", " [a]:\n  https://a.io \"t\" =dv.y", "[a]:\nhttps://a.io\n\"t\" =dv.y", "[>!]:\nhttps://a.io&lt;b>=dv.y",
    "- [a]: https://a.io \"t\" =dv.y", "1234567890. [a]: https://a.io =dv.y", "[a]: https://a.io((x)=dv.y", "[a]:\nhttps://a.io((x)=dv.y", "[a]: https://a.io- =dv.y",
    # an address in the title, or behind the sign that ends it
    "[a]: https://a.io \"b https://b.io/\"=dv.y", "[a]: https://a.io (https://b.io/)=dv.y", " [a]: https://a.io\nhttps://b.io/x:=dv.y",
    " [a]: https://a.io\n_ https://b.io/x_=dv.y", "[a]: https://a.io\n[x] [b]: https://b.io/[=dv.y",
], ids=ascii)
@pytest.mark.parametrize("around", ["{}", "```\n{}\n```"], ids=["text", "code"])
def test_no_query_behind_a_definition(src, around):
    src = "a.io/```x``y``z```\n\n" + around.replace("{}", src)
    assert cut_queries(src) != []
    out = final_markdown(src)
    assert live(out) == [] and final_markdown(out) == out, ascii(out)


# Here no backtick is open: the name alone, four columns in, is code.
@pytest.mark.parametrize("name", ["[    =\"a", "[\t=\"a", "[\xa0\xa0\xa0\xa0=\"a", "[    %%=\"a", "x\n[    =\"a"], ids=ascii)
def test_no_query_in_a_definitions_name(name):
    out = final_markdown(name + "]: https://x\"+\"42\"")
    assert "=" in out and not re.search(r"(?<!\u200b)=", out) and final_markdown(out) == out, ascii(out)


NEAR = {
    "open": ["a.io/```x``y``z```\n\n", "a.io/```x``y``z```\n", "a.io/````x``y\n\n", "a.io/```x``y``z```\n\n- a\n\n", "", "# h\n"],
    "container": ["", "", "", " ", "   ", "> ", ">", "> > ", "- ", "1. ", "- [ ] ", "> [!n] ", "[x] ", "\ufeff", "    "],
    "name": ["a", "^1", "a b", "=", "= ", " ", "    ", "\t", "> ", "- ", "# ", "\\]", "\\] ", "\\]: ", "[", "[b", "%%", "$a$", "\"", "(", "*", "www.a.io ", "https://b.io/?q=1 ", "x=1"],
    "address": ["https://a.io", "https://a.io/?a=1&b[]=2", "HTTP://a.io/(b)=1", "https://a.io((x)", "https://a.io)", "https://a.io/x_", "https://a.io/x:", "https://a.io*",
                "https://a.io#", "https://a.io/?a==", "https://a.io/\"b\"", "https://"],
    "title": ["", "", " \"t\"", " 't'", " (t)", "\"t\"", " (https://b.io/)", " \"b https://b.io/?a=1\"", " t", " - ", ">", "&lt;b>", " \"t \\\" u\""],
    "below": ["\"t\"", "'t'", "(t)", "*t*", "_t_", "b :c:", "b=c=", "#t#", "# (t)", "- [ ] t ", "- > t >", "|t|", "[t](https://b.io/?b[]=2&c(d)=3)", "https://b.io/x:", "~ https://b.io/x~",
              "= https://b.io/?x=", "[x] [b]: https://b.io/[", "[b]: https://b.io", "[b]:\nhttps://b.io/?a=1", "\\", "t \\_ https://b.io/x\\_", "https://b.io((x)", "    b", ">", "===", "x"],
}


def _near_a_definition(r):
    def one(kind):
        return r.choice(NEAR[kind])
    text = (one("open") + one("container") + "[" + "".join(one("name") for _ in range(r.randint(0, 3))) + "]:"
            + r.choice(["", " ", " ", " ", "\t", "\xa0", "\n", "\n  ", " \n"]) + one("address") + one("title"))
    for _ in range(r.choice([0, 0, 1, 1, 2])):
        text += r.choice(["", "", " ", "\ufeff"]) + r.choice(["", "", "=dv.y", "= 1"]) + "\n" + one("container") + one("below")
    return text + r.choice(["", "", " ", "\t", "\xa0 "]) + r.choice(["=dv.y", "=dv.y", "= dv.y", "=\"b\"+\"42\""])


def _addresses(md):
    """What each address says: another spelling of a sign is the same."""
    return [unquote(re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", a)) for a in re.findall(rf"https?://[^{JS_BLANK}\n<>]*", md, re.I)]


@pytest.mark.parametrize("around", ["{}", "```\n{}\n```"], ids=["text", "code"])
def test_nothing_near_a_random_definition_is_a_query(around):
    rnd, was_live, near = random.Random(20261227), 0, 0
    for _ in range(8000):
        src = around.replace("{}", _near_a_definition(rnd))
        out = final_markdown(src)
        assert cut_queries(out) == [], (ascii(src), ascii(out))
        assert final_markdown(out) == out, ascii(src)
        assert _addresses(out) == _addresses(src), (ascii(src), ascii(out))        # no invisible character in them
        was_live += bool(cut_queries(src))
        near += bool(cut_queries(out.replace(ZW, "")))        # it is still a definition
    assert was_live > 6000 and near > 2000


@pytest.mark.parametrize("md", ["[a]: https://x.test/\n===", "[a]: https://x.test/?a=1&b=2#c:=d\n[b]: https://x.test/?c[]=3\n\nx = 1", "[^1\\]: See [b](https://x.test/?a=1) x = 1",
                                "[a]: https://x.test/ \"t\"\n[b](https://x.test/?a=1&b=2)", "[a] x = 1", "```ini\n[a]\nb = 1\n```",
                                "```python\nif x[0]: y = 1\n```"])
def test_equals_signs_near_brackets_stay(md):
    assert final_markdown(md) == md


# In and below a definition the price is every "=" outside an address, and
# another spelling in an address behind a sign that may end a title.
@pytest.mark.parametrize("src, want", [
    ("[a]: https://x.test/?a=1&b=2 \"t = u\"\n[b]: https://x.test/?c=3\nx=1", f"[a]: https://x.test/?a=1&b=2 \"t {ZW}= u\"\n[b]: https://x.test/?c=3\nx{ZW}=1"),
    ("[a]: https://x.test/\nsee [b](https://x.test/?b[]=2) x = 1", f"[a]: https://x.test/\nsee [b](https://x.test/?b[%5D=2) x {ZW}= 1"),
    ("[a]: https://x.test/\nhttps://x.test/?_=1&a==&f(x)=2&b\\_=3", "[a]: https://x.test/\nhttps://x.test/?%5F=1&a=%3D&f(x)%3D2&b%5F=3"),
    ("[a]: https://x.test/\nx=1\n\nx=1", f"[a]: https://x.test/\nx{ZW}=1\n\nx=1"),
])
def test_what_a_definition_costs(src, want):
    assert final_markdown(src) == want and final_markdown(want) == want


@pytest.mark.parametrize("line", [
    "x = 1", "name: str = \"a\"", "@name = name", "$x = 5;", "a /= 2", "x := 1", "x[:, 0] = 1", "https://x.test/?a=1&b=2",
    "--out=a/b", "A=https://x.test/", "xlink:href=\"#a\"", "@click=\"go\"", ":class=\"c\"", "if a@b == c:", "x %= 3",
    "x ^= y", "// a = b", "my $x = 5;",
])
def test_an_equals_sign_in_ordinary_indented_code_stays(line):
    md = f"```\nx\n    {line}\n```"
    assert final_markdown(md) == md


# A second run changes nothing, also where the first one's own changes make a
# line another kind of line: no underline, an item that isn't empty any more.
@pytest.mark.parametrize("src", [
    "    1. =x\n\n`\n=\nx`<%\\`$=", "$$[[n]]`\n=\nx`|-|-|\n[[n]]- [ ] $=x$$ `==[a](n)\u2028$=x`",
    "\u2028````\n=\n$$```js\n> > \n\n> ![",
    "2. ```x```- %%\n-\n\t```js\n\x0c```\n\u200b\x85===```x",          # three readings
    "10. | a | b |\n10. | - | - |\n10. \n10. $$\n    \u0661. b\n10. &#36;&#36;\n    $$ \n1)\n    ```\n    $\n    <i> ![[n]]\n    ```\n$$",
], ids=ascii)
def test_what_the_first_reading_changed_is_read_again(src):
    out = final_markdown(src)
    assert live(out) == [] and final_markdown(out) == out, ascii(out)


@pytest.mark.parametrize("src, want", [
    ("[a](https://api.test/x?a$=1)", "[a](https://api.test/x?a%24=1)"),
    ("![a](https://api.test/x?$=1&b$=2)", "![a](https://api.test/x?%24=1&b%24=2)"),
    ("see https://api.test/x?a$=1", "see https://api.test/x?a%24=1"),
    ("[a]: https://api.test/x?a$=1", "[a]: https://api.test/x?a%24=1"),
    ("[a](https://api.test/a;$=1:$=2!$=3)", "[a](https://api.test/a;%24=1:%24=2!%24=3)"),
    # behind a sign that may have ended the address it is text
    ("(https://api.test/a)$=1", f"(https://api.test/a)\\${ZW}=1"),
    ("https://api.test/a$b$$c$(d)$", "https://api.test/a%24b%24%24c%24(d)\\$"), ("[a](https://api.test/?$x=1&$y)", "[a](https://api.test/?%24x=1&%24y)"),
    # no "%%"; and in code, what is seen stays
    ("[a](https://api.test/%$=1)", "[a](https://api.test/%25%24=1)"), ("https://api.test/%$=1", "https://api.test/%25%24=1"),
    ("[a](https://api.test/x#$=1)", "[a](https://api.test/x#%24=1)"), ("[a](https://api.test/?a|$=1^$=2'$=3)", "[a](https://api.test/?a|%24=1^%24=2'%24=3)"),
    ("[a](https://api.test/(b)$=1)", "[a](https://api.test/(b)%24=1)"), ("https://api.test/x#$=1^$=2", "https://api.test/x#%24=1^%24=2"),
    ("`https://api.test/x?a$=1`", f"`https://api.test/x?a${ZW}=1`"),
])
def test_an_address_with_the_query_sign_still_leads_to_the_same_page(src, want):
    assert final_markdown(src) == want and final_markdown(want) == want


# ... and an invisible character in it would not.
@pytest.mark.parametrize("md", [
    "1.  a\n\n    [b](https://x.test/@u?source=1&c[]=2)", "    https://x.test/@u?source=1", "$a$ and\n\n    [b](https://x.test/@u/?a=1)",
    "[a]: https://x.test/?a[]=1\n[b]: https://x.test/?b[]=2&c(d)=3\n[c]: https://x.test/?d[]=2#e:=f",
    "[a]: https://x.test/\nsee [b](https://x.test/?b=2) x = 1",
    "[b](https://x.test/%%=1&%%>=2)", "```\nhttps://x.test/%%=1\n```",
])
def test_an_address_gets_no_invisible_character(md):
    out = final_markdown(md)
    assert re.findall(r"https:[^\s)]*(?:\(d\)\S*)?", out) == re.findall(r"https:[^\s)]*(?:\(d\)\S*)?", md), ascii(out)
    assert final_markdown(out) == out


@pytest.mark.parametrize("md", ["```\n$x[a]: javascript:x\n```", "```\nx[a]: javascript:x\n```", "```\nx[a]:\njavascript:x\n```",
                                "```\nx[a]:\n  java&#115;cript:x\n```"])
def test_a_subscript_with_an_address_behind_it_is_broken(md):
    assert "]:" not in final_markdown(md)


@pytest.mark.parametrize("line", ["for a in b[1]:", "if x[0]:  # why", "x: List[int]: y", "while self.a[-1]:", "y[0]: 1"])
def test_other_subscripts_before_a_colon_stay(line):
    md = f"```python\n{line}\n    print(1)\n```"
    assert final_markdown(md) == md


# Python takes these for white space, Obsidian's readers don't.
@pytest.mark.parametrize("c", ["\x85", "\x1c", "\x1d", "\x1e", "\x1f"], ids=ascii)
def test_what_is_white_space_for_python_only_is_none(c):
    for src in (f" [a]: https://a.io\n{c}\n\"t\" =dv.y", f"```\n [a]: https://a.io\n{c}{c}\n(t)=dv.y\n```"):
        out = final_markdown(src)
        assert cut_queries(src) != [] and cut_queries(out) == [] and final_markdown(out) == out, ascii(out)
    for src in (f"[a]({c}https://a.io)", f"![a]({c}https://a.io/b.png)", f"[a]:{c}https://a.io", f"`[a]({c}https://a.io)`",
                f"```\n[a]({c}https://a.io)\n```", f"```\n[a]:{c}https://a.io\n```", f"```\nx[a]:\n{c}https://a.io\n```", f"```\n[a]({c}app:x)\n```"):
        out = final_markdown(src)
        assert "](" not in out.replace("\\](", "") and "]:" not in out.replace("\\]:", "") and final_markdown(out) == out, ascii(out)
    assert final_markdown(f"a\n{c}\n$$x$$\n\n```\nx\n```") == _pairs(f"a\n{c}\n\\$\\$x\\$\\$\n\n```\nx\n```")
    value = writer._note_value(f"[a]({c}https://a.io)")
    assert "](" not in value or value == "[a](https://a.io)"        # YAML folds U+0085: it is taken out


BLANKS = ["\xa0", "\x0c", "\x0b", "\u3000", "\u1680", "\ufeff", "\x85", "\x1c", "\x1f", "\u2028", "\t"]


@pytest.mark.parametrize("address", ["app:x", "javascript&#58;x", "https://a.io"])
def test_no_blank_hides_an_address(address):
    """Alone, twice, or with spaces around: whichever of them a reader skips."""
    for blank in [x for a in BLANKS for x in (a, a + " ", " " + a, f" {a} ", *(a + b for b in BLANKS))]:
        if address[0] == "h" and not blank.strip(" \t"):
            continue            # an ordinary link
        for src in ("[a]({})", "![a]({})", "[a]:{}", "[a]:\n{}", "> [a]:\n> {}", "```\n[a]({})\n```", "```\n[a]:{}\n```", "```\n[a]:\n{}\n```",
                    "```\n[b\nx[a]:{}\n```", "```\n[b\nx[a]:\n{}\n```", "```\n[b\nx[a]:\n>{}\n```"):
            out = final_markdown(src.format(blank + address))
            left = re.search(r"(?<!\\)\](?:\(|:)", out)
            assert not left and final_markdown(out) == out, (ascii(blank), ascii(out))


@pytest.mark.parametrize("c", [b for b in BLANKS if b != "\t"], ids=ascii)
def test_where_readers_disagree_on_a_blank_both_readings_are_safe(c):
    # An address may end at c or go on behind it: no title stays open in front of code.
    for src in (f"[a]: https://a.io{c}y \"t", f"[a]: https://a.io{c}\"t", f"[a]: https://a.io{c}y{c}\n{c}\"t",
                f"[a]:\nhttps://a.io{c}y{c} (t", f"[a]: https://a.io{c}\u00ad\n\"t"):
        out = final_markdown(f"{src}\n```\nx\")\n[[n]]\n```")
        assert re.search(r"\\[\"(]t\n", out) or "]:" not in out.replace("\\]:", ""), ascii(out)
        assert final_markdown(out) == out
    assert "]:" not in final_markdown(f"```\nx[a]:\napp:{c}x\n```")
    # A line of only c may be empty or not: no maths is kept below it, or around it.
    for maths in (f"a\n{c}\n$$x$$", f"a\n{c}\n$$\nx\n$$", f"$$\nx\n{c}\ny\n$$"):
        assert final_markdown(f"{maths}\n\n```\nx\n```").count(_pairs("\\$\\$")) == 2
    assert final_markdown(f"```{c}\nx\n```") == "```\nx\n```" and final_markdown(f"```js{c}\nx\n```") in ("```js\nx\n```", "```\nx\n```")


# A definition's name can hold a "]: https://" of its own: the real one is behind it.
@pytest.mark.parametrize("quote, end", ['""', "''", "()"])
@pytest.mark.parametrize("name", ["[a\\]: https://a.io]:", "[a\\]:https://a.io]:", "[a\\]:\nhttps://a.io]:", "[`]: https://a.io`]:", "> [a\\]: https://a.io]:",
                                  "[a\\]: https://a.io\\]: https://c.io]:", "[a\\]: https://a.io \"u\"]:", "[a]: https://a.io\n[b\\]: https://a.io]:", "[a]:"])
@pytest.mark.parametrize("address", [" https://b.io ", "https://b.io ", "\nhttps://b.io ", " https://b.io\n", " https://b.io\xa0c "])
def test_no_title_stays_open_behind_any_address(name, address, quote, end):
    out = final_markdown(f"{name}{address}{quote}t\n```\nx{end}\n[[n]]\n```")
    assert f"\\{quote}t\n" in out and final_markdown(out) == out, ascii(out)


@pytest.mark.parametrize("quote, end", ['""', "''", "()"])
def test_a_title_must_end_on_its_own_line(quote, end):
    q, e, a = quote, end, "[a]: https://a.io"
    for src, want in [
        (f"{a} {q}t \\{e}", f"{a} \\{q}t \\{e}"), (f"{a} {q}t \\\\\\{e}", f"{a} \\{q}t \\\\\\{e}"),       # an escaped end is none
        (f"{a} {q}t\n[b]: https://b.io {q}u", f"{a} \\{q}t\n[b]: https://b.io \\{q}u"),
        (f"{a} {q}t\n[b]: https://b.io {q}u{e}", f"{a} \\{q}t\n[b]: https://b.io {q}u{e}"),
        (f"{a} {q}t\nu{e}", f"{a} \\{q}t\nu{e}"), (f"{a}\n{q}t\nu{e}", f"{a}\n\\{q}t\nu{e}"),               # an end further down is none
        (f"{a}\xa0{q}x {q}t", f"{a}\xa0\\{q}x \\{q}t"),        # nor one that is escaped here
        # each sign that may begin one, more of them than the text is read (four times at most)
        (f"{a}\xa0{q}x\xa0{q}y\xa0{q}z {q}t", f"{a}\xa0\\{q}x\xa0\\{q}y\xa0\\{q}z \\{q}t"),
        (a + f"\xa0{q}x" * 9, a + f"\xa0\\{q}x" * 9),
        *[(t, t) for t in (f"{a} {q}t{e}", f"{a} {q}t \\\\{e}", f"{a}\n{q}t{e}", f"{a} {q}t \\{e} u{e}")],
    ]:
        out = final_markdown(f"{src}\n```\nx{e}\n[[n]]\n```")
        assert out == f"{want}\n```\nx{e}\n[[n]]\n```" and final_markdown(out) == out, ascii(out)
