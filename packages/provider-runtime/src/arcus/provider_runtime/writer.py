"""On-disk output writer: success .md + .json, failure stub .md, cache check."""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import shutil
import re
from dataclasses import asdict
from pathlib import Path
from typing import Any

import yaml

from .final_markdown import final_markdown, inert_value
from .log import now_iso
from .providers._shared.markdown_text import escape_md_text
from .types import ExtractionResult, SourceMetadata, final_segments


_STATUS_LINE = re.compile(r"^status:\s*success\s*$", re.MULTILINE)
_SAFE_ID = re.compile(r"[A-Za-z0-9_-]+")
_SUCCESS_KEYS = {"status", "kind", "extractor_detail", "metadata", "text", "segments", "extracted_at"}
_FAILURE_KEYS = {"status", "kind", "source", "source_id", "slug", "title", "exit_code",
                 "extractor_attempted", "error", "attempted_at"}


class SlugTakenError(Exception):
    """An output stem already holds another source's extraction, or something
    that is not surely arcus's own any more.

    Raised by the writers instead of overwriting it."""

    def __init__(self, slug: str, owner: str | None, source_id: str) -> None:
        self.slug, self.owner, self.source_id = slug, owner, source_id
        if owner and owner == _note_value(source_id):
            held = "this source's note, finished (then --force replaces it) or changed since arcus wrote it,"
        else:
            held = f"source {owner!r}" if owner else "a file arcus cannot attribute"
        super().__init__(
            f"output {slug!r} already holds {held}; not overwriting it with {source_id!r}")


_UNKNOWN = object()


# A JSON or a note in the output folder may be anyone's: broken, no object, or so
# deeply nested ("[[[[...") that reading it ends with a RecursionError.
_UNREADABLE = (OSError, ValueError, AttributeError, RecursionError)


def _slug_owner(out_dir: Path, slug: str):
    """The source_id (as a note has it, _note_value) whose output occupies
    `<slug>`: None when the stem is free (no .md, .json or .figures), _UNKNOWN
    when files exist but name no source. A note speaks for itself: the JSON
    beside it doesn't make it arcus's when the user took its properties out."""
    md, js = out_dir / f"{slug}.md", out_dir / f"{slug}.json"
    text = _note_text(md)
    if text is None or text.strip():
        sid = _read_frontmatter(text or "").get("source_id")
        return _UNKNOWN if sid is None else _note_value(str(sid))
    if js.is_file():
        try:
            data = json.loads(js.read_text(encoding="utf-8"))
            sid = data.get("source_id") or (data.get("metadata") or {}).get("source_id")
        except _UNREADABLE:
            sid = None
        if sid is not None:
            return _note_value(str(sid))
    if any(map(os.path.lexists, (md, js, _figures_dir(out_dir, slug)))):
        return _UNKNOWN
    return None


def _is_from(owner: Any, js: Path, source_id: str) -> bool:
    """Is the output whose note names `owner` (a _note_value) this source's? Two
    sources can have one value there ("a<%" and "a<", an invisible character,
    "%"), so the true source_id in the JSON beside the note decides, if that
    JSON is this note's."""
    if owner != _note_value(source_id):
        return False
    try:
        data = json.loads(js.read_text(encoding="utf-8"))
        true = data.get("source_id") or (data.get("metadata") or {}).get("source_id")
    except _UNREADABLE:
        true = None
    return true is None or true == source_id or _note_value(true) != owner


def _note_text(md: Path) -> str | None:
    """The note's text, "" when there is none, None when it can't be read."""
    try:
        return md.read_text(encoding="utf-8") if os.path.lexists(md) else ""
    except (OSError, UnicodeDecodeError):
        return None


def _may_replace(out_dir: Path, slug: str, source_id: str, finished: bool) -> bool:
    """`<slug>` is this source's. Are its files surely as arcus left them, so that
    writing over them loses nothing of the user's? A finished note is replaced
    only if the caller says so (`finished`)."""
    md, js, figures = out_dir / f"{slug}.md", out_dir / f"{slug}.json", _figures_dir(out_dir, slug)
    try:
        written = js.read_text(encoding="utf-8")
        data = json.loads(written)
        if (set(data) != (_SUCCESS_KEYS if data["status"] == "success" else _FAILURE_KEYS)
                or written != _json(data) or not os.access(js, os.W_OK)):
            return False
        text = _note_text(md)
        if text == "" or text and not text.strip():
            # The note is gone: deleted, or renamed and still showing its pictures.
            return not os.path.lexists(figures)
        return (text is not None and os.access(md, os.W_OK) and (finished or data["status"] != "success")
                and _is_untouched(text, data) and _own_figures(figures, data))
    except (OSError, ValueError, RecursionError, KeyError, TypeError, AttributeError):
        return False  # no JSON, or none of arcus's


