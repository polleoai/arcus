# Arcus

Content extraction kernel: give it one URL or file path, get normalized markdown
+ structured metadata. MIT licensed, on PyPI.

Providers: **YouTube** (transcripts), **PDF**, **office docs** (docx/pptx/xlsx/epub),
**Markdown/text**, **images** (OCR + table recognition via RapidOCR/RapidTable), and **HTML** (Playwright-rendered,
incl. SPAs + X.com). One `Factory.run()` API; one source in, one result out.

The clean-extraction front-end for RAG pipelines, agent memory, search indexes,
and offline ingestion workflows.

## Documentation

- [What Arcus does](docs/what-arcus-does.md) — providers, output shapes, the single-source contract
- [Integration guide](docs/integration-guide.md) — install, the library API, the CLI contract (Node/subprocess), types, and a worked Peitho example
- [Per-provider network behavior](docs/providers-network.md) — per-provider network egress, for sandboxing extraction

## Install

One package ships **both** the library and the `arcus` CLI.

**As a library** (import path — see the integration guide):

```bash
pip install "arcus-provider-runtime[html,pdf,office]"
```

For **high-fidelity, structure-aware** pdf/docs/image extraction (layout + tables via
Docling), add the `docling` extra — it becomes the primary engine for those formats,
with the lightweight extractors as the fast fallback:

```bash
pip install "arcus-provider-runtime[docling]"
```

**As a CLI** (the `arcus` binary — for Node/subprocess consumers and terminal use):

```bash
pipx install arcus-provider-runtime    # puts the `arcus` command on PATH
arcus --version
```

**For development** (from source):

```bash
git clone git@github.com:polleoai/arcus.git ~/Projects/arcus
cd ~/Projects/arcus
uv sync --all-packages --all-extras
uv tool install ./packages/provider-runtime    # global `arcus` binary
arcus --version
```

Requires:
- Python 3.11+
- `yt-dlp` (`brew install yt-dlp`) — for YouTube provider
- `nlm` CLI from `notebooklm-mcp-cli>=0.9.4,<1` (`uv tool install 'notebooklm-mcp-cli>=0.9.4,<1'`), authenticated via `nlm login` — for the YouTube NotebookLM fallback; arcus checks the version before using it (`arcus --check` shows it)

> **Note:** the `arcus` CLI is pure-stdlib and ships *inside* `arcus-provider-runtime`, so there is no separate CLI package — `pip`/`pipx install arcus-provider-runtime` gives both the library and the command. `uv run arcus --version` works from inside a checkout without a global binary.

## Use

```bash
arcus <youtube-url>                # writes <slug>.md + .json to ./out/
arcus <url> --out /path/to/dir
arcus <url> --force                # re-extract even if cached (a note you edited is kept)
arcus --probe <url>                # show which provider would run
arcus --check                      # tool environment + auth status
arcus --list-providers             # show registered provider kinds
```

**The text is made inert for notes.** It can hold invisible characters
(U+200B), in code blocks too: `#include <stdlib.h>`, `List<String>`,
`std::string` or `Vec::new()` copied from a note doesn't compile until they are
removed. Three kinds of Dataview query of your own are not protected by 0.13.4:
values joined with a colon, list items joined on one line, and backticks around a
value. Change them now; the guide shows how.
Only notes captured with 0.13.4 or later are protected, and the inline code of
plugins other than Templater and Dataview isn't covered.
See the [integration guide](docs/integration-guide.md).

## Exit codes

| Code | Meaning |
|---|---|
| 0 | success / cache hit |
| 2 | invalid args |
| 10 | provider's primary path failed |
| 11 | a forced provider didn't match the input |
| 12 | a URL was refused by the caller's URL guard (library use; see the integration guide) |
| 20 | provider's fallback failed |
| 21 | external tool not authenticated |
| 30 | no provider matched / all exhausted |
| 40 | video private / age-locked / region-locked (permanent — don't retry) |
| 41 | upstream rate limit (retryable — back off and retry) |

## Files written

```
out/
  <slug>.md         frontmatter + readable body
  <slug>.json       structured payload (segments, timing, provenance)
  .log/
    extract-log.ndjson    every event from every run
```

Failed runs leave a stub `.md` with `status: failed` + the URL + a retry hint, so no work is lost on disk. A note you changed is never written over: the new one gets a second name.

## Architecture

Single `Factory.run()` entry point; pluggable providers under `packages/provider-runtime/src/arcus/provider_runtime/providers/<kind>/`. Each provider implements a small `matches` / `predict_slug` / `extract` contract. See [What Arcus does](docs/what-arcus-does.md) and the [integration guide](docs/integration-guide.md).

## Development

```bash
uv sync --all-packages --all-extras
uv run pytest                                    # full test suite
uv run pytest packages/provider-runtime/tests/cli  # CLI only
uv run arcus --version
```

Roadmap and known issues are tracked in [GitHub issues](https://github.com/polleoai/arcus/issues).
