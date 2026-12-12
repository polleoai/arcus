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


# The other X-only patterns (ReDoS audit F7): bounded by a post's length, but a
# long X Article or a crafted syndication record made each rescan its run.
@pytest.mark.parametrize("call", [
    # tweet timestamp footer: the day's digits and the year's overlapped
    "fp._strip_engagement_metrics('Post\\n1:1 AM · Jan ' + '1' * 300000 + 'x\\n')",
    # trailing ellipsis after a URL: every "http://" rescanned the rest
    "fp._reconstruct_broken_urls('http://' * 300000)",
    # spaces before a newline in a syndication post: every space rescanned the run
    "x_syndication.parse({'text': 'a' + ' ' * 300000 + 'b'}, '1')",
])
def test_x_post_patterns_are_linear(call):
    code = textwrap.dedent(f"""
        from arcus.provider_runtime.providers.html import _athena_fetch_page as fp
        from arcus.provider_runtime.providers.html import x_syndication
        {call}
    """)
    try:
        subprocess.run([sys.executable, "-c", code], check=True, timeout=LIMIT)
    except subprocess.TimeoutExpired:
        pytest.fail(f"{call[:60]}... took over {LIMIT}s")


@pytest.mark.parametrize("line, dropped", [
    ("7:50 AM · Apr 11, 2026", True),
    ("7:50 AM · Apr 11 2026", True),
    ("7:50 AM · Apr 11", True),
    ("7:50AM·Apr 112026", True),
    ("7:50 AM · Apr 11, 2026 x", False),
    ("7:50 AM · Apr", False),
])
def test_timestamp_footer_still_dropped(line, dropped):
    out = fp._strip_engagement_metrics(f"Post body\n{line}\nMore")
    assert (line not in out) is dropped


@pytest.mark.parametrize("text, want", [
    ("see https://x.org/a…", "see https://x.org/a"),
    ("see https://x.org/a…b… and http://y.org…", "see https://x.org/a…b and http://y.org"),
    ("bare http://… stays", "bare http://… stays"),
    ("https://x.org/ahttp://y…", "https://x.org/ahttp://y"),
])
def test_url_ellipsis_still_dropped(text, want):
    assert fp._reconstruct_broken_urls(text) == want


def test_syndication_trailing_spaces_still_dropped():
    from arcus.provider_runtime.providers.html import x_syndication
    out = x_syndication.parse({"text": "line one  \t\nline two \nthree"}, "1")
    assert out["text"] == "line one\nline two\nthree"
