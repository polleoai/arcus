"""One verdict line for scripts/round-check.sh.

usage: round_check_verdict.py <junit.xml> <sha> <pytest exit status> <pytest log>
"""
import sys
import xml.etree.ElementTree as ET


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
        if "security" in (c.get("classname") or ""):
            sec += 1
        kids = {k.tag for k in c}
        if "skipped" in kids:
            skipped += 1
            continue
        ran += 1
        if kids & {"failure", "error"}:
            bad.append(f"{c.get('classname', '').split('.')[-1]}::{c.get('name')}")
    if total == 0:
        return f"FAIL 0/0 {at}: no tests collected"
    if sec == 0:
        return f"FAIL {ran - len(bad)}/{ran} {at}: security regressions not collected"
    if bad:
        return f"FAIL {ran - len(bad)}/{ran} {at}: " + ", ".join(bad[:5]) + (" ..." if len(bad) > 5 else "")
    return f"PASS {ran}/{ran} {at}" + (f" ({skipped} skipped)" if skipped else "")


if __name__ == "__main__":
    print(main(*sys.argv[1:5]))