def _is_untouched(text: str, data: dict[str, Any]) -> bool:
    """Is `text`, to the letter, the note that arcus wrote together with the JSON
    `data`? Either as this version writes it or as an earlier one did: values and
    text without the last step, up to 0.9.0 the title without escapes, and up to
    0.4.0 the title above a text with a heading of its own too."""
    fm, true = _read_frontmatter(text), _properties(data)
    head = f"---\n{_yaml(fm)}---\n"
    if not text.startswith(head):
        return False
    body = text[len(head):]
    if data["status"] != "success":
        return fm in (_note_value(true), true) and body in _stub_bodies(data["source"])
    title = data["metadata"]["title"]
    heading = escape_md_text(title)
    if fm == _note_value(true) and body == final_markdown(_body(heading, data["text"])):
        return True
    old = [_body(heading.replace("\u200b", ""), data["text"])]
    if old[0]:
        old.append(f"\n# {title}\n\n{data['text'].strip()}\n")
    # `text` was read with every line end as \n.
    return fm == true and body in [b.replace("\r\n", "\n").replace("\r", "\n") for b in old]


def _properties(data: dict[str, Any]) -> dict[str, Any]:
    """The note's frontmatter, from what the JSON beside it holds."""
    if data["status"] != "success":
        keys = ("source", "source_id", "slug", "kind", "title", "status", "exit_code",
                "extractor_attempted", "error", "attempted_at")
        return {k: data[k] for k in keys if k != "title" or data[k]}
    m = asdict(SourceMetadata(**data["metadata"]))
    fm = {k: m[k] for k in ("source", "source_id", "title", "slug")}
    if m["author"]:
        fm["author"] = m["author"]
    if m["duration_ms"] is not None:
        fm["duration_seconds"] = round(m["duration_ms"] / 1000)
    if m["posted"]:
        fm["posted"] = m["posted"]
    fm["kind"] = data["kind"]
    if data["extractor_detail"]:
        fm["extractor_detail"] = data["extractor_detail"]
    if m["language"]:
        fm["language"] = m["language"]
    fm["extracted_at"] = data["extracted_at"]
    fm["status"] = "success"
    return fm


def _body(heading: str, text: str) -> str:
    stripped = text.strip()
    if not stripped:
        return ""
    if re.match(r"^#{1,6}\s", stripped):  # body already opens with its own heading
        return f"\n{stripped}\n"
    return f"\n# {heading}\n\n{stripped}\n"


def _own_figures(figures: Path, data: dict[str, Any]) -> bool:
    """Only pictures that the JSON lists, each of the size it says?"""
    if not os.path.lexists(figures):
        return True
    if figures.is_symlink() or not figures.is_dir():
        return False
    listed = data["extractor_detail"].get("figures", []) if data["status"] == "success" else []
    sizes = {f["file"].rpartition("/")[2]: f["bytes"] for f in listed}
    return all(
        p.name == ".DS_Store" or p.name.startswith("._")  # macOS's own
        or (not p.is_symlink() and p.is_file() and sizes.get(p.name) == p.stat().st_size)
        for p in figures.iterdir())


def _stub_bodies(source: str) -> tuple[str, str]:
    """The text of a failure note: with the command, and for a source that is
    not plain text in inline code."""
    begin = "\n(no body — extraction failed; rework with "
    return (f"{begin}`arcus --force {source}`)\n",
            f"{begin}`arcus --force` and the `source` in the .json beside this note)\n")


def _check_owner(out_dir: Path, slug: str, source_id: str, finished: bool) -> None:
    owner = _slug_owner(out_dir, slug)
    if owner is not None and not _is_from(owner, out_dir / f"{slug}.json", source_id):
        raise SlugTakenError(slug, None if owner is _UNKNOWN else owner, source_id)
    if owner is not None and not _may_replace(out_dir, slug, source_id, finished):
        raise SlugTakenError(slug, owner, source_id)


