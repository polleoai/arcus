"""HTML table rows -> a GFM pipe table (#30), as html2md.mjs's renderTable does.

Used by the paths that read a web table without html2md: the plain-text
fallback (cells read from the rendered DOM) and reveal.js slide decks. Each cell
is {"text": already-escaped markdown, "colspan": int, "rowspan": int}. A
colspan/rowspan leaves blank cells; pipes are escaped and line breaks become
spaces; the first row is the header. Returns None for a layout table (fewer
than two columns, no row with two cells of text, or wider than MAX_COLS): the caller then writes the cells as
text blocks. Returns "" when no cell has text.
"""

from __future__ import annotations

import re

MAX_COLS = 100
MAX_SPAN = 64


def span(value, cap: int = MAX_SPAN) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return 1
    return min(n, cap) if n >= 1 else 1


def cell_line(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().replace("|", "\\|")


def rows_to_gfm(rows: list[list[dict]]) -> str | None:
    rows = [r for r in rows if r]
    grid: list[list[str]] = []
    pending: dict[int, int] = {}
    for r, cells in enumerate(rows):
        line: dict[int, str] = {c: "" for c, n in pending.items() if n > 0}
        c = 0
        for cell in cells:
            while c in line:
                c += 1
            cs = span(cell.get("colspan"))
            if c + cs > MAX_COLS:
                return None
            rs = min(span(cell.get("rowspan"), 1 << 30), len(rows) - r)
            for k in range(cs):
                line[c + k] = cell_line(cell.get("text", "")) if k == 0 else ""
                if rs > 1:
                    pending[c + k] = rs
            c += cs
        for k in list(pending):
            pending[k] -= 1
            if pending[k] <= 0:
                del pending[k]
        width = max(line, default=-1) + 1
        grid.append([line.get(k, "") for k in range(width)])
    while grid and not any(grid[-1]):
        grid.pop()
    ncols = max((len(l) for l in grid), default=0)
    while ncols > 0 and all(len(l) < ncols or not l[ncols - 1] for l in grid):
        ncols -= 1
    if not grid or ncols == 0:
        return ""
    # One column, or no row with two cells of text (an icon beside a notice): layout.
    if ncols < 2 or not any(sum(1 for c in l if c) > 1 for l in grid):
        return None

    def row(l: list[str]) -> str:
        return "| " + " | ".join(l[k] if k < len(l) else "" for k in range(ncols)) + " |"

    return "\n".join([row(grid[0]), "| " + " | ".join(["---"] * ncols) + " |", *map(row, grid[1:])])


def table_blocks(rows: list[list[dict]], before: list[str] | None = None) -> str:
    """Markdown for a table: caption/stray text, then the GFM table, or the
    cells as text blocks when it is a layout table."""
    head = [b for b in (before or []) if b and b.strip()]
    gfm = rows_to_gfm(rows)
    if gfm is None:
        body = [c.get("block", c.get("text", "")).strip() for r in rows for c in r]
        return "\n\n".join(head + [b for b in body if b])
    return "\n\n".join(head + ([gfm] if gfm else []))
