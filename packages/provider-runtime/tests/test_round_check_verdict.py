"""The gate's verdict reads every failure kind pytest reports, and names them.

scripts/round_check_verdict.py turns the run's JUnit report, pytest's exit
status and its log into the one verdict line. A failure it misses is a false
PASS on the release gate, so each kind pytest can report is checked here.
"""
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "round_check_verdict.py"

SEC = '<testcase classname="tests.security.test_g" name="test_guard" time="0" />'
OK = '<testcase classname="tests.test_a" name="test_ok" time="0" />'


def verdict(tmp_path, cases, rc=0, log=""):
    junit = tmp_path / "junit.xml"
    junit.write_text('<?xml version="1.0"?><testsuites><testsuite name="pytest">'
                     + SEC + "".join(cases) + "</testsuite></testsuites>")
    (tmp_path / "log").write_text(log)
    out = subprocess.run([sys.executable, str(SCRIPT), str(junit), "abc1234", str(rc),
                          str(tmp_path / "log")], capture_output=True, text=True)
    return out.stdout.strip()


def test_all_passed(tmp_path):
    assert verdict(tmp_path, [OK]) == "PASS 2/2 @abc1234"


def test_strict_xpass_is_a_failure(tmp_path):
    # JUnit gives a strict XPASS both <failure> and <skipped>
    case = ('<testcase classname="tests.test_a" name="test_xp" time="0">'
            '<failure message="[XPASS(strict)]" /><skipped type="pytest.xfail" /></testcase>')
    v = verdict(tmp_path, [OK, case], rc=1, log="FAILED tests/test_a.py::test_xp - [XPASS(strict)]\n")
    assert v.startswith("FAIL 2/3 @abc1234: ") and "test_a::test_xp" in v


def test_failed_subtest_is_named(tmp_path):
    case = ('<testcase classname="tests.test_a" name="test_sub" time="0">'
            '<failure message="assert 1 != 1" /><failure message="contains 1 failed subtest" /></testcase>')
    log = ("SUBFAILED(i=1) tests/test_a.py::test_sub - assert 1 != 1\n"
           "FAILED tests/test_a.py::test_sub - contains 1 failed subtest\n")
    v = verdict(tmp_path, [OK, case], rc=1, log=log)
    assert v.startswith("FAIL 2/3 @abc1234: ") and "test_a::test_sub" in v


def test_collection_error_is_named(tmp_path):
    case = '<testcase classname="" name="tests.test_c" time="0"><error message="collection failure" /></testcase>'
    v = verdict(tmp_path, [OK, case], rc=2, log="ERROR tests/test_c.py\n")
    assert v.startswith("FAIL ") and "tests.test_c" in v


def test_teardown_error_is_a_failure(tmp_path):
    case = ('<testcase classname="tests.test_a" name="test_td" time="0">'
            '<error message="failed on teardown" /></testcase>')
    v = verdict(tmp_path, [OK, case], rc=1, log="ERROR tests/test_a.py::test_td - RuntimeError\n")
    assert v.startswith("FAIL 2/3 @abc1234: ") and "test_a::test_td" in v


def test_nonzero_exit_with_a_clean_report_is_a_failure(tmp_path):
    # pytest failed but the report shows nothing: never a pass; name what the log says
    # real pytest 9 summary lines, including subtest labels with spaces
    log = ("SUBFAILED[my case] (i=1) tests/test_a.py::test_sub - assert 1 == 0\n"
           "SUBFAILED[named one] tests/test_a.py::test_only - assert False\n"
           "SUBFAILED(i=2) tests/test_a.py::test_sub - boom\n"
           "ERROR tests/test_b.py::test_x - teardown\n"
           "ERROR tests/test_c.py\n"
           "FAILED tests/test_d.py::test_p[a-b] - x\n")
    v = verdict(tmp_path, [OK], rc=1, log=log)
    assert v == ("FAIL 2/2 @abc1234: pytest exit 1 with a clean report: tests/test_a.py::test_sub, "
                 "tests/test_a.py::test_only, tests/test_b.py::test_x, tests/test_c.py, "
                 "tests/test_d.py::test_p[a-b]")


def test_nonzero_exit_and_nothing_named_is_still_a_failure(tmp_path):
    v = verdict(tmp_path, [OK], rc=3, log="INTERNALERROR> boom\n")
    assert v.startswith("FAIL ") and "pytest exit 3" in v


def test_skips_are_listed_not_failed(tmp_path):
    case = '<testcase classname="tests.test_a" name="test_s" time="0"><skipped message="x" /></testcase>'
    assert verdict(tmp_path, [OK, case]) == "PASS 2/2 @abc1234 (1 skipped)"


def test_missing_report_is_a_failure(tmp_path):
    out = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path / "none.xml"), "abc1234", "0",
                          str(tmp_path / "log")], capture_output=True, text=True)
    assert out.stdout.startswith("FAIL 0/0 @abc1234: suite did not run")


def test_failures_are_named_when_security_regressions_are_missing(tmp_path):
    junit = tmp_path / "junit.xml"
    bad = '<testcase classname="tests.test_a" name="test_f" time="0"><failure message="x" /></testcase>'
    junit.write_text('<testsuites><testsuite name="pytest">' + OK + bad + "</testsuite></testsuites>")
    out = subprocess.run([sys.executable, str(SCRIPT), str(junit), "abc1234", "1", str(tmp_path / "log")],
                         capture_output=True, text=True)
    assert out.stdout.strip() == "FAIL 1/2 @abc1234: security regressions not collected; test_a::test_f"


def test_no_security_regressions_is_a_failure(tmp_path):
    junit = tmp_path / "junit.xml"
    junit.write_text('<testsuites><testsuite name="pytest">' + OK + "</testsuite></testsuites>")
    out = subprocess.run([sys.executable, str(SCRIPT), str(junit), "abc1234", "0", str(tmp_path / "log")],
                         capture_output=True, text=True)
    assert out.stdout.startswith("FAIL 1/1 @abc1234: security regressions not collected")


def test_verdict_reads_a_long_summary_line_in_linear_time(tmp_path):
    # "FAILED" and a long run of ":" made the summary pattern rescan the line
    # from every position (quadratic: minutes at 200 KB)
    junit = tmp_path / "junit.xml"
    junit.write_text('<?xml version="1.0"?><testsuites><testsuite name="pytest">'
                     + SEC + OK + "</testsuite></testsuites>")
    (tmp_path / "log").write_text("FAILED" + ":" * 200000 + "\n")
    try:
        out = subprocess.run([sys.executable, str(SCRIPT), str(junit), "abc1234", "1",
                              str(tmp_path / "log")], capture_output=True, text=True, timeout=10)
    except subprocess.TimeoutExpired:
        raise AssertionError("verdict took over 10s on a long summary line")
    assert out.stdout.startswith("FAIL")