def claim_slug(out_dir: Path, slug: str, source_id: str, *, finished: bool = True) -> str:
    """Return the output stem for `source_id`: one no other source holds, and
    where writing loses nothing of the user's (_may_replace).

    The bare `slug` when it is free or already this source's; otherwise
    `<slug>--<tag>`, where the tag is `source_id[:8]` for a filename-safe id
    (a YouTube video id) and a hash of it otherwise (paths and URLs), then the
    full id / full hash, then that with -2, -3 ... A re-run of a source lands on
    the name it had.
    """
    if _SAFE_ID.fullmatch(source_id):
        tags = [source_id[:8], source_id]
    else:
        digest = hashlib.sha256(source_id.encode("utf-8", "surrogatepass")).hexdigest()
        tags = [digest[:10], digest]
    names = [slug, *(f"{slug}--{t}" for t in tags)] if slug else tags
    owners = {}
    for stem in itertools.chain(dict.fromkeys(names), (f"{names[-1]}-{n}" for n in itertools.count(2))):
        owners[stem] = _slug_owner(out_dir, stem)
        if owners[stem] is None and len(owners) >= len(set(names)):
            break
    # A name this source already holds wins over a free one, so a source never
    # ends up with two outputs (e.g. after the bare name's owner was deleted):
    # first one with a note, then one of which only the JSON is left.
    own = [stem for stem in owners
           if _is_from(owners[stem], out_dir / f"{stem}.json", source_id)
           and _may_replace(out_dir, stem, source_id, finished)]
    own.sort(key=lambda stem: not _note_text(out_dir / f"{stem}.md"))
    return (own + [stem for stem in owners if owners[stem] is None])[0]


def _note_value(value: Any) -> Any:
    """A value for the frontmatter, inert (inert_value): Templater runs "<% ... %>"
    anywhere in a note, and Dataview draws a property as Markdown. An escape in
    the YAML would be gone as soon as some tool rewrites the properties, so the
    value itself gets the zero-width spaces. The JSON keeps the true value, which
    says whose note it is (_is_from)."""
    if isinstance(value, str):
        return inert_value(value)
    if isinstance(value, dict):
        return {_note_value(k): _note_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_note_value(v) for v in value]
    return value


def _dump_yaml_frontmatter(data: dict[str, Any]) -> str:
    """Render a dict as YAML frontmatter, ordering keys per dict insertion."""
    return f"---\n{_yaml(_note_value(data))}---\n"


def _yaml(data: dict[str, Any]) -> str:
    return yaml.safe_dump(data, default_flow_style=False, allow_unicode=True, sort_keys=False)


def _json(data: dict[str, Any]) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False)


def _write(out_dir: Path, slug: str, note: str, data: dict[str, Any], assets) -> None:
    """All three files. A text that can't be written (a lone surrogate) raises
    before anything is touched."""
    note_bytes, json_bytes = note.encode("utf-8"), _json(data).encode("utf-8")
    out_dir.mkdir(parents=True, exist_ok=True)
    _replace_assets(out_dir, slug, assets)
    (out_dir / f"{slug}.md").write_bytes(note_bytes)
    (out_dir / f"{slug}.json").write_bytes(json_bytes)


def _figures_dir(out_dir: Path, slug: str) -> Path:
    return out_dir / f"{slug}.figures"


def _replace_assets(out_dir: Path, slug: str, assets) -> None:
    """Replace `<slug>.figures/` with exactly `assets` (removes stale figures
    from an earlier extraction of the same slug; no dir when there are none).
    Asset paths must live directly under that directory."""
    fig_dir = _figures_dir(out_dir, slug)
    if fig_dir.is_dir() and not fig_dir.is_symlink():
        shutil.rmtree(fig_dir)
    elif fig_dir.is_symlink() or fig_dir.exists():
        fig_dir.unlink()
    if not assets:
        return
    fig_dir.mkdir(parents=True)
    root = fig_dir.resolve()
    for a in assets:
        target = (out_dir / a.path).resolve()
        if target.parent != root:
            raise ValueError(f"asset path outside {fig_dir.name}/: {a.path!r}")
        target.write_bytes(a.data)


