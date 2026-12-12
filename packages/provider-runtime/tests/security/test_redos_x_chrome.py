"""The X page-chrome cut runs in linear time on hostile page text.

The X fallback reads the whole page body (inner_text), so its length is not
capped by a post: "Privacy Policy" followed by a run of newlines, or a run of
blank lines before "Sign up with Apple", made those markers rescan the run
quadratically (gauntlet's ReDoS generator).
"""
import subprocess
import sys
import textwrap

import pytest

from arcus.provider_runtime.providers.html import _athena_fetch_page as fp

LIMIT = 10


@pytest.mark.parametrize("hostile", [
    "'Privacy Policy' + '\\n' * 300000",
    "'Privacy Policy' + ' \\n' * 150000",
    "'\\n' * 300000",
])
def test_x_chrome_cut_is_linear(hostile):
    code = textwrap.dedent(f"""
        from arcus.provider_runtime.providers.html import _athena_fetch_page as fp
        fp._x_chrome_cut('Post text ' * 10 + {hostile} + 'x')
    """)
    try:
        subprocess.run([sys.executable, "-c", code], check=True, timeout=LIMIT)
    except subprocess.TimeoutExpired:
        pytest.fail(f"x chrome cut on {hostile} took over {LIMIT}s")


@pytest.mark.parametrize("text, kept", [
    ("The post.\nPrivacy Policy\n|\nCookie", "The post."),
    ("The post.\nPrivacy Policy \r\n\n  | more", "The post."),
    ("The post.\nPrivacy Policy is great", None),  # no "|" after: not chrome
    ("The post.\n\n\n  Sign up with Apple\nmore", "The post."),
    ("The post. Sign up with Apple inline", None),  # not at a line start
    ("The post.\nRead 12 replies\nx", "The post."),
])
def test_x_chrome_cut_positions(text, kept):
    out = fp._x_chrome_cut(text)
    assert out == (kept if kept is not None else text)
