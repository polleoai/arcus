"""One verdict line for scripts/round-check.sh.

usage: round_check_verdict.py <junit.xml> <sha> <pytest exit status> <pytest log>

PASS only when pytest exited 0 and the JUnit report has no failing test case.
Every failure kind counts: failed and errored tests (setup, teardown,
collection), failed subtests, and strict XPASS (which JUnit marks both
<failure> and <skipped>). A failing verdict names the failing tests; when the
report names none but pytest still failed, it names what the log's summary
lines say.
"""
import re
import sys
import xml.etree.ElementTree as ET

# "FAILED <id> - msg", "ERROR <path>", "SUBFAILED[label] (k=v) <id> - msg": the id is the
# first word naming a .py file. (?<!\S): the id is tried from a word's start only
# (from every position, a long word was rescanned to its end each time: quadratic)
SUMMARY = re.compile(r"^(?:FAILED|ERROR|SUBFAILED|XPASS)\b[^\n]*?(?<!\S)(\S+\.py(?:::\S+)?)", re.M)


def names(bad):
    return ", ".join(bad[:5]) + (" ..." if len(bad) > 5 else "")


def main(junit, sha, rc, log):
    at = f"@{sha}"
    try:
        root = ET.parse(junit).getroot()
    except Exception as e:
        return f"FAIL 0/0 {at}: suite did not run ({type(e).__name__})"
    total = ran = skipped = sec = 0
    bad = []
    for c in root.iter("testcase"):
        total += 1
        cls = c.get("classname") or ""
        if "security" in cls:
            sec += 1
        kids = {k.tag for k in c}
        if kids & {"failure", "error"}:
            ran += 1
            name = c.get("name") or "?"
            bad.append(f"{cls.split('.')[-1]}::{name}" if cls else name)
        elif "skipped" in kids:
            skipped += 1
        else:
            ran += 1
    if total == 0:
        return f"FAIL 0/0 {at}: no tests collected"
    if sec == 0:
        return (f"FAIL {ran - len(bad)}/{ran} {at}: security regressions not collected"
                + (f"; {names(bad)}" if bad else ""))
    if bad:
        return f"FAIL {ran - len(bad)}/{ran} {at}: " + names(bad)
    if rc != "0":
        try:
            text = open(log, encoding="utf-8", errors="replace").read()
        except OSError:
            text = ""
        seen = list(dict.fromkeys(SUMMARY.findall(text)))
        why = names(seen) if seen else "no failing test named; see the log"
        return f"FAIL {ran}/{ran} {at}: pytest exit {rc} with a clean report: {why}"
    return f"PASS {ran}/{ran} {at}" + (f" ({skipped} skipped)" if skipped else "")


if __name__ == "__main__":
    print(main(*sys.argv[1:5]))
