"""Ordinary sources, and what arcus writes for them from input to file.

Used by test_honest_pages.py against the output recorded from 0.13.3. Run as
a program, it records the output of the arcus that is on the import path:

    python _honest_pages.py fixtures/honest_pages.json

No network and no browser: pages are handed in through the URL guard's own
opener (text-only mode), and as a rendered DOM's HTML in the browser's place.
"""

from __future__ import annotations

import email.message
import io
import json
import re
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from arcus.provider_runtime import (
    Factory,
    ProviderRegistry,
    register_defaults,
    using_fetch_policy,
    using_url_guard,
)
from arcus.provider_runtime.providers.html import _athena_fetch_page as fp
from arcus.provider_runtime.providers.html import x_syndication

BT, ZWNJ, ZWJ, ZWSP = "`", "\u200c", "\u200d", "\u200b"
FILL = "<p>" + "An ordinary sentence of an ordinary article, long enough to be one. " * 4 + "</p>"
URL = "https://example.test/articles/page"


def page(body: str, title: str = "An article", tag: str = "article") -> str:
    return (f"<!doctype html><html><head><title>{title}</title></head>"
            f"<body><{tag}>{FILL}{body}</{tag}></body></html>")


PAGES: dict[str, str] = {
    "templates": page(
        "<h1>ERB and JSP by example</h1><p>A tag looks like <code>&lt;%= @user.name %&gt;</code>;"
        " in prose &lt;% if x %&gt; is a statement.</p>"
        "<pre><code>&lt;ul&gt;\n  &lt;% @items.each do |i| %&gt;\n    &lt;li&gt;&lt;%= i %&gt;&lt;/li&gt;\n"
        "  &lt;% end %&gt;\n&lt;/ul&gt;</code></pre>"
        "<pre>&lt;%@ page contentType=\"text/html\" %&gt;\n&lt;c:forEach items=\"${list}\"/&gt;</pre>"),
    "cpp": page(
        "<h2>std::vector and friends</h2><p>Use std::vector or a::b in text, and"
        " <code>std::map&lt;int, std::string&gt;</code> in code.</p>"
        "<pre>#include &lt;vector&gt;\nstd::vector&lt;std::pair&lt;int, int&gt;&gt; v;\nfoo::bar();</pre>"
        "<h3>The <code>operator[]</code> of <code>a::b</code></h3><p>m[k[0]] and m[[1, 2]]</p>"),
    "shell": page(
        "<p>Test with <code>[[ -f \"$x\" ]]</code> or <code>[ -f x ]</code>; old scripts write"
        " <code>`date`</code>, new ones <code>$(date)</code>.</p>"
        "<pre>if [[ -f x &amp;&amp; ! -d y ]]; then\n  d=`date +%F`\n  cat &lt;&lt;EOT &gt; out\n```\nEOT\nfi</pre>"
        "<p>A line of <code>```</code> opens a block, <code>~~~</code> too. x = <code>a</code> = b</p>"),
    "wiki": page(
        "<p>A link is <code>[[Page]]</code>, an embed <code>![[Page#Part]]</code>, a named one"
        " <code>[[Page|name]]</code>. In prose: [[Page]] and {{template|a=b}}.</p>"
        "<pre>== Head ==\n* [[Page]]\n* [https://example.test name]\n[[File:a.png|thumb]]</pre>"
        "<p>Markdown: <code>[a](https://example.test)</code>, <code>[a]: ./x</code>, <code>&lt;br&gt;</code></p>"),
    "tables": page(
        "<table><caption>Operators</caption><tr><th>Op</th><th>Meaning</th></tr>"
        "<tr><td><code>a || b</code></td><td>or, as in <code>x|y</code></td></tr>"
        "<tr><td><code>vector&lt;T&gt;</code></td><td>a | b</td></tr>"
        "<tr><td><code>a::b</code></td><td>[x] &lt;y&gt;</td></tr>"
        "<tr><td><code>[[ x ]]</code></td><td><a href=\"/w|x?a[]=1\">link</a></td></tr></table>"
        "<table><tr><td>one cell with <pre>code | here\nsecond</pre></td></tr></table>"),
    "nested-lists": page(
        "<ul><li>one<pre>line &lt;1&gt;\n\n  line [[2]]\n```\nx::y</pre></li>"
        "<li>two<ol start=\"9\"><li>nine <code>&lt;n&gt;</code><pre>deep &lt;code&gt;</pre></li>"
        "<li>ten<ul><li>deeper<pre>deepest &lt;code&gt;\n\ta tab</pre>after</li></ul></li></ol></li>"
        "<li><pre>only code &lt;x&gt;</pre></li><li>- dash</li></ul><p>After the list.</p>"
        "<ol><li>a<blockquote>quoted <code>&lt;q&gt;</code></blockquote></li></ol>"),
    "quotes": page(
        "<blockquote><p>Quoted <b>bold</b> &gt; more</p><pre>code in a quote &lt;x&gt;\n&gt; y</pre>"
        "<ul><li>item<pre>item code &lt;y&gt;</pre></li></ul></blockquote><p>&gt; a prompt</p>"
        "<blockquote>one<br>two<br><br>three</blockquote>"),
    "long-code": page(
        "<pre>" + "\n".join(f"  {n:04d}  if (a[{n}] &lt; b::c &amp;&amp; d[[{n}]]) {{ return `x`; }}"
                            for n in range(400)) + "</pre><p>End.</p>"),
    "chinese": page(
        "<h1>\u4e2d\u6587\u6807\u9898\uff1a\u4f8b\u5b50</h1><p>\u5168\u89d2\u7b26\u53f7\uff1c\uff05"
        "\u548c\u3010\u62ec\u53f7\u3011\uff0c\u4ee3\u7801 <code>\u53d8\u91cf::\u503c</code>\u3002</p>"
        "<ul><li>\u7b2c\u4e00\u3000\u9879</li><li>\u7b2c\u4e8c</li></ul>", title="\u4e2d\u6587"),
    "joiners": page(
        f"<p dir=\"rtl\">\u0645\u06cc{ZWNJ}\u062e\u0648\u0627\u0647\u0645 \u0643\u0644\u0645\u0629"
        f" \u200f\u0627\u0644\u0639\u0631\u0628\u064a\u0629\u200e</p><p>\u0915\u094d{ZWJ}\u0937 \u0930\u094d"
        f"{ZWNJ}\u0915</p><p>\U0001f468{ZWJ}\U0001f469{ZWJ}\U0001f467 \U0001f3f3\ufe0f{ZWJ}\U0001f308"
        f" <code>\U0001f469{ZWJ}\U0001f4bb</code></p><h2>\u0646\u0645\u06cc{ZWNJ}\u0634\u0648\u062f"
        f" long{ZWSP}word</h2><p>break{ZWSP}here soft\u00adhyphen</p>"),
    "maths": page(
        "<p>If $a &lt; b$ then $$\\sum_{i=0}^{n} x_i \\le \\frac{a}{b}$$ and \\(x\\) or \\[y\\]."
        " So 1 &lt; 2 &amp;&amp; 3 &gt; 2, f : A \u2192 B, a ~ b, {x : x \u2208 A}, 50% off.</p>"
        "<pre>$$\nx &lt; y\n$$</pre>"),
    "icons": page(
        "<p><i class=\"fa\">\uf015</i> Home <i>&#xf121;</i> code \ue8b8 settings &#xE900; \U000f02dc</p>"
        "<h2>\ue80c Icons</h2>"),
    "windows-line-ends": page(
        "<p>First\r\nline</p>\r\n<pre>one\r\n  two &lt;x&gt;\r\n\r\nthree</pre>\r\n"
        "<p>a <code>b\r\nc</code> d</p>\r\n<ul>\r\n<li>x\r\n<pre>y\r\nz</pre></li>\r\n</ul>").replace("\n<", "\r\n<"),
    "pre-with-cr-entities": page("<pre>one&#13;\ntwo&#13;\nthree</pre><p>four&#13;\nfive</p>"),
    "links": page(
        "<p><a href=\"/a_(b)\">parens</a> <a href=\"https://example.test/~user/?a[]=1&amp;b[c]=2\">query</a>"
        " <a href=\"//cdn.example.test/x|y\">bar</a> <a href=\"https://example.test/a\\b\">backslash</a>"
        " <a href=\"/note\">[1]</a> <a href=\"/note\">[[2]]</a> <a href=\"mailto:a@example.test\">mail</a>"
        " <a href=\"https://example.test/a::b\">colons</a> <a href=\"#x\">here</a></p>"
        "<p><img src=\"/i (1).png\" alt=\"A [pic] of a::b\"> https://example.test/plain::x"
        " and www.example.test.</p><p><a href=\"/card\"><h3>Card</h3><p>Text</p></a></p>"),
    "gist-like": page(
        "<h2>" + ZWSP + "Mintlify heading</h2><h3>" + ZWSP + "With <code>a::b</code></h3>"
        "<p>Search</p><ul><li>Embed</li><li>Share<pre>kept code &lt;x&gt;</pre></li></ul>"
        "<p>Was this page helpful?</p><p>Real text.</p>"),
    "bracketed-links": page(
        "<p>[<a href='/top'>Top</a>] [<a href='/i'>Index <code>[0]</code></a>] [[<a href='/n'>1</a>]]"
        " <sup><a href='#fn'>[1]</a></sup> x[<a href='/i'>i</a>][<a href='/j'>j</a>]</p>"),
    "list-that-ends-early": page(
        "<ol><li>one<ol><li>two<ul><li>three</ul>" + "<p>text</p><pre>a &lt;b&gt;\n  c::d [[e]]</pre></ol></ol>"
        "<ul><li>Share<ul><li>x<pre>deep &lt;code&gt;</pre></li></ul></li></ul>"),
    "media": page(
        "<figure><video src=\"/v.mp4\" title=\"A &lt;b&gt; [title]\"></video><figcaption>Fig: a::b *x*</figcaption>"
        "</figure><iframe src=\"https://www.youtube.com/embed/abcdefghijk\" title=\"T\"></iframe>"
        "<details><summary>More</summary><p>Hidden &lt;x&gt;</p></details><hr><p>a<br>b</p>"),
    "code-beginning-with-equals": page(
        "<p><code>= 1 + 2</code>, <code>$= x</code>, <code>a = b</code>, <code> == </code></p>"),
    "adjacent-code": page(
        "<p>http://<code>&lt;host&gt;</code>:8080/ then <code>&lt;b&gt;</code><code>&lt;i&gt;</code></p>"
        "<p>arr[0](<code>&lt;x&gt;</code>) and [a](b <code>&lt;y&gt;</code>)</p>"),
    "title-with-marks": page("<p>x</p>", title="a::b [c] &amp; &lt;d&gt; `e` \u2014 f"),
    # ── pages whose 0.13.3 output was live or damaged (test_honest_pages.CHANGED) ──
    "icon-on-a-mark": page("<p>a <i class=\"material-icons\">&#xE002;</i> warning</p>"),
    "erb-title": page("<p>x</p>", title="What &lt;%= x %&gt; does"),
    "zero-width-in-heading": page(f"<h2>{ZWSP}Long{ZWSP}word and <code>a::b</code></h2>"),
    "address-then-code": page("<p>GET https://api.example.test/<code>&lt;id&gt;</code> now</p>"),
    "odd-addresses": page("<p><a href=\"https://example.test/a\\_b\">x</a> <a href=\"/`q`\">y</a>"
                          " <a href=\"https://example.test/`q`\">z</a>"
                          " <a href=\"https://example.test/?q=[[a]]\">w</a></p>"),
    "deck": ("<!doctype html><html><head><title>Deck a::b</title></head><body><div class=\"reveal\">"
             + "".join(f"<section><h2>Slide {n}</h2><p>Words &amp;amp; a &lt;b&gt; [[c]] d::e "
                       f"{'word ' * 30}</p><ul><li>one<ul><li>two</li></ul></li></ul></section>" for n in range(4))
             + "</div></body></html>"),
}

