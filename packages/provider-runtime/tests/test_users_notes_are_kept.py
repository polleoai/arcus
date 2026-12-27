"""A run never writes over what a user wrote.

arcus writes over a note only if it is surely its own and as arcus left it, by
the JSON beside it: a failure note, and with `force` a finished one. Else it
takes another name, or writes nothing. Every test goes through Factory.run and
looks at the files.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from arcus.provider_runtime.factory import Factory
from arcus.provider_runtime.registry import ProviderRegistry
from arcus.provider_runtime.types import (
    EXIT_CODES, Asset, DetectionResult, ExtractionResult, SourceMetadata)

SRC = "https://e.test/a"
OTHER = "https://e.test/b"
MINE = "my own words\n"


class Provider:
    """Every source gets the slug "a". Says which run wrote a text, and fails,
    crashes, or brings pictures on demand."""
    kind = "stub"

    def __init__(self):
        self.runs, self.fail, self.crash, self.pictures, self.no_slug = 0, False, False, 0, False
        self.meanwhile, self.text, self.title, self.more = lambda: None, "", "A", {}

    def matches(self, raw):
        return DetectionResult(kind=self.kind, source_id=raw, raw=raw, metadata={})

    def predict_slug(self, detection):
        if self.no_slug:
            raise OSError("no network")
        return "a"

    def extract(self, detection, context):
        self.runs += 1
        self.meanwhile()
        if self.crash:
            raise RuntimeError("boom")
        slug = context.slug or "a"
        n = range(1, self.pictures + 1)
        assets = [Asset(path=f"{slug}.figures/figure-{i:02d}-p1.png", data=b"png%d" % i) for i in n]
        detail = {"figures": [{"file": a.path, "bytes": len(a.data)} for a in assets]} if assets else {}
        return ExtractionResult(
            status="failed" if self.fail else "success", kind=self.kind, extractor_detail=detail,
            metadata=SourceMetadata(source=detection.raw, source_id=detection.source_id, title=self.title, slug=slug,
                                    **self.more),
            text="" if self.fail else f"{self.text}text of run {self.runs}", segments=[], assets=assets,
            extracted_at="2026-12-27T00:00:00+00:00",
            **({"error": "down", "exit_code": 30} if self.fail else {}))


@pytest.fixture
def p():
    return Provider()


@pytest.fixture
def run(p, tmp_path):
    registry = ProviderRegistry()
    registry.register(p)
    return lambda raw=SRC, **kw: Factory(registry).run(raw, out_dir=tmp_path, **kw)


def files(out: Path) -> dict[str, bytes]:
    return {str(f.relative_to(out)): f.read_bytes() for f in sorted(out.rglob("*"))
            if f.is_file() and ".log" not in f.parts}


def last_event(out: Path) -> dict:
    return json.loads((out / ".log" / "extract-log.ndjson").read_text().splitlines()[-1])


def kept(before: dict[str, bytes], out: Path) -> None:
    after = files(out)
    for name, data in before.items():
        assert after.get(name) == data, f"{name} was changed or deleted"


def new_note(before: dict[str, bytes], out: Path) -> str:
    """The run wrote a second note, whole, and its event names it."""
    names = [n for n in files(out) if n.endswith(".md") and n not in before]
    assert len(names) == 1, names
    assert last_event(out)["md_path"] == str((out / names[0]).resolve())
    return (out / names[0]).read_text()


def without(text: str, *keys: str) -> str:
    return "".join(line for line in text.splitlines(True) if not line.startswith(tuple(f"{k}:" for k in keys)))


CHANGES = {
    "all properties removed": lambda t: MINE,
    "properties removed, text kept": lambda t: t.split("---\n", 2)[2] + MINE,
    "source_id removed": lambda t: without(t, "source_id") + MINE,
    "status removed": lambda t: without(t, "status") + MINE,
    "status changed": lambda t: t.replace("status: success", "status: read") + MINE,
    "closing line of the properties gone": lambda t: t.replace("\n---\n", "\n") + MINE,
    "a line above the properties": lambda t: MINE + t,
    "properties that are no YAML": lambda t: t.replace("---\n", "---\n: [\n", 1) + MINE,
}


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("change", CHANGES)
def test_a_note_that_lost_its_properties_is_kept(run, tmp_path, change, force):
    assert run() == 0
    note = tmp_path / "a.md"
    note.write_text(CHANGES[change](note.read_text()))
    before = files(tmp_path)
    assert run(force=force) == 0
    kept(before, tmp_path)
    assert "text of run 2" in new_note(before, tmp_path)
    # The second note is this source's from now on: a hit, and what force replaces.
    second = files(tmp_path)
    assert run() == 0 and files(tmp_path) == second
    assert run(force=True) == 0
    kept(before, tmp_path)
    assert set(files(tmp_path)) == set(second)


def test_a_note_in_another_encoding_is_kept(run, tmp_path):
    run()
    (tmp_path / "a.md").write_bytes("caf\u00e9".encode("latin-1"))
    before = files(tmp_path)
    assert run() == 0
    kept(before, tmp_path)
    new_note(before, tmp_path)


def test_a_finished_note_is_replaced_with_force_only(run, tmp_path):
    run()
    before = files(tmp_path)
    assert run() == 0 and files(tmp_path) == before
    assert run(force=True) == 0
    assert set(files(tmp_path)) == {"a.md", "a.json"}
    assert "text of run 2" in (tmp_path / "a.md").read_text()


EDITS = {
    "words below": lambda t: t + MINE,
    "words in the text": lambda t: t.replace("text of run", "text, as I see it, of run"),
    "words taken out": lambda t: t.replace("text of run", "run"),
    "the heading": lambda t: t.replace("\n# A\n", "\n# A, read twice\n"),
    "a property more": lambda t: t.replace("\nstatus:", "\ntags:\n- later\nstatus:"),
    "a property changed": lambda t: t.replace("title: A", "title: My title"),
    "a property removed": lambda t: without(t, "title"),
    "a comment in the properties": lambda t: t.replace("\nstatus:", "\n# my own words\nstatus:"),
}


@pytest.mark.parametrize("edit", EDITS)
def test_a_finished_note_that_was_edited_is_kept_with_force_too(run, tmp_path, edit):
    run()
    note = tmp_path / "a.md"
    text = EDITS[edit](note.read_text())
    assert text != note.read_text()
    note.write_text(text)
    before = files(tmp_path)
    assert run() == 0 and files(tmp_path) == before  # still a hit
    assert run(force=True) == 0
    kept(before, tmp_path)
    assert "text of run 2" in new_note(before, tmp_path)
    second = set(files(tmp_path))
    assert run(force=True) == 0  # replaces the second note, not the edited one
    kept(before, tmp_path)
    assert set(files(tmp_path)) == second


TEXTS = {
    "plain": ("A", ""),
    "own heading": ("A", "# A heading\n\n"),
    "a line across first": ("A", "---\n\n"),
    "code": ("`a` [b] <c> $x$ k:: v <% t %>", "```\n<% t %> [[n]] `= x`\n![](a.png)\n```\n\n"),
    "fields and maths": ("a:: b", "k:: v and [k:: v] `$= 1` $a_1 = b$ $$c$$ [[n]] ![[n]]\n\n[n]: https://e.test/?a=b\n\n"),
    "blanks around": ("  A  ", "\n\n   x\n\n"),
}
MORE = {"author": "Ann <b> %x%", "duration_ms": 61_499, "posted": "2026-12-01", "language": "en"}


@pytest.mark.parametrize("text", TEXTS)
def test_an_unedited_finished_note_is_replaced_with_force(p, run, tmp_path, text):
    (p.title, p.text), p.more, p.pictures = TEXTS[text], MORE, 1
    assert run() == 0
    names = set(files(tmp_path))
    assert run(force=True) == 0
    assert set(files(tmp_path)) == names
    assert "text of run 2" in (tmp_path / "a.md").read_text()


# Notes with their JSON, as these releases wrote them.
OLD = {
    '0.13.3 plain': (
        ('---\n'
         'source: https://e.test/a\n'
         'source_id: https://e.test/a\n'
         'title: A\n'
         'slug: a\n'
         'author: Ann <% t %>\n'
         'duration_seconds: 61\n'
         "posted: '2026-12-01'\n"
         'kind: stub\n'
         'extractor_detail:\n'
         '  n:\n'
         '  - 1\n'
         '  - <% t %>\n'
         'language: en\n'
         "extracted_at: '2026-12-01T00:00:00+00:00'\n"
         'status: success\n'
         '---\n'
         '\n'
         '# A\n'
         '\n'
         'text of 1\n'),
        ('{\n'
         '  "status": "success",\n'
         '  "kind": "stub",\n'
         '  "extractor_detail": {\n'
         '    "n": [\n'
         '      1,\n'
         '      "<% t %>"\n'
         '    ]\n'
         '  },\n'
         '  "metadata": {\n'
         '    "source": "https://e.test/a",\n'
         '    "source_id": "https://e.test/a",\n'
         '    "title": "A",\n'
         '    "slug": "a",\n'
         '    "author": "Ann <% t %>",\n'
         '    "duration_ms": 61499,\n'
         '    "posted": "2026-12-01",\n'
         '    "language": "en",\n'
         '    "description": null\n'
         '  },\n'
         '  "text": "text of 1",\n'
         '  "segments": [],\n'
         '  "extracted_at": "2026-12-01T00:00:00+00:00"\n'
         '}'),
    ),
    '0.13.3 code': (
        ('---\n'
         'source: https://e.test/a\n'
         'source_id: https://e.test/a\n'
         "title: 'C++ `x` [b] 100% a:: b'\n"
         'slug: a\n'
         'author: Ann <% t %>\n'
         'duration_seconds: 61\n'
         "posted: '2026-12-01'\n"
         'kind: stub\n'
         'extractor_detail:\n'
         '  n:\n'
         '  - 1\n'
         '  - <% t %>\n'
         'language: en\n'
         "extracted_at: '2026-12-01T00:00:00+00:00'\n"
         'status: success\n'
         '---\n'
         '\n'
         '# C++ \\`x\\` \\[b\\] 100% a:\\: b\n'
         '\n'
         '```\n'
         '<% t %> [[n]] `= x`\n'
         '```\n'
         '\n'
         'k:: v and `$= 1` $a_1$ [[n]] text of 1\n'),
        ('{\n'
         '  "status": "success",\n'
         '  "kind": "stub",\n'
         '  "extractor_detail": {\n'
         '    "n": [\n'
         '      1,\n'
         '      "<% t %>"\n'
         '    ]\n'
         '  },\n'
         '  "metadata": {\n'
         '    "source": "https://e.test/a",\n'
         '    "source_id": "https://e.test/a",\n'
         '    "title": "C++ `x` [b] 100% a:: b",\n'
         '    "slug": "a",\n'
         '    "author": "Ann <% t %>",\n'
         '    "duration_ms": 61499,\n'
         '    "posted": "2026-12-01",\n'
         '    "language": "en",\n'
         '    "description": null\n'
         '  },\n'
         '  "text": "```\\n<% t %> [[n]] `= x`\\n```\\n\\nk:: v and `$= 1` $a_1$ [[n]] text of 1",\n'
         '  "segments": [],\n'
         '  "extracted_at": "2026-12-01T00:00:00+00:00"\n'
         '}'),
    ),
    '0.13.3 templater': (
        ('---\n'
         'source: https://e.test/a\n'
         'source_id: https://e.test/a\n'
         'title: a <% t %>\n'
         'slug: a\n'
         'author: Ann <% t %>\n'
         'duration_seconds: 61\n'
         "posted: '2026-12-01'\n"
         'kind: stub\n'
         'extractor_detail:\n'
         '  n:\n'
         '  - 1\n'
         '  - <% t %>\n'
         'language: en\n'
         "extracted_at: '2026-12-01T00:00:00+00:00'\n"
         'status: success\n'
         '---\n'
         '\n'
         '# a &lt;% t %>\n'
         '\n'
         '```\n'
         '<% t %> [[n]] `= x`\n'
         '```\n'
         '\n'
         'k:: v and `$= 1` $a_1$ [[n]] text of 1\n'),
        ('{\n'
         '  "status": "success",\n'
         '  "kind": "stub",\n'
         '  "extractor_detail": {\n'
         '    "n": [\n'
         '      1,\n'
         '      "<% t %>"\n'
         '    ]\n'
         '  },\n'
         '  "metadata": {\n'
         '    "source": "https://e.test/a",\n'
         '    "source_id": "https://e.test/a",\n'
         '    "title": "a <% t %>",\n'
         '    "slug": "a",\n'
         '    "author": "Ann <% t %>",\n'
         '    "duration_ms": 61499,\n'
         '    "posted": "2026-12-01",\n'
         '    "language": "en",\n'
         '    "description": null\n'
         '  },\n'
         '  "text": "```\\n<% t %> [[n]] `= x`\\n```\\n\\nk:: v and `$= 1` $a_1$ [[n]] text of 1",\n'
         '  "segments": [],\n'
         '  "extracted_at": "2026-12-01T00:00:00+00:00"\n'
         '}'),
    ),
    '0.13.3 line': (
        ('---\n'
         'source: https://e.test/a\n'
         'source_id: https://e.test/a\n'
         'title: A\n'
         'slug: a\n'
         'author: Ann <% t %>\n'
         'duration_seconds: 61\n'
         "posted: '2026-12-01'\n"
         'kind: stub\n'
         'extractor_detail:\n'
         '  n:\n'
         '  - 1\n'
         '  - <% t %>\n'
         'language: en\n'
         "extracted_at: '2026-12-01T00:00:00+00:00'\n"
         'status: success\n'
         '---\n'
         '\n'
         '# A\n'
         '\n'
         '---\n'
         '\n'
         'text of 1\n'),
        ('{\n'
         '  "status": "success",\n'
         '  "kind": "stub",\n'
         '  "extractor_detail": {\n'
         '    "n": [\n'
         '      1,\n'
         '      "<% t %>"\n'
         '    ]\n'
         '  },\n'
         '  "metadata": {\n'
         '    "source": "https://e.test/a",\n'
         '    "source_id": "https://e.test/a",\n'
         '    "title": "A",\n'
         '    "slug": "a",\n'
         '    "author": "Ann <% t %>",\n'
         '    "duration_ms": 61499,\n'
         '    "posted": "2026-12-01",\n'
         '    "language": "en",\n'
         '    "description": null\n'
         '  },\n'
         '  "text": "---\\n\\ntext of 1",\n'
         '  "segments": [],\n'
         '  "extracted_at": "2026-12-01T00:00:00+00:00"\n'
         '}'),
    ),
    '0.13.3 failure': (
        ('---\n'
         'source: https://e.test/[[a]]?<%\n'
         'source_id: https://e.test/a\n'
         'slug: a\n'
         'kind: stub\n'
         'title: a <% t %>\n'
         'status: failed\n'
         'exit_code: 30\n'
         'extractor_attempted:\n'
         '- x\n'
         'error: down <% t %>\n'
         "attempted_at: '2026-12-27T17:43:11.796433+00:00'\n"
         '---\n'
         '\n'
         '(no body \u2014 extraction failed; rework with `arcus --force https://e.test/[[a]]?<%`)\n'),
        ('{\n'
         '  "status": "failed",\n'
         '  "kind": "stub",\n'
         '  "source": "https://e.test/[[a]]?<%",\n'
         '  "source_id": "https://e.test/a",\n'
         '  "slug": "a",\n'
         '  "title": "a <% t %>",\n'
         '  "exit_code": 30,\n'
         '  "extractor_attempted": [\n'
         '    "x"\n'
         '  ],\n'
         '  "error": "down <% t %>",\n'
         '  "attempted_at": "2026-12-27T17:43:11.796433+00:00"\n'
         '}'),
    ),
    '0.9.0 plain': (
        ('---\n'
         'source: https://e.test/a\n'
         'source_id: https://e.test/a\n'
         'title: A\n'
         'slug: a\n'
         'author: Ann <% t %>\n'
         'duration_seconds: 61\n'
         "posted: '2026-12-01'\n"
         'kind: stub\n'
         'extractor_detail:\n'
         '  n:\n'
         '  - 1\n'
         '  - <% t %>\n'
         'language: en\n'
         "extracted_at: '2026-12-01T00:00:00+00:00'\n"
         'status: success\n'
         '---\n'
         '\n'
         '# A\n'
         '\n'
         'text of 1\n'),
        ('{\n'
         '  "status": "success",\n'
         '  "kind": "stub",\n'
         '  "extractor_detail": {\n'
         '    "n": [\n'
         '      1,\n'
         '      "<% t %>"\n'
         '    ]\n'
         '  },\n'
         '  "metadata": {\n'
         '    "source": "https://e.test/a",\n'
         '    "source_id": "https://e.test/a",\n'
         '    "title": "A",\n'
         '    "slug": "a",\n'
         '    "author": "Ann <% t %>",\n'
         '    "duration_ms": 61499,\n'
         '    "posted": "2026-12-01",\n'
         '    "language": "en",\n'
         '    "description": null\n'
         '  },\n'
         '  "text": "text of 1",\n'
         '  "segments": [],\n'
         '  "extracted_at": "2026-12-01T00:00:00+00:00"\n'
         '}'),
    ),
    '0.9.0 code': (
        ('---\n'
         'source: https://e.test/a\n'
         'source_id: https://e.test/a\n'
         "title: 'C++ `x` [b] 100% a:: b'\n"
         'slug: a\n'
         'author: Ann <% t %>\n'
         'duration_seconds: 61\n'
         "posted: '2026-12-01'\n"
         'kind: stub\n'
         'extractor_detail:\n'
         '  n:\n'
         '  - 1\n'
         '  - <% t %>\n'
         'language: en\n'
         "extracted_at: '2026-12-01T00:00:00+00:00'\n"
         'status: success\n'
         '---\n'
         '\n'
         '# C++ `x` [b] 100% a:: b\n'
         '\n'
         '```\n'
         '<% t %> [[n]] `= x`\n'
         '```\n'
         '\n'
         'k:: v and `$= 1` $a_1$ [[n]] text of 1\n'),
        ('{\n'
         '  "status": "success",\n'
         '  "kind": "stub",\n'
         '  "extractor_detail": {\n'
         '    "n": [\n'
         '      1,\n'
         '      "<% t %>"\n'
         '    ]\n'
         '  },\n'
         '  "metadata": {\n'
         '    "source": "https://e.test/a",\n'
         '    "source_id": "https://e.test/a",\n'
         '    "title": "C++ `x` [b] 100% a:: b",\n'
         '    "slug": "a",\n'
         '    "author": "Ann <% t %>",\n'
         '    "duration_ms": 61499,\n'
         '    "posted": "2026-12-01",\n'
         '    "language": "en",\n'
         '    "description": null\n'
         '  },\n'
         '  "text": "```\\n<% t %> [[n]] `= x`\\n```\\n\\nk:: v and `$= 1` $a_1$ [[n]] text of 1",\n'
         '  "segments": [],\n'
         '  "extracted_at": "2026-12-01T00:00:00+00:00"\n'
         '}'),
    ),
    '0.3.1 own heading': (
        ('---\n'
         'source: https://e.test/a\n'
         'source_id: https://e.test/a\n'
         'title: A\n'
         'slug: a\n'
         'author: Ann <% t %>\n'
         'duration_seconds: 61\n'
         "posted: '2026-12-01'\n"
         'kind: stub\n'
         'extractor_detail:\n'
         '  n:\n'
         '  - 1\n'
         '  - <% t %>\n'
         'language: en\n'
         "extracted_at: '2026-12-01T00:00:00+00:00'\n"
         'status: success\n'
         '---\n'
         '\n'
         '# A\n'
         '\n'
         '# Own title\n'
         '\n'
         'text of 1\n'),
        ('{\n'
         '  "status": "success",\n'
         '  "kind": "stub",\n'
         '  "extractor_detail": {\n'
         '    "n": [\n'
         '      1,\n'
         '      "<% t %>"\n'
         '    ]\n'
         '  },\n'
         '  "metadata": {\n'
         '    "source": "https://e.test/a",\n'
         '    "source_id": "https://e.test/a",\n'
         '    "title": "A",\n'
         '    "slug": "a",\n'
         '    "author": "Ann <% t %>",\n'
         '    "duration_ms": 61499,\n'
         '    "posted": "2026-12-01",\n'
         '    "language": "en"\n'
         '  },\n'
         '  "text": "# Own title\\n\\ntext of 1",\n'
         '  "segments": [],\n'
         '  "extracted_at": "2026-12-01T00:00:00+00:00"\n'
         '}'),
    ),
    '0.4.0 own part': (
        ('---\n'
         'source: https://e.test/a\n'
         'source_id: https://e.test/a\n'
         'title: C++ `x`\n'
         'slug: a\n'
         'author: Ann <% t %>\n'
         'duration_seconds: 61\n'
         "posted: '2026-12-01'\n"
         'kind: stub\n'
         'extractor_detail:\n'
         '  n:\n'
         '  - 1\n'
         '  - <% t %>\n'
         'language: en\n'
         "extracted_at: '2026-12-01T00:00:00+00:00'\n"
         'status: success\n'
         '---\n'
         '\n'
         '# C++ `x`\n'
         '\n'
         '## Part one\n'
         '\n'
         'text of 1\n'),
        ('{\n'
         '  "status": "success",\n'
         '  "kind": "stub",\n'
         '  "extractor_detail": {\n'
         '    "n": [\n'
         '      1,\n'
         '      "<% t %>"\n'
         '    ]\n'
         '  },\n'
         '  "metadata": {\n'
         '    "source": "https://e.test/a",\n'
         '    "source_id": "https://e.test/a",\n'
         '    "title": "C++ `x`",\n'
         '    "slug": "a",\n'
         '    "author": "Ann <% t %>",\n'
         '    "duration_ms": 61499,\n'
         '    "posted": "2026-12-01",\n'
         '    "language": "en"\n'
         '  },\n'
         '  "text": "## Part one\\n\\ntext of 1",\n'
         '  "segments": [],\n'
         '  "extracted_at": "2026-12-01T00:00:00+00:00"\n'
         '}'),
    ),
    '0.9.0 carriage return': (
        ('---\n'
         'source: https://e.test/a\n'
         'source_id: https://e.test/a\n'
         'title: A\n'
         'slug: a\n'
         'author: Ann <% t %>\n'
         'duration_seconds: 61\n'
         "posted: '2026-12-01'\n"
         'kind: stub\n'
         'extractor_detail:\n'
         '  n:\n'
         '  - 1\n'
         '  - <% t %>\n'
         'language: en\n'
         "extracted_at: '2026-12-01T00:00:00+00:00'\n"
         'status: success\n'
         '---\n'
         '\n'
         '# A\n'
         '\n'
         'one\r\n'
         'two\rtext of 1\n'),
        ('{\n'
         '  "status": "success",\n'
         '  "kind": "stub",\n'
         '  "extractor_detail": {\n'
         '    "n": [\n'
         '      1,\n'
         '      "<% t %>"\n'
         '    ]\n'
         '  },\n'
         '  "metadata": {\n'
         '    "source": "https://e.test/a",\n'
         '    "source_id": "https://e.test/a",\n'
         '    "title": "A",\n'
         '    "slug": "a",\n'
         '    "author": "Ann <% t %>",\n'
         '    "duration_ms": 61499,\n'
         '    "posted": "2026-12-01",\n'
         '    "language": "en",\n'
         '    "description": null\n'
         '  },\n'
         '  "text": "one\\r\\ntwo\\rtext of 1",\n'
         '  "segments": [],\n'
         '  "extracted_at": "2026-12-01T00:00:00+00:00"\n'
         '}'),
    ),
    '0.13.3 carriage return': (
        ('---\n'
         'source: https://e.test/a\n'
         'source_id: https://e.test/a\n'
         'title: "A [b]\\rB"\n'
         'slug: a\n'
         'author: Ann <% t %>\n'
         'duration_seconds: 61\n'
         "posted: '2026-12-01'\n"
         'kind: stub\n'
         'extractor_detail:\n'
         '  n:\n'
         '  - 1\n'
         '  - <% t %>\n'
         'language: en\n'
         "extracted_at: '2026-12-01T00:00:00+00:00'\n"
         'status: success\n'
         '---\n'
         '\n'
         '# A \\[b\\]\rB\n'
         '\n'
         'one\r\n'
         'two\rtext of 1\n'),
        ('{\n'
         '  "status": "success",\n'
         '  "kind": "stub",\n'
         '  "extractor_detail": {\n'
         '    "n": [\n'
         '      1,\n'
         '      "<% t %>"\n'
         '    ]\n'
         '  },\n'
         '  "metadata": {\n'
         '    "source": "https://e.test/a",\n'
         '    "source_id": "https://e.test/a",\n'
         '    "title": "A [b]\\rB",\n'
         '    "slug": "a",\n'
         '    "author": "Ann <% t %>",\n'
         '    "duration_ms": 61499,\n'
         '    "posted": "2026-12-01",\n'
         '    "language": "en",\n'
         '    "description": null\n'
         '  },\n'
         '  "text": "one\\r\\ntwo\\rtext of 1",\n'
         '  "segments": [],\n'
         '  "extracted_at": "2026-12-01T00:00:00+00:00"\n'
         '}'),
    ),
}


@pytest.mark.parametrize("old", OLD)
def test_an_unedited_note_of_an_earlier_release_is_replaced(run, tmp_path, old):
    for name, text in zip(("a.md", "a.json"), OLD[old]):
        (tmp_path / name).write_text(text, encoding="utf-8")
    assert run(force="failure" not in old) == 0
    assert set(files(tmp_path)) == {"a.md", "a.json"}
    assert "text of run 1" in (tmp_path / "a.md").read_text()


@pytest.mark.parametrize("old", OLD)
def test_an_edited_note_of_an_earlier_release_is_kept(run, tmp_path, old):
    for name, text in zip(("a.md", "a.json"), OLD[old]):
        (tmp_path / name).write_text(text + (MINE if name == "a.md" else ""), encoding="utf-8")
    before = files(tmp_path)
    assert run(force=True) == 0
    kept(before, tmp_path)


# Edits that arcus's last step would undo: only an exact comparison sees them.
QUIET = {
    "a block made live again": lambda t: t.replace("```\ndataview", "```dataview\n"),
    "words behind a fence": lambda t: t.replace("```\nplain", "``` my own words\nplain"),
    "a link made live again": lambda t: t.replace("\\[[Note", "[[Note"),
    "a field made live again": lambda t: re.sub("due:[\\\\\u200b]:", "due::", t),
    "a tag made live again": lambda t: t.replace("&lt;b>", "<b>"),
    "the invisible character in a property": lambda t: t.replace("title: a <\u200b%", "title: a <%"),
}


@pytest.mark.parametrize("edit", QUIET)
def test_an_edit_that_the_last_step_would_undo_is_kept(p, run, tmp_path, edit):
    p.title = "a <% t %>"
    p.text = "```\ndataview\n```\n\n```\nplain\n```\n\n\\[[Note]] due:\\: x &lt;b>\n\n"
    run()
    note = tmp_path / "a.md"
    text = QUIET[edit](note.read_text())
    assert text != note.read_text()
    note.write_text(text)
    before = files(tmp_path)
    assert run(force=True) == 0
    kept(before, tmp_path)


def test_the_second_note_stays_the_one_after_the_first_is_deleted(run, tmp_path):
    """What the announcement advises: move your words over, delete the old note."""
    run()
    note = tmp_path / "a.md"
    note.write_text(note.read_text() + MINE)
    run(force=True)
    note.unlink()
    notes = sorted(tmp_path.glob("*.md"))
    assert run(force=True) == 0
    assert sorted(tmp_path.glob("*.md")) == notes
    assert "text of run 3" in notes[0].read_text()


@pytest.mark.parametrize("source", [SRC, "short", "a-video-id1"])
def test_a_source_can_be_captured_after_any_number_of_edits(run, tmp_path, source):
    before = {}
    for n in range(1, 8):
        assert run(source, force=True) == 0
        note = Path(last_event(tmp_path)["md_path"])
        assert f"text of run {n}" in note.read_text()
        kept(before, tmp_path)
        note.write_text(note.read_text() + MINE)
        before = files(tmp_path)
    assert len(list(tmp_path.glob("*.md"))) == 7
    assert run(source) == 0 and files(tmp_path) == before


@pytest.mark.parametrize("head", ["created: 2026-02-30", "x: " + "[" * 5000], ids=["no such day", "nested"])
@pytest.mark.parametrize("force", [False, True])
def test_properties_that_python_cannot_read_stop_no_run(run, tmp_path, head, force):
    (tmp_path / "a.md").write_text(f"---\n{head}\n---\n{MINE}")
    before = files(tmp_path)
    assert run(force=force) == 0
    kept(before, tmp_path)
    new_note(before, tmp_path)


@pytest.mark.parametrize("name", ["a.md", "a.json"])
def test_a_note_that_the_user_locked_is_kept(p, run, tmp_path, name):
    p.pictures = 2
    run()
    (tmp_path / name).chmod(0o444)
    before = files(tmp_path)
    p.pictures = 0
    assert run(force=True) == 0
    kept(before, tmp_path)


def test_a_text_that_cannot_be_written_leaves_everything_as_it_was(p, run, tmp_path):
    p.pictures = 1
    run()
    before = files(tmp_path)
    p.text = "\udce9 "
    assert run(force=True) == EXIT_CODES["PROVIDER_PRIMARY_FAILED"]
    assert files(tmp_path) == before
    assert last_event(tmp_path)["event"] == "failed"


# ── the failure note, which a second run replaces without force ─────────────

@pytest.mark.parametrize("crash", [False, True])
@pytest.mark.parametrize("source", [SRC, "https://e.test/`a`", "https://e.test/[[a]]::<%", "# a: 'b' \"c\"",
                                    "https://e.test/caf\u00e9?q=1#x"])
def test_an_untouched_failure_note_is_replaced(p, run, tmp_path, source, crash):
    p.fail, p.crash = not crash, crash
    assert run(source) != 0
    assert run(source) != 0
    p.fail = p.crash = False
    assert run(source) == 0
    assert set(files(tmp_path)) == {"a.md", "a.json"}
    assert "text of run 3" in (tmp_path / "a.md").read_text()


STUB_CHANGES = {
    "words below": lambda t: t + MINE,
    "words on arcus's line": lambda t: t.rstrip("\n") + " " + MINE,
    "words instead of arcus's": lambda t: t[:t.index("\n---\n") + 5] + MINE,
    "a property more": lambda t: t.replace("\nstatus:", "\nrating: 5\nstatus:"),
    "a property changed": lambda t: t.replace("error: down", "error: my own words"),
    "a property removed": lambda t: without(t, "status"),
    "a comment in the properties": lambda t: t.replace("\nstatus:", "\n# my own words\nstatus:"),
}


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("fails", [False, True])
@pytest.mark.parametrize("change", STUB_CHANGES)
def test_a_changed_failure_note_is_kept(p, run, tmp_path, change, fails, force):
    p.fail = True
    run()
    note = tmp_path / "a.md"
    text = STUB_CHANGES[change](note.read_text())
    assert text != note.read_text()
    note.write_text(text)
    before = files(tmp_path)
    p.fail = fails
    assert run(force=force) == (30 if fails else 0)
    kept(before, tmp_path)
    if not fails:
        new_note(before, tmp_path)


def test_a_failure_note_whose_json_is_gone_is_kept(p, run, tmp_path):
    """Nothing says any more what arcus had written into it."""
    p.fail = True
    run()
    (tmp_path / "a.json").unlink()
    before = files(tmp_path)
    p.fail = False
    assert run() == 0
    kept(before, tmp_path)


@pytest.mark.parametrize("edited", [False, True])
@pytest.mark.parametrize("crash", [False, True])
def test_a_failed_run_with_force_keeps_the_finished_note(p, run, tmp_path, crash, edited):
    p.pictures = 1
    run()
    if edited:
        (tmp_path / "a.md").write_text((tmp_path / "a.md").read_text() + MINE)
    before = files(tmp_path)
    p.pictures, p.fail, p.crash = 0, not crash, crash
    assert run(force=True) == (EXIT_CODES["PROVIDER_PRIMARY_FAILED"] if crash else 30)
    kept(before, tmp_path)
    assert edited or files(tmp_path) == before  # an edited one: the failure note takes a second name
    events = [json.loads(line) for line in (tmp_path / ".log" / "extract-log.ndjson").read_text().splitlines()]
    failed = [e for e in events if e["event"] == "failed"]
    assert len(failed) == 1 and ("boom" if crash else "down") in failed[0]["error"]
    assert edited or "not overwriting" in failed[0]["warning"]


# ── the files beside the note ───────────────────────────────────────────────

@pytest.mark.parametrize("force", [False, True])
def test_a_renamed_note_keeps_its_pictures(p, run, tmp_path, force):
    p.pictures = 2
    run()
    (tmp_path / "a.md").rename(tmp_path / "My note.md")  # still shows a.figures/figure-01-p1.png
    before = files(tmp_path)
    p.pictures = 0
    assert run(force=force) == 0
    kept(before, tmp_path)
    new_note(before, tmp_path)


def test_a_deleted_note_comes_back_under_its_name(run, tmp_path):
    run()
    (tmp_path / "a.md").unlink()
    assert run() == 0
    assert set(files(tmp_path)) == {"a.md", "a.json"}


@pytest.mark.parametrize("blank", ["", "\n \n"])
def test_an_empty_note_beside_its_json_is_filled_again(run, tmp_path, blank):
    run()
    (tmp_path / "a.md").write_text(blank)
    assert run() == 0
    assert set(files(tmp_path)) == {"a.md", "a.json"}


def test_an_empty_note_of_the_users_is_kept(run, tmp_path):
    (tmp_path / "a.md").write_text("")
    assert run() == 0
    assert (tmp_path / "a.md").read_text() == ""


PICTURES = {
    "a picture drawn on": lambda d: (d / "figure-01-p1.png").write_bytes(b"png1 and an arrow"),
    "a picture with a name like arcus's": lambda d: (d / "figure-03-p1.png").write_bytes(b"mine"),
    "a picture added": lambda d: (d / "photo.png").write_bytes(b"mine"),
    "a folder added": lambda d: ((d / "raw").mkdir(), (d / "raw" / "x").write_bytes(b"mine")),
}


@pytest.mark.parametrize("change", PICTURES)
def test_the_users_pictures_are_kept(p, run, tmp_path, change):
    p.pictures = 2
    run()
    PICTURES[change](tmp_path / "a.figures")
    before = files(tmp_path)
    assert run(force=True) == 0
    kept(before, tmp_path)
    new_note(before, tmp_path)


@pytest.mark.parametrize("fails", [False, True])
def test_a_picture_beside_a_failure_note_is_kept(p, run, tmp_path, fails):
    p.fail = True
    run()
    (tmp_path / "a.figures").mkdir()
    (tmp_path / "a.figures" / "figure-01.png").write_bytes(b"mine")
    before = files(tmp_path)
    p.fail = fails
    run()
    kept(before, tmp_path)


def test_a_folder_of_pictures_that_the_user_moved_and_linked_is_kept(p, run, tmp_path):
    p.pictures = 1
    run()
    (tmp_path / "a.figures").rename(tmp_path / "elsewhere")
    (tmp_path / "a.figures").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    assert run(force=True) == 0
    assert (tmp_path / "a.figures").is_symlink() and (tmp_path / "elsewhere" / "figure-01-p1.png").exists()


def test_a_json_with_a_key_more_in_its_metadata_is_kept(run, tmp_path):
    run()
    js = tmp_path / "a.json"
    data = json.loads(js.read_text())
    data["metadata"]["my_notes"] = "mine"
    js.write_text(json.dumps(data, indent=2, ensure_ascii=False))
    before = files(tmp_path)
    assert run(force=True) == 0
    kept(before, tmp_path)


@pytest.mark.parametrize("state", ["finished", "failure note", "note gone"])
def test_a_json_with_something_of_the_users_is_kept(p, run, tmp_path, state):
    p.fail = state == "failure note"
    run()
    js = tmp_path / "a.json"
    js.write_text(json.dumps({**json.loads(js.read_text()), "my_notes": "mine"}, indent=2, ensure_ascii=False))
    if state == "note gone":
        (tmp_path / "a.md").rename(tmp_path / "My note.md")
    before = files(tmp_path)
    p.fail = False
    assert run(force=state == "finished") == 0
    kept(before, tmp_path)


def test_pictures_without_the_json_that_lists_them_are_kept(p, run, tmp_path):
    p.pictures = 1
    run()
    (tmp_path / "a.json").unlink()
    before = files(tmp_path)
    assert run(force=True) == 0
    kept(before, tmp_path)


def test_arcus_own_pictures_are_replaced_with_force(p, run, tmp_path):
    p.pictures = 2
    run()
    (tmp_path / "a.figures" / ".DS_Store").write_bytes(b"written by the Finder")
    (tmp_path / "a.figures" / "._figure-01-p1.png").write_bytes(b"written by macOS on some drives")
    p.pictures = 1
    assert run(force=True) == 0
    assert set(files(tmp_path)) == {"a.md", "a.json", "a.figures/figure-01-p1.png"}


@pytest.mark.parametrize("what", ["folder", "file", "link"])
def test_something_of_the_users_with_the_pictures_name_is_kept(p, run, tmp_path, what):
    p.pictures = 1
    figures, home = tmp_path / "a.figures", tmp_path / "home"
    home.mkdir()
    (home / "x.png").write_bytes(b"mine")
    if what == "folder":
        home.rename(figures)
    elif what == "file":
        figures.write_bytes(b"mine")
    else:
        figures.symlink_to(home, target_is_directory=True)
    before = files(tmp_path)
    assert run() == 0
    kept(before, tmp_path)
    assert figures.is_symlink() == (what == "link")
    new_note(before, tmp_path)


def test_a_link_that_leads_nowhere_is_not_written_through(run, tmp_path):
    (tmp_path / "a.md").symlink_to(tmp_path / "elsewhere.md")
    assert run() == 0
    assert os.path.islink(tmp_path / "a.md") and not (tmp_path / "elsewhere.md").exists()


def test_the_json_of_another_source_is_kept(run, tmp_path):
    """The user moved files about: this source's note, beside another one's JSON."""
    run()
    run(OTHER)
    next(tmp_path.glob("a--*.md")).unlink()
    next(tmp_path.glob("a--*.json")).replace(tmp_path / "a.json")
    before = files(tmp_path)
    assert run(force=True) == 0
    kept(before, tmp_path)
    new_note(before, tmp_path)


# ── what happens while a run is under way ───────────────────────────────────

@pytest.mark.parametrize("fails", [False, True])
def test_a_note_written_during_the_run_is_kept(p, run, tmp_path, fails):
    p.fail = fails
    p.meanwhile = lambda: (tmp_path / "a.md").write_text(MINE)
    assert run() != 0
    assert files(tmp_path) == {"a.md": MINE.encode()}
    event = last_event(tmp_path)
    assert event["event"] == "failed" and event["slug"] == "a"
    assert "not overwriting" in event["warning" if fails else "error"]
    assert not fails or event["error"] == "down"


def test_a_note_that_another_run_finished_meanwhile_is_kept(p, run, tmp_path):
    def other_run():
        p.meanwhile = lambda: None
        assert run() == 0

    p.meanwhile = other_run
    assert run() == EXIT_CODES["PROVIDER_PRIMARY_FAILED"]
    assert "text of run 2" in (tmp_path / "a.md").read_text()
    assert "--force" in last_event(tmp_path)["error"]


def test_without_a_predicted_name_a_finished_note_is_a_hit(p, run, tmp_path):
    """predict_slug failed, so nothing looked for a finished note before the run."""
    run()
    (tmp_path / "a.md").write_text((tmp_path / "a.md").read_text() + MINE)
    before = files(tmp_path)
    p.no_slug = True
    assert run() == 0
    assert files(tmp_path) == before
    assert last_event(tmp_path)["event"] == "cache_hit"


def test_without_a_predicted_name_an_edited_note_is_kept_with_force_too(p, run, tmp_path):
    run()
    (tmp_path / "a.md").write_text((tmp_path / "a.md").read_text() + MINE)
    before = files(tmp_path)
    p.no_slug = True
    assert run(force=True) == 0
    kept(before, tmp_path)
    event = last_event(tmp_path)
    assert event["slug"] == Path(event["md_path"]).stem and f"slug: {event['slug']}\n" in new_note(before, tmp_path)


def test_without_a_predicted_name_a_text_that_shows_pictures_is_not_renamed(p, run, tmp_path):
    """The pictures' addresses in the text hold the name: nothing is written."""
    run()
    (tmp_path / "a.md").write_text(MINE)
    before = files(tmp_path)
    p.no_slug, p.pictures = True, 1
    assert run() == EXIT_CODES["PROVIDER_PRIMARY_FAILED"]
    assert files(tmp_path) == before
    assert "not overwriting" in last_event(tmp_path)["error"]
