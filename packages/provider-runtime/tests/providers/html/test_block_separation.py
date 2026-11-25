"""#26: a block after a list or a quote starts its own paragraph.

Without a blank line, a paragraph right after a list item or a quote line is
a lazy continuation line: it joins the item or the quote.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from arcus.provider_runtime.providers.html import _athena_fetch_page as fp

HTML2MD = Path(fp.__file__).with_name("html2md.mjs")
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="html2md needs node")


def _md(body: str) -> str:
    r = subprocess.run(["node", str(HTML2MD), "--base-url", "https://ok.test/p"],
                       input=f"<html><body><article>{body}</article></body></html>",
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


@pytest.mark.parametrize("body, want", [
    ("<ul><li>a</li></ul><p>after</p>", "- a\n\nafter"),
    ("<ol><li>a</li></ol><p>after</p>", "- a\n\nafter"),
    ("<ul><li>a</li></ul><div>after</div>", "- a\n\nafter"),
    ("<ul><li>a</li></ul>after", "- a\n\nafter"),
    ("<p>x</p><ul><li>a</li><li>b</li></ul><p>y</p>", "x\n\n- a\n- b\n\ny"),
    ("before<ul><li>a</li></ul>", "before\n\n- a"),
    ("<blockquote>q</blockquote><p>after</p>", "> q\n\nafter"),
    ("<blockquote>q</blockquote>after", "> q\n\nafter"),
    ("before<blockquote>q</blockquote>", "before\n\n> q"),
])
def test_block_after_list_or_quote_is_its_own_paragraph(body, want):
    assert _md(body) == want