MARKDOWN = f"""---
title: x
tags: [a, b]
---
# Head

Text with `<div>` and `a::b`, [[Wiki]], ![[embed]], [ok](https://example.test/a) and [no](./b.md).

- item

  ```python
  nested = "<x>"
  ```
- [ ] task

{BT * 3}python
x = "<b>" # [[y]] a::b
<%= z %>
{BT * 3}

{BT * 3}dataviewjs
dv.pages()
{BT * 3}

| a | b |
|---|---|
| `x\\|y` | <br> |

> quote
> {BT * 3}js
> x
> {BT * 3}

[ref]: https://example.test/r
1. one
2. two

    indented <code>

{BT * 2}a {BT} b{BT * 2} and `=1` end. Persian \u0645\u06cc{ZWNJ}\u062e\u0648\u0627\u0647\u0645.
"""
TEXT = ("Notes\n\nstd::map<int> x; `cmd` [[ -f y ]]\n\n    indented\n~~~\nx\n~~~\n"
        "1. a\n- b\n<%= erb %>\n$$x$$ \u0915\u094d\u200d\u0937\n")
POST = {"text": "Look: a::b &lt;c&gt; `d` [[e]] \u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645 https://t.co/abc",
        "created_at": "2026-01-02T00:00:00Z", "user": {"screen_name": "someone"},
        "entities": {"urls": [{"url": "https://t.co/abc", "expanded_url": "https://example.test/a_(b)?x[]=1"}]},
        "quoted_tweet": {"text": "quoted &amp; <x>\nsecond::line", "user": {"screen_name": "other"}},
        "photos": [{"url": "https://pbs.example.test/a.jpg"}]}


