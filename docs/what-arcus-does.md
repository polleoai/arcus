# What Arcus does

Arcus is a **content-extraction kernel**: give it one URL or one file path, and it
returns that source as normalized markdown plus structured metadata. It is the
"download + extract" layer you put *underneath* an application — it has no
opinion about what you do with the result.

> **One input in, one result out.** Arcus extracts a single source per call. It
> never crawls, recurses, aggregates, or knows anything about your storage,
> database, or domain model. If you need to process many sources, you loop at
> your layer and call Arcus once per source.

## What it handles

`arcus.provider_runtime` ships six providers. On each call, the registry
inspects the input string and the **first matching** provider wins (dispatch
order matters — more specific patterns are registered first):

| Provider | Matches | Produces | Engine |
|---|---|---|---|
| **youtube** | YouTube watch / `youtu.be` URLs | transcript + timed segments | `yt-dlp` captions, NLM fallback |
| **pdf** | `.pdf` URLs / paths | structured markdown + per-page locators | **Docling** when `[docling]` installed; else `pymupdf4llm`/`pdftotext` |
| **docs** | `.docx` / `.pptx` / `.xlsx` / `.epub` | structured markdown + locators (Docling: per-page; fallback: sheet/slide) | **Docling** when `[docling]` installed; else `python-docx`/`python-pptx`/`openpyxl`/pandoc |
| **text** | local `.md` / `.markdown` / `.txt` / `.text` files | markdown (`.md` kept but sanitised; plain text escaped) | reads the file directly |
| **image** | `.png` / `.jpg` / `.jpeg` / `.gif` / `.webp` / `.tiff` / `.bmp` (local + remote) | structured markdown (tables preserved) | **Docling** when `[docling]` installed; else RapidOCR + RapidTable (ONNX) |

> **Docling backend:** installing the optional `[docling]` extra makes Docling the
> primary engine for `pdf`/`docs`/`image` — layout + table-structure aware, cleaner
> Markdown. It emits per-page `locators` (and matching segments) just like the
> lightweight fallback, so the output contract is identical either way. Heavier
> (torch + models, slower); the lightweight extractors above are the fast default
> and the automatic fallback. `html` and `youtube` are unaffected.
| **html** | any other `http(s)` URL (catch-all) | DOM → markdown | Playwright-rendered DOM through `html2md`, incl. SPA "deep" mode and X.com tweets |

Detection is **pure string-shape** — `matches()` does no network or file IO, so
you can cheaply ask "which provider would handle this?" before committing to an
extraction.

## What you get back

Every successful extraction writes two files to the output directory you pass:

**`<slug>.md`** — YAML frontmatter + a readable body (`# <title>` then the text):

```yaml
---
source: https://example.com/article
source_id: https://example.com/article
title: The Article Title
slug: the-article-title
author: Jane Doe            # when known
kind: html
extractor_detail: {...}     # provider-specific (e.g. image URLs)
language: en                # when known
extracted_at: 2026-05-25T16:00:00Z
status: success
---

# The Article Title

...the extracted markdown body...
```

**`<slug>.json`** — the full structured payload (the source of truth for
programmatic consumers):

```json
{
  "status": "success",
  "kind": "html",
  "extractor_detail": { "images": ["https://..."] },
  "metadata": {
    "source": "https://example.com/article",
    "source_id": "https://example.com/article",
    "title": "The Article Title",
    "slug": "the-article-title",
    "author": "Jane Doe",
    "duration_ms": null,
    "posted": null,
    "language": "en"
  },
  "text": "...the extracted markdown body...",
  "segments": [ { "start_ms": 0, "end_ms": 4200, "text": "..." } ],
  "extracted_at": "2026-05-25T16:00:00Z"
}
```

`segments` is populated for time-based sources (YouTube captions); for documents
and web pages it is an empty list and `text` carries everything.

**Failures never crash.** A failed extraction writes a stub `<slug>.md` /
`<slug>.json` with `status: failed`, the `exit_code`, and an `error` string, so
no work is lost and the caller always has something to inspect.

## The contract, stated plainly

- **Single source.** One URL or file path per call; no multi-source result shape.
- **Deterministic on disk.** Re-running the same input is a cache hit (unless you
  pass `force`) — the writer checks the predicted slug + `source_id`.
- **Your own words stay.** arcus replaces a note (a failure note, or with `force`
  a finished one) only if note and pictures are still as it wrote them. Did you
  edit the note, take its properties out, or draw on a picture? Then your files
  stay, and the new note gets a second name, `<slug>--<hash>.md`. The same if you
  renamed a note that shows pictures. The `.json` is arcus's own file: a key that
  you add is noticed, a value that you change in it may not be.
- **One output name per source.** Two inputs whose slugs collide (two different
  `paper.pdf` files or URLs, two pages differing only in the query string) never
  overwrite each other: the first keeps `<slug>.md`, later ones are written as
  `<slug>--<hash>.md` (with their own `.json` and `.figures/`). Read the
  `md_path` / `slug` from the `success` or `cache_hit` event rather than
  rebuilding the name. Run one extraction at a time per output directory: two
  concurrent runs into one directory can claim the same name, and the later
  write is then normally refused (exit 10) rather than overwriting.
- **Captured text stays text.** Every source is untrusted: its text is escaped
  so it can't become a tag, link, embed, wikilink, code block, Dataview query
  or field, or Templater command in the note. Links and images keep only
  `http`/`https` targets. A `.md` source keeps its Markdown structure,
  sanitised the same way. The last step runs on the finished text, so nothing
  removed or joined on the way can bring any of it back. `metadata` and
  `extractor_detail` are the source's plain text, not safe Markdown or HTML:
  escape them yourself before you write them into a note or a page.
- **No domain awareness.** Vault layout, topics, dedup, cross-referencing, and
  synthesis belong to the *consumer* (e.g. Athena), never to Arcus. This
  boundary is enforced by a negation test in Arcus's own suite.

## Where it runs today

Athena (the Obsidian "second brain") consumes Arcus for every URL/file it
ingests. Peitho (content-to-presentation) is the next planned consumer. Both
treat Arcus identically: construct a factory once, call it per source, read the
two output files. See the [integration guide](./integration-guide.md) for the
exact code.
