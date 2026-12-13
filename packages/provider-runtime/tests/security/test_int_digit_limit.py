"""Digits read from captured content never abort a capture through int().

Python's int() raises ValueError on a decimal string over 4300 digits, and on
digits it cannot read as decimal ("²" passes str.isdigit()). Each place that
reads a number out of a file, a page or a request is bounded or guarded.
"""
from arcus.provider_runtime import url_guard
from arcus.provider_runtime.providers._shared import file_extract
from arcus.provider_runtime.providers.html import _athena_fetch_page as fp
from arcus.provider_runtime.providers.image import image

HUGE = "1" * 5000


def _docx_with_heading_style(tmp_path, style_name):
    from docx import Document
    from docx.enum.style import WD_STYLE_TYPE
    doc = Document()
    doc.styles.add_style(style_name, WD_STYLE_TYPE.PARAGRAPH)
    doc.add_paragraph("Crafted heading", style=style_name)
    doc.add_paragraph("Body text")
    path = tmp_path / "crafted.docx"
    doc.save(str(path))
    return str(path)


def test_docx_heading_style_with_a_huge_number_does_not_abort(tmp_path):
    out = file_extract._docx_via_python_docx(_docx_with_heading_style(tmp_path, "Heading " + HUGE))
    assert "###### Crafted heading" in out and "Body text" in out


def test_docx_heading_style_with_a_superscript_digit_does_not_abort(tmp_path):
    out = file_extract._docx_via_python_docx(_docx_with_heading_style(tmp_path, "Heading²"))
    assert "# Crafted heading" in out and "Body text" in out


def test_docx_heading_levels_unchanged(tmp_path):
    out = file_extract._docx_via_python_docx(_docx_with_heading_style(tmp_path, "Heading 12"))
    assert "###### Crafted heading" in out


def test_table_token_with_a_huge_index_does_not_abort():
    md = "before \ue010abc-" + HUGE + "\ue011 after"
    out = fp._put_tables(md, [{"rows": [[{"text": "x"}]]}], "abc")
    assert "before" in out and "after" in out


def test_request_content_length_needs_ascii_digits_and_a_bound():
    assert url_guard._request_body_length(["Content-Length: 12"]) == 12
    assert url_guard._request_body_length(["Content-Length: ²"]) is None
    assert url_guard._request_body_length(["Content-Length: " + HUGE]) is None


def test_connect_port_needs_ascii_digits_and_a_bound():
    assert url_guard._parse_connect_target("example.com:443") == ("example.com", 443)
    assert url_guard._parse_connect_target("example.com:²") is None
    assert url_guard._parse_connect_target("example.com:" + HUGE) is None


def test_image_table_colspan_that_is_not_a_number_does_not_abort():
    p = image._TableHTMLParser()
    p.feed('<table><tr><td colspan="' + HUGE + '">a</td><td colspan="x">b</td></tr></table>')
    assert [t for t, _ in p.rows[0]] == ["a", "b"]