def write_success(out_dir: Path, slug: str, result: ExtractionResult, *,
                  finished: bool = True) -> tuple[Path, Path]:
    """Write `<slug>.md` (frontmatter + body) and `<slug>.json` (full payload).

    Returns the absolute paths of the written `.md` and `.json` files. Raises
    SlugTakenError rather than replace another source's output, a note that the
    user changed so that it isn't surely arcus's, or, with `finished=False`,
    any finished note.
    """
    m = result.metadata
    _check_owner(out_dir, slug, m.source_id, finished)
    json_payload = {
        "status": "success",
        "kind": result.kind,
        "extractor_detail": result.extractor_detail,
        "metadata": asdict(m),
        "text": final_markdown(result.text),
        "segments": [asdict(s) for s in final_segments(result.segments)],
        "extracted_at": result.extracted_at,
    }
    # The last step again: a segment or text changed in place since the result was
    # made has not been through it. On a text that has, it changes nothing. The title
    # is untrusted metadata: escaped as markdown text.
    note = _dump_yaml_frontmatter(_properties(json_payload)) + final_markdown(
        _body(escape_md_text(m.title), json_payload["text"]))
    _write(out_dir, slug, note, json_payload, result.assets)
    return (out_dir / f"{slug}.md").resolve(), (out_dir / f"{slug}.json").resolve()


def write_failure_stub(
    out_dir: Path,
    *,
    slug: str,
    source: str,
    source_id: str,
    kind: str,
    title: str | None,
    exit_code: int,
    extractor_attempted: list[str],
    error: str,
    finished: bool = True,
) -> None:
    """Write a stub `<slug>.md` (frontmatter-only) recording the failure.

    Raises SlugTakenError as write_success does."""
    _check_owner(out_dir, slug, source_id, finished)
    json_payload = {
        "status": "failed",
        "kind": kind,
        "source": source,
        "source_id": source_id,
        "slug": slug,
        "title": title,
        "exit_code": exit_code,
        "extractor_attempted": extractor_attempted,
        "error": error,
        "attempted_at": now_iso(),
    }

    # This text doesn't go through the last step, which would break the command. So the address
    # is shown only when it is plain text in inline code, with nothing before the code to end it.
    plain = source.isprintable() and not re.search(r"[`<]|\[\[|::", source)
    note = _dump_yaml_frontmatter(_properties(json_payload)) + _stub_bodies(source)[0 if plain else 1]
    _write(out_dir, slug, note, json_payload, [])


def cache_hit_exists(out_dir: Path, slug: str, source_id: str) -> Path | None:
    """Return the matched `.md` `Path` for a prior success of `source_id`, else None.

    Checks both the bare form `<slug>.md` and any disambiguated forms
    `<slug>--*.md` produced by the writer's collision handler. For each
    candidate, the file's YAML frontmatter `source_id` MUST equal the
    caller's `source_id` (_is_from) — this prevents two different sources whose titles
    slug-collide from falsely cache-hitting each other.

    Returns the resolved `Path` of the actual matched `.md` file (which may be
    a disambiguated form, NOT the bare `<slug>.md`) so callers can report the
    real on-disk path. Returns `None` when no matching success file exists.
    """
    if not out_dir.exists():
        return None
    candidates = [out_dir / f"{slug}.md", *out_dir.glob(f"{slug}--*.md")]
    for path in candidates:
        text = _note_text(path)
        if not text or not _STATUS_LINE.search(text):
            continue
        fm = _read_frontmatter(text)
        if _is_from(_note_value(fm.get("source_id")), path.with_suffix(".json"), source_id):
            return path.resolve()
    return None


def _read_frontmatter(md_text: str) -> dict[str, Any]:
    """Parse the leading YAML frontmatter block. Returns {} if absent or malformed."""
    if not md_text.startswith("---\n"):
        return {}
    end = md_text.find("\n---\n", 4)
    if end < 0:
        return {}
    block = md_text[4:end]
    try:
        loaded = yaml.safe_load(block)
    except (yaml.YAMLError, ValueError, RecursionError):       # ValueError: a date like 2026-13-45
        return {}
    return loaded if isinstance(loaded, dict) else {}
