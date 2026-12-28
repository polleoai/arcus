# Changelog

All notable changes to `arcus-provider-runtime` are documented here. The format
follows [Keep a Changelog](https://keepachangelog.com/); versions are bare
semver (no leading `v`) to match the release-tag convention.

## [Unreleased]

## [0.13.4] — 2026-12-30

A security release. Text from a captured page or file could still become live
content in a note. **The output changes:** captured text, code blocks and
properties included, can now hold an invisible character (U+200B), and formulas
in the text are shown as their source, with few exceptions.

### Security
- **A web page could put live content into its note:** an HTML tag, an embed of
  another note, a code block that a plugin runs, or a Templater command.
  Affects 0.13.3 and earlier.
- **The note's properties (frontmatter) were not escaped.** A page's or file's
  title and other details could carry a Templater command, or Markdown that a
  Dataview table draws. This applied to every source type and to the notes
  written for failed captures. Affects 0.13.3 and earlier.
- **A web address given to arcus could do the same** in the note of a slide deck
  or of a failed capture.
- **Inline Dataview queries** in the source's text, code or maths could stay
  live in the note. Affects at least web pages, text and Markdown files, 0.13.3
  and earlier.
- **A captured text could set a file's properties**, if a caller wrote
  `ExtractionResult.text` into a file that has none. Notes written by arcus have
  their own properties and were not affected.

### Fixed
- **A second capture could write over a note that you had changed.** Without
  `--force` this happened to a note whose properties you had taken out or
  changed, and to a failure note with your own words in it. A renamed note could
  lose its pictures, and a folder of yours named `<name>.figures` could be
  deleted. With `--force`, edits were lost, and a failed capture replaced the
  finished note. Now arcus replaces only what is still as it wrote it. Else your
  files stay, and the new note is written as `<name>--<hash>.md`. Where that isn't
  possible, nothing is written and the run says so. Affects 0.13.3 and earlier.
- A date that doesn't exist (`2026-02-30`) in the properties of a note with the
  same name ended the run with a Python error.
- A failed capture that can't leave its failure note says so: `warning` in the
  `failed` event.

### Changed
- One last step now goes over the finished text of every source, so no
  earlier step can bring live content back. It covers
  `ExtractionResult.text`, its segments, the JSON file and the note.
- **Code blocks can hold an invisible character (U+200B).** `#include <stdlib.h>`
  or `List<String>` copied from a note doesn't compile until it is removed. On
  400 real documentation pages this touched 13% of the code blocks.
- **Formulas and diagrams in the text are not drawn.** `$x^2$` shows as it is
  written, and a `mermaid` block is plain code. A formula is still drawn when a
  table shows a property that holds one, and in a few rare layouts. Formulas are
  to be drawn again in 0.13.5.
- In a link's address in the text, `$` is written `%24`, and more characters are
  percent-encoded. The address leads to the same page.
- Near a line like `[name]: address`, some `=` and `]` in addresses are
  percent-encoded too, in code as well. Most pages read that the same; a server
  may not take an encoded `=` for the sign between a name and its value.
- A text never begins with `---`. A line across at the very top becomes `***`,
  which looks the same.
- **A title, an author or an address in a note's properties can hold the same
  invisible character.** A search for the typed text may miss such a note, and
  some addresses open another page or none. The JSON file has the true value.
  The integration guide says which addresses stay as they are.
- The last step takes about 0.01 s for an ordinary page, and longer for a very
  large one.
- The release workflow names every action by its full commit and builds with
  tools fixed by version and hash. The same commit gives the same files.

### Not covered
- Notes captured with an earlier version stay as they are. Capture the source
  again with `--force` to replace one.
- Inline code of plugins other than Templater and Dataview.
- **Three kinds of Dataview query of your own:** values of captured notes joined
  with a colon, their list items joined on one line, and backticks around a value.
  Change them now: the integration guide shows each one and what to write instead.
- `metadata` and `extractor_detail` in the JSON are the source's plain text:
  escape them before you write them into a note or a page.

## [0.13.3] — 2026-12-13

Hostile markup in a web page, a crafted gist page and a crafted PDF caption can
no longer stall a capture. Found by an automated ReDoS scan (gauntlet). A
fix-only release: output is unchanged for every other input.

### Fixed
- **Two more kinds of hostile text can no longer slow a capture.** A PDF
  caption candidate made of a long run of whitespace was split every way
  between two runs of spaces, and a gist page full of unclosed "Learn more
  about clone URLs" links was scanned to its end from every such line
  (minutes on a large page). Each is now one pass over the text.
- **Hostile markup can no longer stall the conversion of a web page.** Long
  runs of unfinished or self-closed tags (such as `<a<a<a…` or `<b /><b />…`),
  and long runs of spaces in code or at line ends, made the HTML converter
  rescan the rest of the page from every tag or space (hours at the page size
  limit). Each is now one pass over the page; output is unchanged.

## [0.13.2] — 2026-12-13

A crafted file or page can no longer slow or break a capture through the
numbers in it. A fix-only release: output is unchanged for every other input.

### Fixed
- **A crafted Office or EPUB file can no longer slow or break its extraction
  through a part name.** A part name ending in a long run of digits was
  rescanned from every digit (seconds per name, for each part), and a number
  over 4,300 digits stopped the extraction with an error. Each name is now read
  in one pass, and a number that long sorts after every other part.
- **A number too long to read no longer aborts a capture.** Python refuses to
  read a number of more than 4,300 digits, or one written with characters such
  as "²". A Word heading style carrying such a number, a table column span in an
  image's table, and the length or port of a request through the egress guard
  stopped the capture with an error. A Word heading now gets the deepest
  heading level (or a plain heading), a column span falls back to 1, and the
  guard refuses the request as malformed.

## [0.13.1] — 2026-12-12

Two more kinds of hostile text can no longer stall a capture for hours: a
run of backticks in a Markdown file, and runs of blank lines around the page
footer of an X post. Three smaller cleanup steps on X posts no longer slow
down on long or crafted posts. A fix-only release: output is unchanged for
every other input.

### Fixed
- **A run of backticks in a Markdown file can no longer stall a capture.** The
  guard for inline Dataview queries rescanned a long run of `` ` `` from every
  backtick (hours on a large file); it is now one pass over the text.
- **Hostile text on an X page can no longer stall a capture.** When a post
  is read from the page body, a long run of blank lines after "Privacy Policy"
  or before "Sign up with Apple" made the page-chrome cut rescan the run
  (hours on a large page); it is now one pass over the text.
- **Long X posts and crafted X records can no longer slow a capture.** Three
  cleanup steps on X posts (the timestamp footer, a trailing "…" after a link,
  and spaces before a line break) rescanned a long run of digits, links or
  spaces from every position; each is now one pass over the text.

## [0.13.0] — 2026-12-11

Web pages keep more of their structure: tables, nested and numbered lists,
code blocks, and article text that reads like a button. More embedded players
are kept, audio included. Until now a table lost its rows and columns without
any error or warning, so a capture could look complete while its table data
could no longer be read back. For callers who collect from the open web, Arcus
can now send guarded fetches through your own egress proxy, identify itself
with a User-Agent you choose, honour robots.txt and space out requests to a
site, and read pages in a text-only mode that never starts a browser. Hostile
page text can no longer stall a capture for hours. The new settings
are features, hence the minor version; each new setting is off by default, and
pages without tables, lists or these embeds give the same result as before.

### Fixed
- **Tables on web pages keep their rows and columns.** A table used to come
  out as its cells run together ("NameScoreA1B2"), silently: no error or
  warning, and the cell boundaries could not be recovered from the capture. A
  data table is now a Markdown pipe table: the header is the table's header
  row (else its first row), a cell stays on one line with its links and
  emphasis, a pipe in a cell is escaped, and a merged cell leaves
  blank cells beside or below it. A caption is a paragraph before the table.
  Tables used only for layout (one column, a table inside a table, a code
  block in a cell, an icon beside a notice) become ordinary paragraphs. This
  holds in the plain-text fallback, in reveal.js slide decks and for EPUB
  books read without pandoc, which now also keep their headings and lists.
- **Nested and numbered lists keep their structure.** A list inside a list
  item used to merge with its parent ("- onea") and lose its depth, and a
  numbered list came out as bullets. A child list is now indented under its
  parent item, a numbered list keeps its numbers (including a list that starts
  at another number, counts down, or sets an item's number), bullets and
  numbers mix as on the page, and a code block inside an item stays inside it.
  This holds in the plain-text fallback, in reveal.js slide decks and for EPUB
  books read without pandoc.
- **Code blocks on web pages keep their indentation and every line.** A
  code block on a page read through the browser lost its indentation, and a
  line in it that read like page chrome ("Next", "Yes", a lone "#") was
  dropped. Links in a code block were also rewritten as if they were links on
  the page. Code blocks now come through as written.
- **Article text that reads like a button is no longer dropped.** On pages
  read through the browser, a line that was exactly a common page-control
  label ("Yes", "No", "Next", "Code", "Share", "Search", "Continue", …) was
  removed as site chrome even in the article itself: a FAQ answer "Yes", a
  "Code" heading, a list item "Continue". Text in the page's own headings,
  paragraphs, list items and FAQ entries is now kept; the same words on
  buttons, in menus and toolbars, or in a small widget beside its buttons are
  still left out. A FAQ whose script hides the answer (rather than a
  `<details>` element) can still lose a one-word answer.
- **FAQ entries and definition lists keep question and answer apart.** A
  `<summary>` ran into the answer below it ("SearchUse the box…") and a term
  into its definition ("For Unicode patterns:Matches…"); each is now its own
  paragraph.
- **A web page read as plain text keeps every word of a line that mentions
  cookies or signing in.** The plain-text fallback cut any line from the
  words "cookie", "sign in", "log in", "sign up" or "accept all" to its end,
  in any letter case, and joined what was left to the next line: "The cookie
  jar is on the shelf." became "The ". Now only a line that is nothing but a
  sign-in or cookie button label ("Sign in", "Accept all cookies") is left
  out.
- **Hostile page text can no longer stall a capture.** Text with a long run of
  `[` or `[a](b` and no closing bracket made the link and image patterns
  rescan the rest of the page from every opening bracket, so a large page
  could take hours: in text-only mode, when resolving relative links, and for
  image lines in PDF output. The same held for a run of horizontal rules on
  any web page, backslashes in a Markdown file, a line of dashes near a PDF
  figure, an unclosed `<title>` in a slide deck, and a run of `<` in captions
  or an EPUB chapter. Each is now one pass over the text.

### Added
- **More embedded media is kept.** Videos from Wistia, Dailymotion, Twitch and
  TikTok players now appear in the text and in `extractor_detail["videos"]`
  like YouTube, Vimeo and Loom ones. Audio is kept too: an audio player or a
  Spotify, Apple Podcasts or SoundCloud embed becomes an
  `[Audio: <title>](<url>)` line where it sits, and is listed in
  `extractor_detail["audio"]` (`{url, kind, poster, title, caption}`, in page
  order), present only when the page has audio. Players from other sites and
  sources that are not http(s) are still left out.
- **Guarded fetches can go through your own egress proxy.** Pass
  `upstream_proxy="http://user:token@host:port"` with the URL guard
  (`set_url_guard` / `using_url_guard`). Every connection is then tunnelled
  through that proxy with Basic proxy auth: plain fetches, redirect hops, and
  the headless browser and yt-dlp with every sub-request. Arcus resolves no
  target names itself, and your guard sees URLs by name; the proxy does the
  lookups and the address policy. A refusal from the proxy is `URL_REFUSED`.
  An unreachable proxy fails the fetch, and there is no direct fallback.
  Without the setting nothing changes, and environment proxy settings are
  still ignored under a guard.
- **You can choose how Arcus identifies itself.**
  `set_fetch_policy(user_agent=...)` (or `using_fetch_policy`) sets the exact
  User-Agent of every request Arcus makes: plain fetches, HEAD probes,
  downloads and their redirects, the headless browser (header and
  `navigator.userAgent`) and yt-dlp. `honest_user_agent(contact)` builds
  `arcus/<version> (+<contact>)`. Without a policy, each path keeps its
  current agent.
- **Arcus can honour robots.txt and space out requests to one site.** Both are
  opt-in. `set_fetch_policy(robots=True)` checks the site's robots.txt before
  every request, redirects included, and refuses a disallowed URL with
  `URL_REFUSED` without requesting it. `min_interval=` (with `state_dir=`)
  keeps requests to one site that many seconds apart, or the site's
  Crawl-delay if longer, across processes.
- **A text-only mode.** `set_fetch_policy(text_only=True)` never starts a
  browser, runs page JavaScript, uses yt-dlp or downloads a file. A web page is
  read from its static HTML with the same cleanup as a browser capture, and
  its images are listed but not fetched. A page that needs JavaScript, a
  response that isn't text, and anything that would need the browser or a
  download are refused with `URL_REFUSED`, never returned empty. With an
  upstream proxy and robots.txt both on, the browser and yt-dlp are refused
  unless `allow_browser=True`, because they check redirects only after the
  request.

## [0.12.0] — 2026-12-03

Videos embedded in web pages now show up in the capture, and sheet names and
slide numbers on Office segments follow the file's own order. The new videos
list is a feature, hence the minor version; pages without videos give the same
result as before.

### Added
- **Embedded videos on web pages are kept.** A video shown by a JS player, a
  `<video>` element or a YouTube, Vimeo or Loom iframe used to vanish from the
  capture without a trace. Each one now appears at its place in the body as
  `[Video: <title>](<url>)`, with its caption as an italic line below, and in
  `extractor_detail["videos"]` (present when a page has videos), in document
  order: `{url, kind, poster, title, caption}`, where kind is `hls`, `mp4`,
  `webm` or `embed`. Mux players, including ones that load only when
  scrolled into view and whose IDs sit in the page's embedded data, give the
  HLS stream URL and thumbnail; a desktop variant is preferred over a mobile
  one. Nothing extra is fetched: URLs come from the page's markup and data.

### Fixed
- **Sheet names and slide numbers on xlsx and pptx segments follow the file's
  own order.** Without the optional Office libraries, a sheet's name was
  paired with sheet files by position and slides were numbered by file name,
  so a workbook or deck whose sheets or slides had been reordered, deleted or
  inserted could label a segment with the wrong sheet name or slide number,
  and its text came out in file order. Names and numbers now follow the
  workbook's sheet list and the deck's slide list, as the Office libraries
  read them; files without that information are read as before.

## [0.11.0] — 2026-11-29

With a URL guard installed, plain HTTP fetches now connect only to an address
the guard checked, on every redirect hop, and fetch only `http`/`https`
URLs. Inline code in captured `.md` files shows as written, text after a list
or quote on a web page stays its own paragraph, and the plain-text fallback for
web pages leaves out menus, headers and footers. **Library callers:** a guard
now also sees IP-literal URLs on these paths, and under a guard a non-http(s)
URL is refused; a behavior change, hence the minor version.

### Security
- **With a URL guard installed, plain HTTP fetches now pin the address the
  guard checked.** Downloads, HEAD probes, link resolution and static HTML
  fetches checked the URL of every redirect hop, but the connection then
  looked the name up again. A name pointing at an internal address, or a DNS
  answer that changed between the check and the connection (rebinding), got
  through. Each connection, on every hop, now resolves the name once, refuses
  it if any resolved address is refused, and connects only to an address it
  checked. https keeps SNI and the certificate check on the hostname. This is
  the rule the browser and yt-dlp paths already followed. **Library callers:**
  a guard now also sees IP-literal URLs (`scheme://<ip>:<port>/`) on these
  paths, as the guard contract already describes. Under a guard only
  `http`/`https` URLs are fetched, redirect hops included: an `ftp:`,
  `file:` or `data:` URL is refused.

### Fixed
- **Inline code in a captured `.md` file no longer shows a stray backslash.**
  A `::`, `[[`, `]]` or non-`http` `](` inside an inline code span now gets
  a zero-width space instead of a backslash escape, which a code span would
  show as text. Code spans are found the way CommonMark finds them (backtick
  runs of equal length).
- **Inline code at the start of a line in a captured `.md` file stays code.**
  A line starting with a run of three or more backticks that is an inline
  code span, not a fence (a backtick follows later on the line), had its
  first backtick escaped and showed as text. It now keeps its code span; a
  zero-width space in front makes sure no viewer can read the line as a
  fence.
- **Text after a list or quote on a web page or slide no longer joins it.**
  A paragraph right after a list became part of its last item, and one right
  after a quote became part of the quote; lists and quotes are now separated
  by a blank line.
- **A web page read as plain text no longer keeps its menus, header and
  footer.** When a page's structured conversion came back empty, the
  plain-text fallback left out navigation, header, footer, sidebar and dialog
  text only when it picked an article; when it fell back to the whole page,
  that text stayed in. It is now removed either way, as the structured
  conversion removes it.

## [0.10.0] — 2026-11-25

Captured text can no longer become live content in a note: no tags, links or
embeds to anything but `http`/`https`, no wikilinks, code blocks, Dataview
queries or fields, or Templater commands, from any source type. Hostile or
broken pages no longer stall the HTML converter, and web pages keep their
structure around buttons and similar elements and drop unmarked site menus.
**Library callers:** `ExtractionResult.text` and segment text are now escaped
Markdown for every provider, an output change, hence the minor version.

### Security
- **Text on a captured web page can no longer become live markup in the
  note** — a page that showed `<img src=…>` as text, or text that looked like
  markdown (`![x](url)`, `[[note]]`), produced a real tag, embed or link in
  the converted Markdown, which a viewer such as Obsidian renders (and
  fetches) when the note is opened. Entities were also decoded twice, so
  `&amp;lt;b&amp;gt;` became `<b>`. Page text is now decoded once and escaped
  for Markdown (`\`, `` ` ``, `~`, `<`, `[`, `]`, and an `&` that would start an
  entity), so it also can't open a code block, a Dataview query or fenced
  block, or a Templater command (`<% %>`, which is escaped even inside code),
  in the HTML converter, the plain-text fallback, X posts and reveal.js slide
  decks. Links and embeds keep only `http`/`https` URLs: `javascript:`,
  `file:`, `obsidian:`, `data:`, `mailto:` and any other scheme keep their
  text but are no longer links or images. An `href`, `src` or `alt` value, or
  a page title, can no longer break out into the surrounding Markdown, and
  code blocks are fenced so their content can't end the fence early. Code
  now keeps its `<` and `>` (they were previously stripped from code
  samples).

- **Captured text can no longer create Dataview fields** — Dataview reads
  `[key:: value]`, `(key:: value)` and `key:: value` straight from a note's
  raw text, escaped brackets or not, so text a source showed could add fields
  to the note. Every `::` from captured text is now written `:\:` (it still
  shows as `::`), in every source type. Inline code gets an invisible
  zero-width space between the two colons instead, and link targets get
  `%3A`. Fenced code blocks, which Dataview doesn't read, are unchanged.

- **Text from captured files and videos can no longer become live markup
  either** — the same protection as for web pages now covers every source:
  plain-text files, PDFs, Office documents and e-books, YouTube captions and
  transcripts, and image OCR. Their text is decoded once (undoing a
  converter's own escaping, so nothing shows doubled) and escaped, so it can't
  form a tag, link, embed, wikilink, code block, Dataview query or Templater
  command; headings, lists and tables the converter produced still read as
  such. A Markdown file (`.md`) keeps its Markdown but is sanitised: raw HTML
  is shown as text, links and embeds keep only `http`/`https` targets,
  wikilinks and embeds (`[[…]]`) are escaped, code blocks keep only plain
  language names, and its own frontmatter is shown as a `yaml` block. The
  title heading the writer adds and figure captions used as alt text are
  escaped too. **Library callers:** `ExtractionResult.text` and segment text
  of every provider are now this escaped Markdown, not raw text.

### Fixed
- **A page with unclosed tags no longer stalls the conversion** — the HTML
  converter re-scanned to the end of the page from every unclosed tag, so a
  broken or hostile page could take minutes (300 KB of unclosed `<nav>` took
  47 s) and stall a capture. The page is now balanced in one pass before
  conversion, and the title lookup no longer retries from every `<title`;
  conversion time grows linearly with page size (that page now takes about
  25 ms). The same holds for an unclosed `<iframe>`, `<textarea>` or other
  raw-text element, and markup shown inside one (a `<nav>` in a `<textarea>`)
  now stays its text instead of being dropped. Browser-rendered pages convert
  exactly as before. For raw HTML
  piped to `html2md.mjs`, an unclosed element now runs to the end of its
  parent, as in a browser, so text after an unclosed `<nav>` inside the
  same parent is treated as navigation.
- **Web pages keep their lists, quotes and links when they contain a button,
  search box or similar element** — the HTML converter matched tag names by
  prefix, so `<button>`, `<br>`, `<blockquote>` or `<bdi>` was read as bold,
  `<input>`, `<ins>` or `<embed>` as italic, `<link>` as a list item and
  `<area>` as a link. The wrong match paired with a later real closing tag and
  everything between them was flattened into one run of text: list bullets
  lost, paragraphs glued together, a quotation turned into bold. Attributes are
  now read by exact name too, so `data-href`, `data-src` and `data-alt` are
  no longer taken for `href`, `src` and `alt`. An image's own `src` wins over
  a lazy-load URL, which is used only when `src` is missing or a `data:`
  placeholder. Empty bold or italic (`<b></b>`) no longer leaves `****`
  behind.
- **Web pages no longer open with a site menu that isn't marked up as one** —
  on sites whose mega-menu is built from plain `<div>`/`<section>`/`<ul>`
  blocks (link cards with a one-line blurb, "Key Links" columns) rather than
  `<nav>` or an ARIA navigation role, the whole menu came before the article
  (about 30% of the capture on some jpmorgan.com insights pages). A block of
  ten or more links with at most about 60 characters of text per link that
  ends before the page's title heading (its first `<h1>` with text outside
  links) is now dropped as a menu. Blocks holding the title, link lists inside
  or after the article, and pages with no title heading are left as they were.
  Applies to both the structure-preserving converter and the plain-text
  fallback.

## [0.9.0] — 2026-11-24

Web pages are converted as the browser rendered them and come back whole when
they open with a teaser; two sources with the same name keep separate outputs;
the YouTube NotebookLM fallback works with current `nlm`. HTML output changes
for JavaScript-rendered pages and for pages whose first `<article>` is a
teaser, hence the minor version.

### Fixed
- **Two sources with the same name no longer overwrite each other** — two
  different inputs that map to one slug (two `paper.pdf` files or URLs, a local
  file and a URL, two pages differing only in their query string, two videos
  with the same title) used to share `<slug>.md`, `<slug>.json` and, for PDFs,
  `<slug>.figures/`: the later extraction replaced the earlier one, and a failed
  extraction of the second source deleted the first one's figures. Each source
  now keeps its own output: the first keeps `<slug>`, later ones get
  `<slug>--<hash>`, and re-running a source finds its own files again. The
  writer refuses to replace another source's output rather than overwrite it.
  Applies to every provider (pdf, docs, image, text, html, youtube). Run one
  extraction at a time per output directory: names are claimed when a run
  starts, so two concurrent runs into one directory can still pick the same
  name (the later write is then normally refused, exit 10, rather than
  overwriting).
  **For provider authors and library callers:** `ExtractionContext.slug` is the
  output name the run claimed — use it (fall back to your own slug when it is
  `None`); a provider that writes a different, already-taken name fails with
  exit 10 instead of overwriting. `write_success` and `write_failure_stub` now
  raise `SlugTakenError` rather than replace another source's files; read the
  final `slug` / `md_path` from the run's events, not from your own guess.
- **YouTube NotebookLM fallback works with current `nlm` and fails loudly
  without it** — the fallback's `nlm` CLI is now a declared dependency,
  `notebooklm-mcp-cli>=0.9.4,<1`, checked (`nlm --version`) before use. A
  missing or out-of-range `nlm` fails the extraction with exit code 20 and an
  install hint instead of an unhandled error. Against the declared version
  the fallback misread notebook and source IDs and the transcript (piped `nlm`
  output is JSON) and could not delete its notebook (`--confirm` was
  missing): it now asks for JSON, confirms the delete, never waits on a
  prompt, and reports an ingest timeout as a fallback failure. `arcus --check`
  shows the `nlm` version against the requirement.
- **HTML pages are converted as the browser rendered them** — the html provider
  rendered each page in Chromium, then threw that DOM away and converted a
  second, static download of the page, so content added by JavaScript never
  reached the markdown. The rendered DOM, including content web components keep
  in shadow DOM (MDN's code examples, for one), is now what gets converted, with
  links resolved against the page's final URL. The page is no longer downloaded
  a second time. Output changes for pages that render content client-side.
- **HTML articles whose first `<article>` is a teaser come back whole** — on
  component-CMS pages (Adobe AEM "insights" pages, for one) the page's only
  `<article>` is a short hero/teaser and the body sits in containers after it;
  on blog index pages the first `<article>` is one post of many. The html
  provider kept just that element (a ~2,200-word article came back as 363
  characters). When the chosen element holds under 30% of the page's visible
  non-navigation text, on a page with at least 1,000 such characters, the whole
  page is converted instead; the plain-text fallback (used when conversion
  fails) applies the same rule. A `<main>` or `<article>` is no
  longer cut short at a nested `</article>`, and page chrome (`<nav>`,
  `<header>`, `<footer>`, `<aside>`, ARIA navigation/banner/contentinfo regions
  and dialogs) is removed whole even when nested. Output changes for pages with
  navigation sidebars or boxes (now dropped) and for pages with a teaser root.

## [0.8.2] — 2026-11-22

Long PDFs come back whole, figure captions are matched more reliably, and the
PDF extras stay on a supported pymupdf4llm.

### Fixed
- **Long PDFs are no longer cut at 50,000 characters** — on the `pymupdf4llm`
  and `pdftotext` tiers, PDF text was silently shortened to 50,000 characters,
  dropping roughly half of a typical 30-page paper (figures past the cut ended
  up at the end of the text). PDF text now comes back whole on every tier; its
  size is bounded by the page budget (`PdfLimits.max_pages`).
- **Figure captions further from their image are found** — when axis labels,
  legends or panel labels sit between a figure and its `Figure N:` line, the
  caption is still matched (the search now looks a few lines further and stops
  at a section heading). Fixes panels being labelled with the previous
  figure's caption.
- **pymupdf4llm 2.x** — the `[pdf]` and `[all]` extras now require
  `pymupdf4llm<2`, the version arcus is tested against. If 2.x is installed
  anyway, its picture-text markers are understood and the result carries a
  `PYMUPDF4LLM_UNSUPPORTED` warning in `extractor_detail["warnings"]`.
- **URL guard: malformed requests** — the guard's local proxy now answers any
  malformed request with `400 Bad Request` and closes the connection, instead of
  letting the request break its handler. It still fails closed.

### Added
- **`ExtractionLimits(max_text_chars=50_000)`** — the text cap on docx, xlsx,
  pptx and epub is now an explicit, documented option
  (`factory.run(..., extraction_limits=...)`; `None` turns it off). When it cuts,
  `extractor_detail` carries `truncated: true`,
  `truncated_reason: "max_text_chars"` and `original_chars`. Nothing is
  shortened silently.

## [0.8.1] — 2026-11-22

X posts work again without a browser session.

### Fixed
- **X (Twitter) posts no longer come back empty** — X now refuses headless
  browsers without a signed-in session, so every X capture failed with "no
  text". Without a session, the `html` provider now reads the post from X's
  public embed (syndication) endpoint: short posts come back complete (links
  expanded, photos in `extractor_detail["images"]`, quoted post included,
  author and date filled in); unavailable posts fail with a clear
  "x post unavailable" error. The URL guard applies to that request.

### Added
- **Truncation flag for long X posts** — the embed endpoint only returns a
  preview of long posts; those come back with
  `extractor_detail["truncated"] = true`, `"truncated_reason": "no_session"`
  and `"truncation_signal"`, so a consumer can complete them another way.
  Short posts report `truncated: false`.

### Docs
- Known limit: on the `pymupdf4llm` PDF tier, images that tier never outputs
  can't appear in `figures_skipped`.

## [0.8.0] — 2026-11-22

PDF figures are kept: extraction now saves each real figure as a PNG and
references it in the markdown where it appears, instead of dropping every image.

### Added
- **PDF figures** (`pdf` provider, both the Docling and the `pymupdf4llm` tier) —
  each figure is written to `<slug>.figures/figure-NN-pP.png` next to the
  markdown, referenced in place (`![caption](…)`), and listed in
  `extractor_detail["figures"]` (`file`, `page`, `caption`, `width`, `height`,
  `bytes`). Tiny decorative images are skipped. Bounds per document via
  `FigureOptions` (`max_figures`, `max_total_bytes`, `min_side_pt`, `enabled`) on
  `factory.run(figures=…)` / `ExtractionContext`, or `--max-figures N` on the
  CLI; over a bound the document still extracts and everything skipped is listed
  in `extractor_detail["figures_skipped"]` with a reason.
- **PDF resource budget** — `PdfLimits` (`max_pages`, `max_page_megapixels`,
  `render_dpi`; `factory.run(pdf_limits=…)`) is checked from page sizes before
  any extraction tier runs, so an oversized page is never rendered. Skipped
  pages are listed in `extractor_detail["pages_skipped"]`; a PDF with no page
  inside the budget fails with a clear error. Embedded images whose header
  claims more than `FigureOptions.max_image_megapixels` are never decoded.
- **`ExtractionResult.assets`** — the figure files (`Asset(path, data)`) for
  callers that use a provider directly; the writer stores them and replaces a
  slug's figures on re-extraction.
- **Clear error when the browser is missing** — HTML captures fail with a
  message that says to run `playwright install chromium`, carried in the
  result's `error`.

### Fixed
- **PDFs with images no longer fall back to plain text** — the `pymupdf4llm`
  tier crashed in its OCR step with an incompatible OCR backend installed and
  silently dropped to `pdftotext`; for that known failure only it now retries
  without OCR and records it in `extractor_detail["ocr"]`. Other errors are not
  retried. A tier that returns no text still falls back to `pdftotext`.

## [0.7.2] — 2026-11-22

Hardening follow-up to 0.7.1's URL guard: proxy settings from the environment
or the operating system can no longer change how a guarded fetch is routed.

### Fixed
- **Guarded fetches ignore proxy settings from the environment or the
  operating system** — with a URL guard set, every path keeps to the guard:
  arcus's own downloads connect directly under the guard, yt-dlp stays on the
  guard proxy whichever HTTP backend it uses, and the headless browser starts
  without proxy settings. This applies only to the thread running the guarded
  call: nothing process-wide is changed, and unguarded code (including other
  threads) keeps its normal proxy behaviour. Without a guard, nothing changes.

## [0.7.1] — 2026-11-22

Security hardening for consumers that pass untrusted URLs: arcus can now
validate redirects and sub-requests against a caller policy, not just the
first URL it is handed.

### Added
- **Caller URL guard** — `set_url_guard(policy)` / `using_url_guard(policy)`
  install a callable `policy(url) -> None` (raise to refuse) that arcus applies
  to every URL it fetches: the input, every HTTP redirect hop of its downloads
  and probes, every headless-browser navigation and sub-request (frames,
  scripts, images, popups, WebSockets), and every yt-dlp request. Optional
  `urlopen=` lets a caller supply its own pinned-address opener for the
  plain-HTTP paths. Opt-in: with no guard set, behavior is unchanged.
- **`UrlRefusedError`** and exit code **`URL_REFUSED` (12)** — a refused page is
  always a reported failure (the `failed` event carries `refused_url`), never a
  silent empty result. Refused sub-resources are blocked and the page still
  extracts.

- **Guard contract and scoping** — a guard returns `None` to allow and raises to
  refuse; any other return value counts as a refusal. `using_url_guard` scopes
  to the current thread / task, and each fetch keeps the guard it started with.

### Changed
- With a guard set, the headless browser and yt-dlp run through a short-lived
  local guard proxy (127.0.0.1, one per fetch), with browser features that could
  bypass it switched off and yt-dlp limited to its native downloader. If that
  proxy can't run, the fetch fails rather than running unguarded. Without a
  guard, nothing changes.
- The optional `html` extra now requires `playwright>=1.48`.

### Notes
- Pair the guard with network-level egress sandboxing for network-level
  guarantees.

## [0.7.0] — 2026-07-01

The `html` provider gains reveal.js slide-deck awareness — talk decks that used
to come back as an empty body or markdown still leaking raw HTML entities now
extract as clean, per-slide text, ported from Athena's stopgap fallback into
arcus where single-URL extraction belongs.

### Added
- **reveal.js slide-deck extraction (`html` provider)** — detects a reveal.js
  deck (`class="reveal"` element with >= 3 `<section>`s) and, gated on the
  existing mis-extraction fingerprint (empty body or HTML-entity smell:
  leftover `&middot;` / `&amp;` / `&#NN;`), re-extracts it via a depth-aware
  leaf-`<section>` `HTMLParser` walk instead of the generic html2md path. The
  walk is depth-aware specifically to preserve **nested vertical slides**
  (`<section>` inside `<section>`) that a flat regex would drop or merge.
  Each slide becomes a discrete segment with a slide-number locator
  (`{"segment": i, "slide": i+1}`), mirroring how the `docs` provider already
  emits per-sheet/per-slide segments for xlsx/pptx. Clean article captures pay
  no extra cost — the deck re-fetch only fires on the mis-extraction fingerprint.
  Ports and closes out Athena's `bin/lib/slide_deck.py` stopgap: once Athena
  adopts this release, it drops that fallback module along with the
  `arcus_html.py` wiring and entity-smell gate. Refs #8, PR #9.

## [0.6.0] — 2026-05-26

The `[office]` extra becomes a real pure-pip structured engine for docx/xlsx/pptx
— structure-preserving office extraction now works with no system `pandoc` binary
and no heavy Docling models, while Docling stays primary when installed.

### Added
- **Pure-pip structured office tier** — the `[office]` extra (`openpyxl` /
  `python-pptx` / `python-docx`) is now an *active* structured engine for
  `docx` / `xlsx` / `pptx`, not just declared deps: xlsx sheets → GFM tables,
  pptx slides → per-slide sections, docx headings/tables → Markdown. It slots
  into the fallback ladder as **Docling → `[office]` libs → pandoc → stdlib zip**,
  so structured office extraction no longer requires a system `pandoc` binary or
  the heavy Docling models. Per-sheet/slide locators come from this tier when it
  runs. (Docling remains primary when `[docling]` is installed.)

### Fixed
- **Truthful `extractor_detail.extractor`** — `docs` now reports the actual tier
  that ran (`openpyxl` / `python-pptx` / `python-docx` / `pandoc` / `zipfile`)
  instead of static, partly-fictional labels (e.g. xlsx previously claimed
  `"openpyxl-or-pandoc"` while no office lib was ever imported).
- **`structured` flag now covers the office-lib tiers** (was `pandoc`-only), so
  structured xlsx/pptx/docx output is correctly marked.

## [0.5.0] — 2026-05-26

Structure-aware extraction for pdf / docs / images. Installing the optional
`[docling]` extra makes **Docling** the primary engine for those formats
(layout + table-structure aware, clean Markdown, per-page locators), and a new
**image** provider adds OCR + table recognition. Both are opt-in extras, so the
base install stays lightweight; existing `kind` values and the output contract
are unchanged.

### Added
- **Image provider** (`kind="image"`) — OCR for `.png` / `.jpg` / `.jpeg` /
  `.gif` / `.webp` / `.tiff` / `.bmp` (local + remote) via **RapidOCR** (ONNX
  Runtime), behind the new `[image]` extra (`rapidocr-onnxruntime` +
  `rapid-table`). Pure-pip — bundles its own models, **no system binary** — and
  runs fully offline (zero network egress).
  - **Table tier:** table images are recovered as a GFM **Markdown table**
    (`structured=true`, `extractor="rapidocr+rapidtable"`) via RapidTable
    (SLANet), instead of flattening the grid into a cell list; non-tables fall
    back to plain OCR text. Recognition is isolated in `image._recognize()` so
    the backend can be swapped. `arcus --check` reports image-OCR readiness.
- **Docling backend** (new `[docling]` extra) — high-fidelity, structure-aware
  extraction (layout + TableFormer tables → clean Markdown) for **pdf / docs /
  image**. When the extra is installed, Docling is the **primary** engine for
  those three providers; they **fall back** to the lightweight extractors
  (pymupdf4llm / pandoc / rapidocr+rapidtable) when it is absent or a conversion
  fails — so the base install stays light and fast. `kind` values are unchanged;
  `html` (Playwright) and `youtube` (yt-dlp) are unaffected. Runs fully offline
  (CPU-pinned to avoid an Apple-Silicon MPS bug). Emits `structured=true` Markdown
  plus per-page `locators` (`{"segment": i, "page": n}`) and matching segments
  derived from Docling page provenance — the same shape the lightweight fallback
  emits, so consumers map output back to source pages regardless of engine.
- **`arcus --check` now reports Docling readiness** alongside image-OCR, so users
  can see whether the high-fidelity pdf/docs/image engine is installed.

### Fixed
- **No duplicate title heading** — the writer no longer prepends `# {title}` when
  the extracted body already opens with a heading of *any* level (was H1-only;
  Docling bodies open with `##`).
- **Docling `<!-- image -->` placeholders stripped** from the output body, with the
  leftover blank runs collapsed.
- **Title derivation skips HTML-comment placeholder lines**, so a Docling image
  comment no longer becomes the document title.
- **Colspan-aware OCR tables** — a cell spanning N columns now occupies its text
  plus N−1 blanks, so spanned cells land in the correct columns.

### Internal
- Lint debt cleared (ruff clean): the vendored `_athena_fetch_page.py` is exempted
  via `per-file-ignores`; genuine issues fixed in first-party files.

## [0.4.0] — 2026-05-25

arcus is now consumable from any language via a stable CLI contract — not just a
Python library. This release publishes the CLI to PyPI and firms up the
subprocess event/locator contract that out-of-process integrators (Peitho) build
against.

### Added
- **The `arcus` CLI ships in `arcus-provider-runtime`** — `pipx install arcus-provider-runtime`
  puts the `arcus` command on PATH, giving any language a first-class command-line
  surface; no Python embedding and no separate package required. (The CLI is
  pure-stdlib, so the one wheel serves both the library and the CLI.)
- **Markdown / plain-text passthrough provider** (`kind="text"`) — `.md` / `.txt`
  inputs pass through to a normalized markdown artifact without a render/extract
  round-trip.
- **Provenance locators** in `extractor_detail["locators"]` — PDF pages, xlsx
  sheets, and pptx slides each carry a structured locator so a consumer can map
  output segments back to their source position.
- **`structured` flag** in `extractor_detail` — marks output produced by a
  structured-tier extractor versus a text-only fallback.
- **Per-provider network docs** (`docs/providers-network.md`) — documents which
  providers make network calls and which run fully offline.
- **`--provider <kind>` now forces a specific provider** (was previously parsed
  but ignored): a registered provider that doesn't match the input exits `11`
  (`PROVIDER_FORCED_NO_MATCH`); an unknown kind exits `2` (`INVALID_ARGS`).

### Changed
- **NDJSON event stream** now uses a single `event` discriminator with per-stage
  progress (`fetching` / `extracting`) instead of ad-hoc event shapes.
- **Terminal `success` / `cache_hit` events** now carry `slug`, `md_path`,
  `json_path` (absolute) and `source_id`, so a subprocess caller learns the
  output paths and identity without re-deriving them.
- **CLI version** is now read from package metadata (single source of truth)
  rather than a hardcoded string.
- **Integration guide** blesses the CLI as a first-class, semver-stable surface,
  with a Node example of consuming the NDJSON stream.

### Fixed
- **Crash-safe failure stubs for remote sources** — an unhandled provider
  exception on a URL input no longer crashes the CLI (the URL was used as a
  filesystem slug); it now sanitizes the slug, writes the failure stub, and
  returns the proper exit code.
- **Correct locator ordering past 10 units** — pptx slides / xlsx sheets are now
  ordered numerically, so `slide10` no longer sorts before `slide2` and corrupts
  locator numbers.
- **No duplicate `# Heading`** in the written `<slug>.md` when the extracted body
  already opens with its own H1 (e.g. the `text` passthrough).

### Deferred
- **Image / OCR provider** — tracked in [GitHub issues](https://github.com/polleoai/arcus/issues).

## [0.3.1]

First **public** release — arcus is now open source and on PyPI.

### Added
- **MIT license.** © 2026 POLLEO.AI.
- **PyPI distribution:** `pip install "arcus-provider-runtime[html,pdf,office]"`.
  No more path/editable install — any consumer (athena included) resolves arcus
  from PyPI.
- **Release automation:** a GitHub Actions workflow builds the package, signs it
  with a sigstore build-provenance attestation, publishes to PyPI via Trusted
  Publishing (OIDC — no stored token), and cuts the GitHub Release.
- PyPI-ready package metadata (license, authors, classifiers, project URLs) and a
  focused package README.

### Notes
- No functional change to extraction since 0.3.0 — this release is about
  licensing, packaging, and distribution.

## [0.3.0]

The full provider surface (internal milestone; never published to PyPI).

### Added
- **HtmlProvider** — Playwright-rendered DOM → markdown via the vendored
  `html2md.mjs`, with SPA / lazy-hydration support (`deep` mode).
- **PdfProvider** — `pymupdf4llm` primary extractor with a `pdftotext`
  subprocess fallback.
- **DocsProvider** — DOCX / PPTX / XLSX / EPUB extraction.
- **YouTube provider** — `yt-dlp` caption extraction with an NLM fallback.

### Notes
- arcus is a pure download + extraction layer: one URL or file in, one
  normalized markdown + metadata artifact out. It has no awareness of any
  consuming application's storage, topics, or synthesis.
