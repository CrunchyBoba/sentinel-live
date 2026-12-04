"""Refresh which ten stocks represent each sector (data/universe.json).

Runs at the start of the daily job; does nothing unless a new calendar quarter has started
or a sector is missing. Use --force to refresh now.

Usage:  python pipeline/update_universe.py [--force]
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sentinel import universe as U  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    current = U.load()
    if not args.force and not U.due(current):
        print(f"universe is current ({current.get('quarter')}); nothing to do")
        return 0
    new, status = U.refresh(current)
    for s in new["sectors"]:
        before = set(U.members(current, s["id"])) if current else set()
        after = [m["t"] for m in s["members"]]
        change = f"  +{sorted(set(after) - before)} -{sorted(before - set(after))}" if before and before != set(after) else ""
        print(f"{s['id']:24s} {status[s['id']]:28s} {' '.join(after)}{change}")
    U.save(new)
    return 0


if __name__ == "__main__":
    sys.exit(main())
