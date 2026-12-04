"""Daily news run: recent, important news for every stock -> data/news/<sector>.json.

For each stock: fetch Yahoo Finance and Google News headlines (and SEC 8-K filings when
SEC_CONTACT is set), keep the ones about the company that fall in an importance category,
merge them with earlier days' items, and compute the tone / pressure signal. The signal is
appended to a short daily history. Sources that fail are recorded and earlier items kept.

Usage:  python pipeline/update_news.py --all | --sector technology
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sentinel import config as C  # noqa: E402
from sentinel import news as N  # noqa: E402
from sentinel import universe as U  # noqa: E402
from sentinel.output import read_json, write_json  # noqa: E402

NEWS_DIR = os.path.join(C.DATA, "news")


def news_file(sector_id: str) -> str:
    return os.path.join(NEWS_DIR, f"{sector_id}.json")


def run_sector(sector_id: str, universe: dict) -> dict:
    t0 = time.time()
    now = datetime.now(timezone.utc)
    sector = next(s for s in universe["sectors"] if s["id"] == sector_id)
    prev = read_json(news_file(sector_id))
    models = read_json(C.sector_file(sector_id))
    use_sec = N.sec_contact() is not None
    out = {"generated": now.strftime("%Y-%m-%d %H:%M"), "sector": sector_id, "tickers": {},
           "sources": {"yahoo": 0, "google": 0, "sec": 0 if use_sec else None}, "errors": []}
    tones, pressures = [], []
    for m in sector["members"]:
        t = m["t"]
        info = (models.get("stocks", {}).get(t) or {}).get("info") or {}
        names = N.name_variants(info, m.get("name"))
        fresh = []
        for src, fn in (("yahoo", lambda: N.from_yahoo(t)), ("google", lambda: N.from_google(names[-1] if names else t)),
                        ("sec", lambda: N.from_sec(t))):
            if src == "sec" and not use_sec:
                continue
            try:
                got = fn()
                out["sources"][src] += len(got)
                fresh += got
            except Exception as exc:
                out["errors"].append(f"{t} {src}: {type(exc).__name__} {getattr(exc, 'code', '')}".strip())
            time.sleep(0.25)              # be gentle with free sources
        kept = [x for x in (N.enrich(it, t, names) for it in fresh) if x]
        old = (prev.get("tickers", {}).get(t) or {})
        items = N.merge(old.get("items", []), kept, now)
        sig = N.signal(items, now)
        hist = [h for h in old.get("history", []) if h.get("d") != now.strftime("%Y-%m-%d")]
        hist.append({"d": now.strftime("%Y-%m-%d"), "tone": sig["tone"], "pressure": sig["pressure"], "n": sig["n"]})
        out["tickers"][t] = {"items": items, "signal": sig, "history": hist[-N.HISTORY_DAYS:]}
        if sig["tone"] is not None:
            tones.append(sig["tone"])
        pressures.append(sig["pressure"])
    out["signal"] = {"tone": round(sum(tones) / len(tones), 3) if tones else None,
                     "pressure": round(sum(pressures) / len(pressures), 3) if pressures else None}
    out["seconds"] = round(time.time() - t0)
    write_json(news_file(sector_id), out)
    n = sum(len(v["items"]) for v in out["tickers"].values())
    print(f"[{sector_id}] {n} news items kept; sources {out['sources']}; {len(out['errors'])} errors; {out['seconds']}s")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--sector", choices=C.SECTOR_IDS)
    g.add_argument("--all", action="store_true")
    args = ap.parse_args()
    universe = U.load()
    if N.sec_contact() is None:
        print("SEC_CONTACT is not set: SEC filings skipped (news from Yahoo Finance and Google News only)")
    for sid in (C.SECTOR_IDS if args.all else [args.sector]):
        try:
            run_sector(sid, universe)
        except Exception as exc:
            print(f"[{sid}] FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
