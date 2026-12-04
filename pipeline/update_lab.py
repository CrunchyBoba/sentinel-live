"""The Lab's study models -> data/lab.json.

Trains six study models (linear regression, ARIMA, random forest, gradient boosting, LSTM,
Transformer) on every stock in data/universe.json, forecasts 2-month volatility for each,
and backtests them walk-forward over the last year. See pipeline/sentinel/lab.py.

The models are retrained once a week (Monday or later, if the file is older than 6 days);
other days this script exits early. --force retrains now.

Usage:  python pipeline/update_lab.py [--force] [--models lr,rf]
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sentinel import config as C  # noqa: E402
from sentinel import lab as L  # noqa: E402
from sentinel import models as M  # noqa: E402
from sentinel import universe as U  # noqa: E402
from sentinel.output import read_json, write_json  # noqa: E402

LAB_FILE = os.path.join(C.DATA, "lab.json")
MAX_AGE = timedelta(days=6)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--models", default=None, help="comma-separated subset, for testing")
    args = ap.parse_args()

    prev = read_json(LAB_FILE)
    if prev.get("generated") and not args.force:
        age = datetime.now(timezone.utc) - datetime.strptime(prev["generated"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        if age < MAX_AGE:
            print(f"lab.json is {age.days} days old; retrained weekly, nothing to do")
            return 0

    t0 = time.time()
    universe = U.load()
    sector_of = {m["t"]: s["id"] for s in universe["sectors"] for m in s["members"]}
    tickers = list(sector_of)
    prices, _ = M.download_prices(tickers + [C.MARKET_TICKER])
    returns = (np.log(prices / prices.shift(1)) * 100).iloc[1:]
    market = returns.pop(C.MARKET_TICKER)
    keep = [t for t in tickers if returns[t].notna().sum() >= C.MIN_HISTORY]
    print(f"lab: {len(keep)} of {len(tickers)} stocks have enough history; prices to {returns.index[-1].date()}")
    out = L.run(returns[keep], {t: sector_of[t] for t in keep}, market,
                models=args.models.split(",") if args.models else None)
    out["generated"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    out["sector_of"] = {t: sector_of[t] for t in keep}
    out["seconds"] = round(time.time() - t0)
    size = write_json(LAB_FILE, out)
    print(f"wrote {LAB_FILE} ({size / 1024:.0f} KB) in {out['seconds']}s; time by model {out['seconds_by_model']}")
    for m, s in out["backtest"]["pooled"].items():
        print(f"  {m:12s} MAE {s['mae']}  bias {s['bias']}  n {s['n']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
