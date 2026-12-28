# Integrating Arcus into your application

Arcus exposes **two first-class, supported integration surfaces**:

- **Python apps** use the **library API** (`arcus-provider-runtime`) — the
  pattern Athena uses in production. Start at [The core pattern](#the-core-pattern).
- **Non-Python consumers** (e.g. Peitho, a Node service) use the **CLI
  contract** — argv + an NDJSON event stream on stderr + exit codes, which Arcus
  commits to keeping semver-stable. Start at
  [Integrating via the CLI](#integrating-via-the-cli-node-and-other-non-python-consumers).

Both are fully supported; pick the one that matches your runtime.

For the conceptual overview (providers, output shapes, the single-source
contract) read [what-arcus-does.md](./what-arcus-does.md) first. For exactly what
network egress each provider needs (to sandbox extraction), see
[providers-network.md](./providers-network.md).

## Install

```bash
pip install "arcus-provider-runtime[html,pdf,office]"
```

Pick only the extras you need (`html`, `pdf`, `office`, `image`, `docling`, or
`all`). Some providers need non-Python tools on the host:

| Provider | Also requires |
|---|---|
| `html` | Chromium (`python -m playwright install chromium`) **and** `node` on `PATH` (the vendored `html2md.mjs` converter) |
| `youtube` | `yt-dlp` (`pip install yt-dlp` is pulled in by the base package; the binary must be runnable) |
| `pdf` / `docs` / `image` | nothing beyond the Python extras |

> **High-fidelity option:** installing the `[docling]` extra makes **Docling** the
> primary engine for `pdf`/`docs`/`image` — layout- and table-structure-aware
> Markdown. It's heavier (torch + models) and slower; without it those providers
> use their fast lightweight extractors. `pip install "arcus-provider-runtime[docling]"`.

> One package, `arcus-provider-runtime` (on PyPI), ships **both** the library and
> the `arcus` CLI (the CLI is pure-stdlib, so it bundles for free). Python apps use
> the library API below; non-Python consumers use the CLI contract (see
> [Integrating via the CLI](#integrating-via-the-cli-node-and-other-non-python-consumers))
> — both surfaces are supported, from the same install.

## The core pattern

`Factory.run()` does detect → cache-check → extract → write, and **returns an
exit code** (`int`). It writes `<slug>.md` + `<slug>.json` into the `out_dir`
you pass; you read those files for the result.

```python
import json
import tempfile
from pathlib import Path

from arcus.provider_runtime import (
    EXIT_CODES, Factory, ProviderRegistry, register_defaults,
)

# Build the factory ONCE and reuse it across many extractions.
registry = ProviderRegistry()
register_defaults(registry)          # registers youtube, pdf, docs, text, image, html
factory = Factory(registry)


def extract(source: str) -> dict:
    """Extract one URL/file path. Returns arcus's JSON payload dict.
    Raises RuntimeError on failure."""
    # Optional cheap probe: which provider would handle this? (no network)
    match = factory.detect(source)   # -> (provider, detection) | None
    if match is None:
        raise RuntimeError(f"no arcus provider matches: {source}")

    with tempfile.TemporaryDirectory(prefix="arcus-") as tmp:
        out_dir = Path(tmp)
        exit_code = factory.run(source, out_dir=out_dir, force=False)
        if exit_code != EXIT_CODES["SUCCESS"]:
            raise RuntimeError(f"arcus extraction failed (exit {exit_code}): {source}")
        payload = json.loads(next(out_dir.glob("*.json")).read_text(encoding="utf-8"))
    return payload
```

Then use the payload:

```python
payload  = extract("https://www.youtube.com/watch?v=…")
text     = payload["text"]                              # markdown body
meta     = payload["metadata"]                          # source/title/slug/author/…
segments = payload["segments"]                          # [{start_ms,end_ms,text}, …]
images   = payload.get("extractor_detail", {}).get("images", [])
```

### Notes that matter in practice

- **`text` is safe to write into a note, `metadata` is not.** `text` and each
  segment's text are finished, inert Markdown, each by itself. Joined on one line
  they may not be: join segments with a line end, or pass the
  joined text through `final_markdown`. `metadata` (title, author, description)
  and `extractor_detail` are the source's plain text: escape them before you
  write them into Markdown, HTML or a template.
- **Every `::` holds an invisible character, in code too.** `std::string`,
  `Vec::new()` or `Data.Map::Map` copied from a note doesn't compile until it is
  removed. Dataview reads `::` as the sign of a field, in code blocks too, so a page
  could set one. In a link's address the second colon is written `%3A`.
- **Pictures from the web stay, and Obsidian loads them** when the note is
  opened, so their server learns of it. Links stay too, if they go to
  `http`/`https`. A mail address stays as text; Obsidian makes a `mailto:` link
  of it by itself.
- **`text` holds invisible characters on purpose.** A zero-width space (U+200B)
  splits what Obsidian or a plugin would act on. **Code blocks have it too:**
  between `<` and a letter, `/`, `!`, `?` or `%`; in every `::`; in `![`; in
  `$=` and `` `= ``; in the TeX commands `\href`, `\mmlToken`, `\unicode`,
  `\char` and `\U{` (`C:\Users` and `\U0001F600` stay as they are, but for the
  next case); between two `$` of a paragraph, in text too, behind the backslash
  of `\n` and the like (`"$a\n$b"`) and before a `:` that a blank, a `'`, a `>`
  or a backtick stands in front of (`$x ? 1 : $y`), behind some at a line's end, and in every `$$` (a
  quote with a line of only `>` in it counts as one paragraph); in a property
  behind every backslash and before such a `:`, with a `$` or without; in some links; in
  a fence that names a plugin's language, inside a longer block; and before a `=`
  that begins a line, that stands behind four or more columns of blank or a tab (`a     = b`), that follows an address, a
  mail address or `$…$` at the start of an indented line (`    a/b = 1`), or that
  stands in a line like `[name]: address` or below one, up to the next blank
  line, but not in an address. So `#include <stdlib.h>`, `List<String>` or
  `std::string` copied from a note **doesn't compile until U+200B is removed**,
  and the error doesn't show why. On 400 real documentation pages this touched
  325 of 2,449 code blocks (13%); 73% of the characters there stand behind a
  `<`. On 1,000 `.md` files it touched 646 of 4,493 (14%). The JSON's `text` and
  `segments` have the same characters. Don't strip them from anything that goes
  into a note.
- **Formulas in the text show as their source, with few exceptions.** Every `$` in
  text gets a backslash (`\$x^2\$`), so Obsidian shows `$x^2$` as it is written. A
  formula is still drawn when a table shows a property that holds one, and in a few
  rare layouts. A formula from a page can do more than show maths. As a second
  safeguard, TeX commands and double colons between two `$` hold the invisible
  character too, in code as well. Drawing is to come back in a later version. In a
  link's address `$` is written `%24`, the same address in another spelling. In an address that stands in the text by itself a
  `$` behind a bracket, a quote, a `*` or a `|` gets the backslash instead, since the
  address may have ended there.
- **Three kinds of Dataview query of your own are not protected by 0.13.4. Change
  them now**, also in DataviewJS and in inline queries. The note is inert as it
  stands, and so is each property and each list item shown by itself. But arcus can't
  see the text that a query puts together from captured notes, and a source can be
  written to abuse that.

  | Your query | Not protected | Write instead |
  |---|---|---|
  | joins values with a colon | `LIST title + ": " + author` | `LIST title + " by " + author`, or a column for each: `TABLE title, author` |
  | puts the text of list items or tasks on one line | `LIST join(file.lists.text, ", ")`, `dv.markdownTaskList(…)` | `LIST file.lists.text` or `TASK`, which show each item by itself |
  | puts backticks around a value | ``LIST "`" + title + "`"`` | `LIST title` |

- **What was tried in the running Obsidian** (1.16.2 on Linux, with Dataview 0.5.70
  and Templater 2.27.0): 75 notes made with this last step from hostile pages, files
  and texts. 66 were opened in the reading view: nothing in them acted, the formulas
  that were still drawn included. 34 were opened in Live Preview: in 20 nothing
  acted, and 14, most of them with formulas, could not be measured there. 9 of those
  14 were opened only there, so they have no result. Of the queries in the table
  above only `TABLE title, author` was run. What the table says of the others comes
  from Dataview's code and from tests with the parsers.
- **Diagrams are not drawn either.** A ```` ```mermaid ```` block is plain code.
- **Python in a code block mostly stays as it is.** `if x[0]:`, `for a in b[1]:`
  and `x = 1` do. A `]:` gets the character when no name, `)` or `]` stands
  before its `[` and it ends the line or an address may follow (`case [x, y]:`,
  `"a"[0]:`), and so does `x[0]: a:b`.
- **An invisible character in an address would lead to another page**, so there
  signs are written another way.
  **Below a line like `[name]: address`**, up to the next blank line, a `=`
  right behind a sign is respelled too, in code as well: `?b[]=2` becomes
  `?b[%5D=2`. Behind `"`, `#`, `'`, `(`, `)` or another `=`, the `=` itself
  becomes `%3D`. Most pages read that the same, but a server may not take it
  for the sign between a name and its value (`?f(x)=1`).
- **A `text` never begins with `---`.** A page's first line across becomes
  `***`, which looks the same. Written into a file without properties of its
  own, `---` would begin some, with whatever the page says in them. So don't
  give `final_markdown` a whole note: its own properties would go.
- **Only what Obsidian itself, Templater and Dataview run is covered.** Not covered
  are other plugins that read inline code, for example Meta Bind, Buttons or Dice
  Roller.
- **Notes captured with 0.13.3 or earlier are not changed.** Capture the source
  again with `--force` to replace one.
- **The last step is not a cleaner for raw Markdown.** It expects text that a
  provider has already escaped. A provider of your own, or a caller that builds
  an `ExtractionResult` by hand, escapes the source's text first.
- **The note's frontmatter has the same split** in `<%`, in `$=`, in every value
  behind every backslash and before some colons, with a `$` or without, and wherever a
  value would act when a table draws it, so a value there can differ from the
  true one in the JSON by that character. The colons are those behind a blank, a `'`,
  a `>`, a backtick, or **any letter or sign that isn't ASCII** (`Café: a history`,
  `東京: 旅`, `“Quoted”: title`), and some in front of a `%`. A search for the typed text
  doesn't find such a value.
- **An address or a path in the frontmatter can differ too, and then its link opens
  another page or none.** It happens with `https://ru.wikipedia.org/wiki/Категория:Физика`,
  with `https://x.com/search?q=from:%40foo&until=2026:01` and with `C:\Users\x\a.md`. An
  address of plain letters, digits and `/ ? & = # . - _ : + , ; ( ) @`, without `::`, stays
  as it is (`https://en.wikipedia.org/wiki/Category:Physics`). **The true address is in the JSON.**
  A program takes it from there, never from the note.
- **Reuse the factory.** Construction is cheap but registering providers each
  call is wasted work; build it once at startup.
- **`out_dir` is yours to choose.** Pass a real cache directory if you want
  Arcus's built-in cache-hit behavior across runs; pass a `TemporaryDirectory`
  (as above) if you only want the in-memory payload and will persist it
  yourself.
- **`force=True`** re-extracts even on a cache hit. It replaces the note only if
  that is still as arcus wrote it, by the `.json` beside it. A note that was
  edited, or whose `.json` is gone, stays, and the new one is written as
  `<slug>--<hash>.md`: read the path from the `success` event. Changed pictures
  are told by their size.
- **Arcus is chatty on stderr/stdout** (Playwright, yt-dlp). If that pollutes
  your output, redirect FDs around the `factory.run()` call (Athena wraps it in
  a `_silence_fds()` context manager).
- **`factory.run` never raises** for provider failures — it returns a non-zero
  exit code and writes a `status: failed` stub. Check the exit code. A finished
  note is never replaced by a stub: then only the `failed` event tells.

### Restricting which URLs Arcus fetches (URL guard)

If you pass Arcus URLs you don't trust, checking the URL you hand it is not
enough: a page can redirect, refresh, script a navigation, or embed frames and
sub-requests that point somewhere else. Install a **URL guard** and Arcus calls
it on every URL it is about to fetch — the input, every redirect hop, every
browser navigation and sub-request, every yt-dlp request:

```python
from arcus.provider_runtime import set_url_guard, using_url_guard, UrlRefusedError

def my_policy(url: str) -> None:
    if not is_allowed(url):          # your rules: private ranges, allowlists, ...
        raise PermissionError("not allowed")   # any exception = refuse

set_url_guard(my_policy)             # process-wide; set_url_guard(None) removes it
# or scope it:
with using_url_guard(my_policy):
    code = factory.run(url, out_dir=out)
```

- **No guard set = unchanged behavior.** The guard is opt-in; Arcus ships no
  policy of its own.
- **A refused page is an error, never an empty result.** `factory.run` returns
  `URL_REFUSED` (12) and the `failed` event carries `refused_url`; calling a
  provider's `extract()` directly raises `UrlRefusedError`. A refused
  *sub-resource* (an image, frame, script, WebSocket, popup) is simply blocked
  and the page is still extracted.
- **Module-level on purpose:** some fetches happen outside `extract()` (e.g.
  `predict_slug` metadata lookups), so the guard is process-wide rather than a
  field on `ExtractionContext`.
- **Pinned-address opener (optional):** `set_url_guard(policy, urlopen=my_open)`
  routes Arcus's plain-HTTP fetches through your own `urlopen`-compatible opener
  (e.g. one that connects to the exact address your policy approved). Your
  opener then owns redirect-hop checks; Arcus still checks the first and final URL.
- **Guard contract:** return `None` to allow, raise to refuse. Any other return
  value (e.g. `True`/`False` from a predicate) is treated as a refusal.
- **Your guard also sees IP addresses.** Besides the URLs being fetched, Arcus
  calls it with `scheme://<ip>:<port>/` for each address a hostname resolves to
  (IPv6 in brackets), and connects only to addresses that pass. A
  hostname-allowlist guard must also allow the addresses its hostnames resolve to.
  (Not in gate mode, below.)
- **Through your own egress proxy (gate mode, optional):**
  `set_url_guard(policy, upstream_proxy="http://job:TOKEN@127.0.0.1:8899")`
  (or the same argument to `using_url_guard`) sends every connection Arcus
  makes under the guard as an HTTP CONNECT tunnel through your forward proxy,
  with Basic proxy auth. That covers plain fetches, redirect hops, and the
  headless browser and yt-dlp with all their sub-requests. Arcus then never
  resolves a target name itself, so no lookup leaves the machine outside your
  proxy. Your guard still sees every URL by name but no IP addresses, so the
  proxy must apply the address policy (refuse private, loopback and link-local
  results after its own lookup). A 403 from the proxy becomes `URL_REFUSED`. An
  unreachable proxy, or any other answer, fails the fetch as a network error
  (not `URL_REFUSED`), and Arcus never falls back to a direct connection. The token never appears in an error. It
  must be set explicitly: `HTTP(S)_PROXY` and system proxy settings stay
  ignored under a guard. It can't be combined with `urlopen=`.
- **Scoping:** `set_url_guard` is the process default; `using_url_guard` applies
  to the current thread / async task only. Each fetch keeps the guard it started
  with. New threads and **thread-pool workers do not inherit a
  `using_url_guard` scope** — if you extract from a pool, use `set_url_guard`
  (or run the work in `contextvars.copy_context()`). Arcus emits a one-time
  `RuntimeWarning` when a fetch starts unguarded while a scope is active in
  another thread.
- **Pair it with egress sandboxing** for network-level guarantees (see
  `providers-network.md`).

### How Arcus identifies itself (fetch policy)

By default each fetch path sends its own User-Agent, and some of them look like
a desktop Chrome, because some sites serve nothing to bots. A crawler or
collector that must identify itself honestly sets a fetch policy:

```python
from arcus.provider_runtime import honest_user_agent, set_fetch_policy, using_fetch_policy

set_fetch_policy(user_agent=honest_user_agent("https://example.org/our-crawler"))
# -> "arcus/<version> (+https://example.org/our-crawler)"; set_fetch_policy() resets
with using_fetch_policy(user_agent="MyCollector/2.0 (+https://example.org)"):
    ...
```

Every request then carries exactly that agent, with or without a URL guard:
plain fetches, HEAD probes and downloads with their redirect hops (any agent a
call site set is replaced), the headless browser (the header and
`navigator.userAgent`, for the page and all its sub-resources) and yt-dlp. Its
scoping is the same as the URL guard's, with one difference to note:
`using_fetch_policy` sets a complete policy for its block, so a setting you
don't pass there takes its default, not the process policy's value. The agent
must be printable ASCII.

The same policy can make Arcus a polite crawler (both off by default):

```python
set_fetch_policy(user_agent=honest_user_agent("https://example.org/our-crawler"),
                 robots=True, min_interval=5.0, state_dir="~/.cache/my-collector")
```

- **`robots=True`**: before every request (plain fetches, HEAD probes,
  downloads and each redirect hop, the browser's page, and every yt-dlp
  request), Arcus applies the site's robots.txt (RFC 9309) for your agent's
  product token, the part before the first `/`. A disallowed URL raises
  `RobotsDisallowedError`, a `UrlRefusedError` (exit `URL_REFUSED`), and is
  never requested. robots.txt is fetched through the same path (guard, upstream
  proxy and agent apply). A 4xx answer allows everything; a 5xx answer or a
  network failure refuses the whole site. With a `state_dir` it is cached on
  disk for a day. The browser follows redirects itself, so a page that ends on
  a disallowed URL is refused after the fact and its text discarded.
- **`min_interval`**: requests to one site (scheme, host and port) are at least
  this many seconds apart, or the site's `Crawl-delay` if that is longer (capped
  at 60 s). This needs a `state_dir`: the last request time is kept there under
  a file lock, so separate processes take turns.
- **`text_only=True`**: no browser, no page JavaScript, no yt-dlp and no file
  downloads. A web page is fetched once (guard, upstream proxy, agent,
  robots.txt and rate limit all apply) and its static HTML is converted with
  the same cleanup as a browser capture. Images and media are listed by URL,
  never fetched. Anything that can't be read that way is refused, never
  returned empty. A page with almost no text without its scripts raises
  `NeedsJavaScriptError`. A response that isn't a web page or plain text, or is
  over 5 MB, raises `NotTextError`. X threads, deep capture, videos and
  PDF/Office/image files raise `TextOnlyRefusal`. All three are
  `UrlRefusedError`s (exit `URL_REFUSED`).
- **Gate mode with robots.txt uses text-only mode.** The browser and yt-dlp
  follow redirects themselves, so robots.txt can only catch a redirect to a
  disallowed URL after it was requested. With an `upstream_proxy` and
  `robots=True` both on, they are refused (`TextOnlyRefusal`): use
  `text_only=True`, or pass `allow_browser=True` to accept the limit.

## Types reference

All importable from `arcus.provider_runtime`:

```python
ExtractionResult       # what a provider returns internally (mirrors the .json)
  .status              # "success" | "failed"
  .kind                # "youtube" | "pdf" | "docs" | "text" | "image" | "html"
  .extractor_detail    # dict — provider-specific (e.g. {"images": [...]})
  .metadata            # SourceMetadata
  .text                # str — the markdown body
  .segments            # list[Segment]
  .extracted_at        # ISO-8601 str
  .error / .exit_code  # set on failure

SourceMetadata
  .source .source_id .title .slug
  .author .duration_ms .posted .language   # optional, may be None

Segment(start_ms, end_ms, text)            # frozen
DetectionResult(kind, source_id, raw, metadata)
ExtractionLimits(max_text_chars=50_000)    # docs text cap; None = no cap
```

### `extractor_detail` — provenance + structure signals

`extractor_detail` is a provider-specific dict. Beyond per-provider extras (e.g.
`images` for X.com), two keys carry the R4/R5 contract:

- **`structured`** (`bool`) — `True` when extraction preserved document structure
  (headings/lists/tables): the **Docling** backend (when installed) for
  pdf/docs/image, the `pymupdf4llm` tier for PDF, the pure-pip `[office]` tier
  (`openpyxl` / `python-pptx` / `python-docx`) or `pandoc` for office docs, and
  always-true for the `text` passthrough. `False` means a flattened fallback tier
  ran (e.g. `pdftotext`, or the office `zipfile` walk), so downstream
  structure-derived features (outlines from headings, tables → comparison layouts)
  are unreliable. The `extractor` field names the exact tier that ran (e.g.
  `"openpyxl"`, `"python-pptx"`, `"pandoc"`, `"zipfile"`, `"docling"`).
- **`locators`** (`list`) — source positions parallel to `segments`, so each
  `segments[i]` is traceable back to the original. Shape:
  `[{"segment": <int index into segments>, "<unit>": <value>}, …]` where `<unit>`
  is `"page"` (PDF and any Docling-extracted source, 1-indexed), `"sheet"` (xlsx
  fallback, sheet name), or `"slide"` (pptx fallback, 1-indexed slide number). The
  Docling backend emits `"page"` locators uniformly across pdf/docs/image. Empty
  for providers/tiers with no discrete unit (e.g. HTML, and flattened fallbacks
  like `pdftotext` or docx).

```python
payload["extractor_detail"]["structured"]   # True | False
payload["extractor_detail"]["locators"]      # e.g. [{"segment": 0, "page": 1}, ...]
```

### Text length (`truncated`)

Arcus never shortens extracted text silently.

- **PDF** text comes back whole on every tier. Its size is bounded by the page
  budget (`PdfLimits.max_pages`, below).
- **docs** (docx, xlsx, pptx, epub) text is capped at
  `ExtractionLimits.max_text_chars` (default 50,000 characters;
  `factory.run(..., extraction_limits=ExtractionLimits(max_text_chars=None))`
  turns the cap off). When the cap cuts, `extractor_detail` says so:

```python
payload["extractor_detail"].get("truncated")         # True only when text was cut
payload["extractor_detail"].get("truncated_reason")  # "max_text_chars"
payload["extractor_detail"].get("original_chars")    # length before the cut
```

For docs, `truncated` is absent when nothing was cut. X posts always carry
`truncated` (`false` when complete), with `truncated_reason: "no_session"` when
a long post was read without a session.

### Web page media (`videos`, `audio`)

The `html` provider keeps a page's embedded media where it sits in the body:
`[Video: <title>](<url>)` or `[Audio: <title>](<url>)`, then its caption as an
italic line. The same items, in page order, so you don't have to parse markdown:

```python
payload["extractor_detail"].get("videos")
# [{"url": "https://www.youtube.com/watch?v=…", "kind": "embed", "poster": "https://…",
#   "title": "…", "caption": "…"}, ...]
#  kind: hls | mp4 | webm (a video file or stream) | embed (YouTube, Vimeo, Loom,
#  Wistia, Dailymotion, Twitch, TikTok: the video's page, or for Wistia and
#  TikTok, whose iframe doesn't name the page, the player URL)
payload["extractor_detail"].get("audio")
# [{"url": "https://ex.test/ep1.mp3", "kind": "mp3", "poster": None, "title": "…", "caption": ""}, ...]
#  kind: mp3 | m4a | aac | ogg | opus | wav | flac | webm | audio (an audio file) |
#  embed (Spotify, Apple Podcasts, SoundCloud: the page, or the player URL when
#  the embed names no page)
```

Each key is present only when the page has such media. Nothing is fetched:
the URLs come from the page. Iframes of other sites and non-http(s) sources
are left out.

### PDF figures (`figures`, `figures_skipped`)

The `pdf` provider keeps figures (both the Docling and the `pymupdf4llm` tier).
Each kept figure is saved as a PNG under `<slug>.figures/` next to `<slug>.md`
and referenced in the markdown where the figure sits:
`![Figure 2: …](<slug>.figures/figure-02-p3.png)`. The same list, so you don't
have to parse markdown:

```python
payload["extractor_detail"]["figures"]
# [{"file": "<slug>.figures/figure-01-p1.png", "page": 1,
#   "caption": "Figure 1: …", "width": 750, "height": 500, "bytes": 41230}, ...]
payload["extractor_detail"]["figures_skipped"]
# [{"page": 1, "reason": "too_small", "caption": ""}, ...]
#  reason: too_small (decorative) | max_figures | too_large | max_total_bytes | unreadable
payload["extractor_detail"].get("pages_skipped")
# [{"page": 7, "reason": "page_too_large", ...}, {"pages": "2001-2400", "reason": "max_pages"}]
payload["extractor_detail"].get("ocr")
# "disabled_after_error: …" when the OCR step failed and the PDF was read without OCR
```

- **Bounds** — `FigureOptions(max_figures=50, max_total_bytes=50_000_000,
  min_side_pt=40.0, max_image_megapixels=50.0, enabled=True)`, passed as
  `factory.run(..., figures=...)` or `ExtractionContext(figures=...)`; CLI:
  `--max-figures N` (`0` = keep none). Over a bound the document still extracts
  and the rest are listed in `figures_skipped`.
- **Page budget** — `PdfLimits(max_pages=2000, max_page_megapixels=50.0,
  render_dpi=300.0)` (`factory.run(..., pdf_limits=...)`). Checked from page
  sizes before anything is rendered: over-budget pages and pages past the cap
  are not processed and are listed in `pages_skipped`; a PDF with no page inside
  the budget fails with a clear error.
- **Calling a provider directly** — the PNG bytes are on `result.assets`
  (`Asset(path, data)`, `path` relative to the output directory); `factory.run`
  writes them for you. Re-extracting a source replaces its own `<slug>.figures/`;
  another source with the same slug gets its own `<slug>--<hash>.figures/`.
- The `pdftotext` fallback tier has no images, so it keeps no figures.
- Known limit (`pymupdf4llm` tier): that tier doesn't output some images at all
  (very small or flat-colour images, or images clear of any text), so they never
  reach the figure bounds and don't appear in `figures_skipped`. On that tier,
  `figures_skipped` lists only what arcus itself skipped; the Docling tier reports
  every picture it detected.

### Exit codes (`EXIT_CODES`)

| Name | Code | Meaning |
|---|---|---|
| `SUCCESS` | 0 | extracted (or cache hit) |
| `INVALID_ARGS` | 2 | bad arguments |
| `PROVIDER_PRIMARY_FAILED` | 10 | the matched provider's primary path failed |
| `PROVIDER_FORCED_NO_MATCH` | 11 | a forced provider didn't match |
| `URL_REFUSED` | 12 | your URL guard refused a URL arcus was about to fetch |
| `PROVIDER_FALLBACK_FAILED` | 20 | the fallback path also failed |
| `TOOL_NOT_AUTHENTICATED` | 21 | an external tool needs auth (e.g. NLM) |
| `EXTRACTORS_EXHAUSTED` | 30 | no provider matched the input |
| `VIDEO_RESTRICTED` | 40 | private / age- / region-locked video |
| `RATE_LIMITED` | 41 | upstream rate limit |

## A worked example: wiring Arcus into Peitho

Peitho turns one or more sources into presentations. Arcus is its ingest layer:
each source URL/file becomes normalized text + metadata that Peitho maps into
its ContentIR.

```python
# peitho/ingest/arcus_source.py
import json, tempfile
from pathlib import Path
from arcus.provider_runtime import EXIT_CODES, Factory, ProviderRegistry, register_defaults

_registry = ProviderRegistry()
register_defaults(_registry)
_FACTORY = Factory(_registry)            # module-level singleton


def load_source(source: str) -> "SourceDoc":
    """Extract one URL/file and adapt it into Peitho's SourceDoc.
    Single source per call — Peitho's pipeline loops for multi-source decks."""
    with tempfile.TemporaryDirectory(prefix="peitho-arcus-") as tmp:
        out = Path(tmp)
        code = _FACTORY.run(source, out_dir=out, force=False)
        if code != EXIT_CODES["SUCCESS"]:
            raise IngestError(f"arcus failed (exit {code}) for {source}")
        payload = json.loads(next(out.glob("*.json")).read_text(encoding="utf-8"))

    md = payload["metadata"]
    return SourceDoc(
        title=md["title"],
        body_markdown=payload["text"],
        author=md.get("author"),
        kind=payload["kind"],                 # youtube|pdf|docs|text|image|html
        # timestamps let Peitho deep-link slides back to a video moment:
        segments=payload["segments"],
        images=payload.get("extractor_detail", {}).get("images", []),
        source_url=md["source"],
    )
```

That single adapter gives Peitho YouTube transcripts, PDFs, office docs, and web
articles through one code path. The flagship "ingest a YouTube transcript / mix
several videos into one deck" demo is exactly: call `load_source()` per video,
then synthesize across the returned `SourceDoc`s in Peitho's own layer — Arcus
stays single-source, Peitho owns the multi-source synthesis.

## Integrating via the CLI (Node and other non-Python consumers)

If your app isn't Python, you integrate by spawning the `arcus` CLI as a
subprocess and reading its NDJSON event stream. This is a **first-class,
supported integration surface** — not a fallback. The three things you bind to:

1. the **argv shape** (`arcus <input> --out <dir> --json-log --keep-intermediates`),
2. the **NDJSON event schema** emitted on stderr, and
3. the **exit codes** (see the [exit-codes table](#exit-codes-exit_codes)),

are a **semver-stable contract**. Arcus commits to keeping them backward
compatible within a major version: events and keys may be *added*, but existing
event names, the keys documented below, their snake_case spelling, and exit-code
meanings will not change or be removed without a major bump.

Install the CLI with `pipx install arcus-provider-runtime` (the `arcus` binary
ships inside that one package).

### Spawn command

```bash
arcus <input> --out <dir> --json-log --keep-intermediates
```

- `<input>` is **generic** — a URL *or* a local file path. The provider is
  auto-detected; you do not tell Arcus which kind it is.
- `--out <dir>` is where `<slug>.md` + `<slug>.json` are written.
- `--json-log` turns on the NDJSON event stream (below).
- `--keep-intermediates` keeps any intermediate artifacts on disk for
  inspection / debugging.

### The NDJSON event schema

With `--json-log`, Arcus writes **one JSON object per line to stderr** (the same
lines are also appended to `<out_dir>/.log/extract-log.ndjson`). stdout is not
part of this contract — read **stderr** line-by-line and `JSON.parse` each line.

Every event has:

- **`event`** — the single discriminator key. One of:
  `started`, `detected`, `fetching`, `extracting`, `cache_hit`, `success`, `failed`.
  (There is **no** `status` key in the event stream.)
- **`ts`** — ISO-8601 UTC timestamp string.

Per-event fields (all keys are **snake_case** — `source_id`, `md_path`,
`json_path` — map them to your own camelCase):

| `event` | Fields | Terminal? | Notes |
|---|---|---|---|
| `started` | `raw` | no | `raw` is the input string you passed. |
| `detected` | `kind`, `source_id` | no | Provider chosen. **Not guaranteed exactly once** — a non-fatal predict-slug warning is also emitted as a `detected` event carrying extra `warning:"predict_slug_failed"` + `error`. |
| `fetching` | `kind`, `source_id` | no | Progress between detection and the terminal event. Not all providers emit this (local files skip `fetching`). |
| `extracting` | `kind`, `source_id` | no | Progress; likewise not always emitted. |
| `cache_hit` | `kind`, `source_id`, `slug`, `md_path`, `json_path` | **yes** | Result served from cache. `md_path`/`json_path` are **absolute** and point at the cached files. |
| `success` | `kind`, `source_id`, `slug`, `md_path`, `json_path` | **yes** | Freshly extracted. `md_path`/`json_path` are **absolute** paths to the just-written files. |
| `failed` | `kind`, `source_id`, `slug?`, `error` | **yes** | The `error` string describes the failure; the **process exit code** conveys the failure *class* (retryable vs permanent — see exit codes). The "no provider matched" failure carries `raw` + `error` instead of `kind`/`source_id`. An extra `warning` says that no stub was written, so as not to replace the note that is there. |

`kind` ∈ `youtube | pdf | docs | text | image | html`.

Treat `success`, `cache_hit`, and `failed` as the terminal events: capture the
last one you see, then reconcile with the process exit code on close.

### Worked Node example

`child_process.spawn` with no shell, reading stderr line-by-line:

```javascript
import { spawn } from "node:child_process";
import * as readline from "node:readline";

export function runArcus({ input, outDir }, onProgress) {
  return new Promise((resolve) => {
    const proc = spawn(
      "arcus",
      [input, "--out", outDir, "--json-log", "--keep-intermediates"],
      { stdio: ["ignore", "ignore", "pipe"] } // NDJSON events on stderr
    );

    // `spawn` itself failing (e.g. `arcus` not on PATH → ENOENT) surfaces here,
    // not on the `close` event. Without this handler Node throws and the
    // promise hangs forever.
    proc.on("error", (err) => {
      resolve({ status: "failed", exitCode: null, error: err.message });
    });

    const rl = readline.createInterface({ input: proc.stderr });
    let terminal = null;
    rl.on("line", (line) => {
      let ev;
      try {
        ev = JSON.parse(line);
      } catch {
        return; // skip any non-JSON line
      }
      onProgress?.(ev); // ev.event ∈ started|detected|fetching|extracting|cache_hit|success|failed
      if (["success", "cache_hit", "failed"].includes(ev.event)) {
        terminal = ev; // keep the last terminal event
      }
    });

    proc.on("close", (code) => {
      if (code === 0 && terminal && terminal.event !== "failed") {
        resolve({
          status: "success",
          exitCode: code,
          kind: terminal.kind,
          sourceId: terminal.source_id, // snake_case → camelCase
          slug: terminal.slug,
          mdPath: terminal.md_path,
          jsonPath: terminal.json_path,
        });
      } else {
        resolve({
          status: "failed",
          exitCode: code, // the failure CLASS — see exit codes
          error: terminal?.error ?? `arcus exited ${code}`,
        });
      }
    });
  });
}
```

After a successful run, read `mdPath` / `jsonPath` (both absolute) for the
markdown body and the structured payload — the same `<slug>.json` shape the
library returns.

### Classifying failures (retry vs give up)

Branch on the **exit code**, not on the `error` string. The
[exit-codes table](#exit-codes-exit_codes) is the contract; the load-bearing
distinction for a consumer is:

- `RATE_LIMITED` (**41**) → **retryable**: back off and try again later.
- `VIDEO_RESTRICTED` (**40**) → **permanent**: the source is private / age- /
  region-locked; do not retry.

(Other non-zero codes — `10`, `11`, `12`, `20`, `21`, `30` — are likewise permanent
for a given input; `21` means an external tool needs auth, e.g. `nlm login`.)

### Quick / terminal-use invocations

The same binary is handy for ad-hoc checks:

```bash
arcus <input>               # writes <slug>.md + .json to ./out/
arcus <input> --out /path   # choose the output dir
arcus --probe <input>       # show which provider would run (no extraction)
arcus --check               # tool/auth environment status
arcus --list-providers      # registered provider kinds
arcus <input> --force       # re-extract even on cache hit
```

`--force` keeps a note that you edited and gives the new one a second name. To
replace such a note on purpose, first move or delete it together with its
`.json` and its `.figures/` folder.

## What Arcus will NOT do for you

- **No multi-source / crawl / recursion.** Loop at your layer; call once per source.
- **No storage / dedup / cross-referencing / synthesis.** That's the consumer's job.
- **No auth management** beyond what a provider's tool needs (e.g. `nlm login`
  for the NLM YouTube fallback).

Keep that boundary and Arcus stays a stable, swappable kernel under your app.
