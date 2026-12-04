"""Fail if any file under data/ is not valid browser JSON (no NaN / Infinity) or a log is malformed.

Runs last in the daily workflow, before anything is committed.
Usage:  python pipeline/check_data.py
"""

from __future__ import annotations

import csv
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sentinel import config as C  # noqa: E402


def _reject(token):
    raise ValueError(f"non-JSON number {token}")


def main() -> int:
    bad = []
    files = sorted(glob.glob(os.path.join(C.DATA, "**", "*.json"), recursive=True))
    for f in files:
        try:
            with open(f) as fh:
                json.load(fh, parse_constant=_reject)
        except Exception as exc:
            bad.append(f"{os.path.relpath(f, C.ROOT)}: {exc}")
    logs = sorted(glob.glob(os.path.join(C.LOG_DIR, "*.csv")))
    for f in logs:
        with open(f, newline="") as fh:
            head = next(csv.reader(fh), [])
        if head != C.LOG_COLS:
            bad.append(f"{os.path.relpath(f, C.ROOT)}: header {head} != {C.LOG_COLS}")
    for b in bad:
        print("BAD", b, file=sys.stderr)
    print(f"checked {len(files)} JSON files and {len(logs)} logs: {'OK' if not bad else f'{len(bad)} problems'}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