class _Response(io.BytesIO):
    status = 200

    def __init__(self, body: bytes, url: str) -> None:
        super().__init__(body)
        self.url, self.headers = url, email.message.Message()
        self.headers["Content-Type"] = "text/html; charset=utf-8"

    def geturl(self) -> str:
        return self.url


def rendered(html: str) -> str:
    """The page as a browser hands it over: line ends normalised, and numeric
    entities as the characters they stand for (outerHTML writes only a few)."""
    html = html.replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"&#(?:x([0-9a-f]+)|(\d+));",
                  lambda m: chr(int(m[1], 16) if m[1] else int(m[2])), html, flags=re.I)


class RenderedPage:
    """The browser page _render_via_html2md reads, with a fixed DOM."""

    url = URL

    def __init__(self, html: str) -> None:
        self.html = html

    def evaluate(self, script, *_args):
        return self.html if "outerHTML" in script else 0

    def __getattr__(self, _name):       # goto, waits: nothing to do
        return lambda *_a, **_k: None


def run(raw: str, out: Path, **kw) -> str:
    """Factory.run on one input: the note and the JSON, without the run's own time and place."""
    registry = ProviderRegistry()
    register_defaults(registry)
    Factory(registry).run(raw, out_dir=out, **kw)
    texts = [p.read_bytes().decode("utf-8") for p in (*out.glob("*.md"), *out.glob("*.json"))]
    joined = "\n=====\n".join(texts).replace(str(Path(raw).parent) + "/", "/in/")
    return re.sub(r"\d{4}-\d\d-\d\dT[\d:.]+\+00:00", "NOW", joined)


