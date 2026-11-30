"""#3: sheet names and slide numbers follow the workbook's / deck's declared
order through its relationships, not the part file names.

A workbook lists its sheets in xl/workbook.xml, each pointing (r:id) through
xl/_rels/workbook.xml.rels at its part; a deck lists its slides in
ppt/presentation.xml the same way. Editors that reorder, delete or insert
sheets and slides leave part names (sheet1.xml, slide1.xml, ...) out of that
order. The stdlib fallback must label each sheet and number each slide by the
declared order, as openpyxl and python-pptx do; without relationships it keeps
the positional pairing.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from arcus.provider_runtime.providers._shared import file_extract

R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
SML = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
PML = "http://schemas.openxmlformats.org/presentationml/2006/main"
DML = "http://schemas.openxmlformats.org/drawingml/2006/main"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
OD = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"

# Declared order (name, part file): the parts are NOT in name order.
SHEETS = [("Summary", "sheet3.xml"), ("Data", "sheet1.xml"), ("Notes", "sheet2.xml")]
SLIDES = ["slide3.xml", "slide1.xml", "slide2.xml"]


def _rels(rels):
    body = "".join(f'<Relationship Id="{i}" Type="{t}" Target="{tg}"/>' for i, t, tg in rels)
    return f'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="{PKG}">{body}</Relationships>'


def _sheet_xml(text):
    return (f'<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="{SML}"><sheetData>'
            f'<row r="1"><c r="A1" t="inlineStr"><is><t>{text}</t></is></c></row>'
            "</sheetData></worksheet>")


def write_xlsx(path: Path, sheets=SHEETS, absolute=False, rels=True, chart_first=False) -> None:
    ws_type = R + "/worksheet"
    decl = list(sheets)
    with zipfile.ZipFile(path, "w") as zf:
        overrides = "".join(
            f'<Override PartName="/xl/worksheets/{part}" ContentType='
            '"application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            for _, part in decl)
        zf.writestr("[Content_Types].xml",
                    f'<?xml version="1.0" encoding="UTF-8"?><Types xmlns="{CT}">'
                    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                    '<Default Extension="xml" ContentType="application/xml"/>'
                    '<Override PartName="/xl/workbook.xml" ContentType='
                    '"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                    f"{overrides}</Types>")
        zf.writestr("_rels/.rels", _rels([("rId1", OD, "xl/workbook.xml")]))
        entries = [(f"rId{i}", name, part) for i, (name, part) in enumerate(decl, start=1)]
        sheets_xml = "".join(f'<sheet name="{n}" sheetId="{k}" r:id="{rid}"/>'
                             for k, (rid, n, _) in enumerate(entries, start=1))
        if chart_first:
            sheets_xml = '<sheet name="Chart" sheetId="9" r:id="rId9"/>' + sheets_xml
        zf.writestr("xl/workbook.xml",
                    f'<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="{SML}" xmlns:r="{R}">'
                    f"<sheets>{sheets_xml}</sheets></workbook>")
        if rels:
            rel_rows = [(rid, ws_type, ("/xl/worksheets/" if absolute else "worksheets/") + part)
                        for rid, _, part in entries]
            if chart_first:
                rel_rows.append(("rId9", R + "/chartsheet", "chartsheets/sheet1.xml"))
            rel_rows.append(("rId99", R + "/styles", "styles.xml"))
            zf.writestr("xl/_rels/workbook.xml.rels", _rels(rel_rows))
        for name, part in decl:
            zf.writestr(f"xl/worksheets/{part}", _sheet_xml(f"{name.upper()}-TEXT"))
        if chart_first:
            zf.writestr("xl/chartsheets/sheet1.xml",
                        f'<?xml version="1.0" encoding="UTF-8"?><chartsheet xmlns="{SML}"/>')


def write_pptx(path: Path, slides=SLIDES, rels=True) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("_rels/.rels", _rels([("rId1", OD, "ppt/presentation.xml")]))
        ids = "".join(f'<p:sldId id="{255 + i}" r:id="rId{i}"/>' for i in range(1, len(slides) + 1))
        zf.writestr("ppt/presentation.xml",
                    f'<?xml version="1.0" encoding="UTF-8"?><p:presentation xmlns:p="{PML}" xmlns:r="{R}">'
                    f"<p:sldIdLst>{ids}</p:sldIdLst></p:presentation>")
        if rels:
            zf.writestr("ppt/_rels/presentation.xml.rels",
                        _rels([(f"rId{i}", R + "/slide", f"slides/{s}") for i, s in enumerate(slides, start=1)]))
        for s in slides:
            zf.writestr(f"ppt/slides/{s}",
                        f'<?xml version="1.0" encoding="UTF-8"?><p:sld xmlns:p="{PML}" xmlns:a="{DML}">'
                        f"<a:t>PART-{s[:-4].upper()}</a:t></p:sld>")


WANT_SHEETS = [{"sheet": n, "text": f"{n.upper()}-TEXT"} for n, _ in SHEETS]
WANT_SLIDES = [{"slide": i, "text": f"PART-{s[:-4].upper()}"} for i, s in enumerate(SLIDES, start=1)]


@pytest.mark.parametrize("absolute", [False, True])
def test_xlsx_units_follow_the_workbook_relationships(tmp_path, absolute):
    f = tmp_path / "book.xlsx"
    write_xlsx(f, absolute=absolute)
    assert file_extract._xlsx_units(str(f)) == WANT_SHEETS


def test_xlsx_units_skip_a_chartsheet(tmp_path):
    f = tmp_path / "book.xlsx"
    write_xlsx(f, chart_first=True)
    assert file_extract._xlsx_units(str(f)) == WANT_SHEETS


def test_zipfile_tier_text_follows_the_declared_sheet_order(tmp_path, monkeypatch):
    f = tmp_path / "book.xlsx"
    write_xlsx(f)
    monkeypatch.setattr(file_extract, "_xlsx_via_openpyxl", lambda p: ("", []))
    monkeypatch.setattr(file_extract, "_pandoc_to_markdown", lambda *a, **k: "")
    out = file_extract._extract_xlsx(str(f))
    assert out["tier"] == "zipfile"
    assert out["units"] == WANT_SHEETS
    text = out["text"]
    assert text.index("SUMMARY-TEXT") < text.index("DATA-TEXT") < text.index("NOTES-TEXT"), text


def test_pptx_units_follow_the_presentation_relationships(tmp_path):
    f = tmp_path / "deck.pptx"
    write_pptx(f)
    assert file_extract._pptx_units(str(f)) == WANT_SLIDES


def test_zipfile_tier_text_follows_the_declared_slide_order(tmp_path, monkeypatch):
    f = tmp_path / "deck.pptx"
    write_pptx(f)
    monkeypatch.setattr(file_extract, "_pptx_via_python_pptx", lambda p: ("", []))
    monkeypatch.setattr(file_extract, "_pandoc_to_markdown", lambda *a, **k: "")
    out = file_extract._extract_pptx(str(f))
    assert out["tier"] == "zipfile"
    assert out["units"] == WANT_SLIDES
    text = out["text"]
    assert text.index("PART-SLIDE3") < text.index("PART-SLIDE1") < text.index("PART-SLIDE2"), text


# Guards: no relationships part, or one that doesn't resolve every sheet/slide,
# keeps the positional pairing (the parts in numeric order).


def test_xlsx_without_relationships_keeps_positional_labels(tmp_path):
    f = tmp_path / "book.xlsx"
    write_xlsx(f, rels=False)
    by_part = sorted(SHEETS, key=lambda s: s[1])
    assert [u["text"] for u in file_extract._xlsx_units(str(f))] == [f"{n.upper()}-TEXT" for n, _ in by_part]


def test_pptx_without_relationships_keeps_file_order(tmp_path):
    f = tmp_path / "deck.pptx"
    write_pptx(f, rels=False)
    assert [u["text"] for u in file_extract._pptx_units(str(f))] == ["PART-SLIDE1", "PART-SLIDE2", "PART-SLIDE3"]


def test_repeated_references_fall_back_to_reading_each_part_once(tmp_path, monkeypatch):
    # A list naming one part many times must not make it read that part many
    # times: a repeat marks the list unusable, and the parts are paired by
    # position, each read once.
    f = tmp_path / "book.xlsx"
    with zipfile.ZipFile(f, "w") as zf:
        zf.writestr("xl/workbook.xml",
                    f'<?xml version="1.0"?><workbook xmlns="{SML}" xmlns:r="{R}"><sheets>'
                    + '<sheet name="A" sheetId="1" r:id="rId1"/>' * 500 + "</sheets></workbook>")
        zf.writestr("xl/_rels/workbook.xml.rels", _rels([("rId1", R + "/worksheet", "worksheets/sheet1.xml")]))
        zf.writestr("xl/worksheets/sheet1.xml", _sheet_xml("ONLY-TEXT"))
    d = tmp_path / "deck.pptx"
    with zipfile.ZipFile(d, "w") as zf:
        zf.writestr("ppt/presentation.xml",
                    f'<?xml version="1.0"?><p:presentation xmlns:p="{PML}" xmlns:r="{R}"><p:sldIdLst>'
                    + '<p:sldId id="256" r:id="rId1"/>' * 500 + "</p:sldIdLst></p:presentation>")
        zf.writestr("ppt/_rels/presentation.xml.rels", _rels([("rId1", R + "/slide", "slides/slide1.xml")]))
        zf.writestr("ppt/slides/slide1.xml",
                    f'<?xml version="1.0"?><p:sld xmlns:p="{PML}" xmlns:a="{DML}"><a:t>ONE</a:t></p:sld>')
    reads = []
    real = file_extract._zip_text_from
    monkeypatch.setattr(file_extract, "_zip_text_from",
                        lambda p, entries, tag: reads.extend(entries) or real(p, entries, tag))
    assert file_extract._xlsx_units(str(f)) == [{"sheet": "A", "text": "ONLY-TEXT"}]
    assert file_extract._pptx_units(str(d)) == [{"slide": 1, "text": "ONE"}]
    assert len(reads) == 2, reads


# Parity: the structured tier reads the same file the same way.


def test_openpyxl_agrees_with_the_stdlib_labels(tmp_path):
    pytest.importorskip("openpyxl")
    f = tmp_path / "book.xlsx"
    write_xlsx(f)
    from openpyxl import load_workbook
    wb = load_workbook(str(f), read_only=True)
    assert [ws.title for ws in wb.worksheets] == [n for n, _ in SHEETS]
    got = {ws.title: str(next(ws.iter_rows(values_only=True))[0]) for ws in wb.worksheets}
    assert got == {u["sheet"]: u["text"] for u in file_extract._xlsx_units(str(f))}