def text_only(html: str, out: Path, url: str = URL, **kw) -> str:
    def opener(req, **_kw):
        return _Response(html.encode("utf-8"), url)

    with using_fetch_policy(text_only=True), using_url_guard(lambda _u: None, urlopen=opener):
        return run(url, out, **kw)


def in_browser(html: str, out: Path, url: str = URL) -> str:
    with patch.object(fp, "_run_guarded",
                      lambda _fn, u, *_a: fp._render_via_html2md(RenderedPage(rendered(html)), u)), \
            using_url_guard(lambda _u: None, urlopen=lambda req, **_kw: _Response(html.encode("utf-8"), url)):
        return run(url, out)


def outputs(base: Path) -> dict[str, str]:
    got: dict[str, str] = {}
    for name, html in PAGES.items():
        got[f"{name}, text only"] = text_only(html, base / f"{name}-t")
        got[f"{name}, browser"] = in_browser(html, base / f"{name}-b")
    for name, text in (("notes.md", MARKDOWN), ("notes.txt", TEXT)):
        source = base / name
        source.write_text(text, encoding="utf-8")
        got[name] = run(str(source), base / f"{name}-out")
    with patch.object(x_syndication, "fetch_json", lambda _tid: POST):
        got["x post"] = run("https://x.com/someone/status/1", base / "x")
    return got


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        Path(sys.argv[1]).write_text(
            json.dumps(outputs(Path(tmp)), ensure_ascii=True, indent=1) + "\n", encoding="utf-8")
