"""Market-wide files, built after every sector has run.

  data/market.json       the Overview and navigation: each sector's forecast, realized
                         volatility history, regime, track record and news signal; a short
                         record for every stock; and the market-wide regime (HMM on SPY).
  data/correlation.json  return correlation across every modelled stock (last 120 trading
                         days), used by the Lab and by Your holdings to combine stocks.

Usage:  python pipeline/update_market.py
"""

from __future__ import annotations

import os
import sys
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sentinel import config as C  # noqa: E402
from sentinel import models as M  # noqa: E402
from sentinel import universe as U  # noqa: E402
from sentinel.output import days, num, nums, read_json, write_json  # noqa: E402

CORR_FILE = os.path.join(C.DATA, "correlation.json")


def rms(p):
    v = [x for x in (p or []) if x is not None]
    return float(np.sqrt(np.mean(np.square(v)))) if v else None


def stats_for(entry: dict) -> dict:
    fa = entry.get("forecast_avg") or {}
    models = [v for v in (fa.get("egarch"), fa.get("timesfm_alone"), fa.get("timesfm_together")) if v is not None]
    rv = [v for v in (entry.get("realized_vol") or {}).get("values", []) if v is not None]
    recent = rv[-1] if rv else None
    avg = float(np.mean(models)) if models else None
    return {"avg": num(avg, 2), "lo": num(min(models), 2) if models else None, "hi": num(max(models), 2) if models else None,
            "recent": num(recent, 2), "change": num(avg - recent, 2) if avg is not None and recent is not None else None,
            "egarch": fa.get("egarch"), "timesfm": fa.get("timesfm_alone"), "timesfm_sector": fa.get("timesfm_together")}


def mean_path(entry: dict) -> list:
    ps = [entry.get(k) for k in ("egarch_path", "timesfm_alone_path", "timesfm_together_path") if entry.get(k)]
    if not ps:
        return []
    n = min(len(p) for p in ps)
    return nums([np.nanmean([p[i] for p in ps if p[i] is not None]) for i in range(n)], 2)


def main() -> int:
    t0 = time.time()
    universe = U.load()
    sectors, stocks, returns = [], {}, {}
    generated, through = [], []
    for s in universe["sectors"]:
        d = read_json(C.sector_file(s["id"]))
        if not d:
            print(f"[{s['id']}] no sector file yet; left out", file=sys.stderr)
            continue
        news = read_json(os.path.join(C.DATA, "news", f"{s['id']}.json"))
        generated.append(d.get("generated", ""))
        through.append(d.get("data_through", ""))
        idx = d.get("index", {})
        rv = idx.get("realized_vol", {})
        tr = (d.get("track", {}).get("index", {}).get("egarch", {}) or {}).get("all", {}).get("day")
        sec_track = (d.get("track", {}).get("sector", {}).get("egarch", {}) or {})
        names = {m["t"]: m.get("name") for m in s["members"]}
        members = []
        for t in d.get("tickers", []):
            e = d["stocks"][t]
            info = e.get("info") or {}
            close = [v for v in (e.get("price") or {}).get("close", []) if v is not None]
            sig = ((news.get("tickers") or {}).get(t) or {}).get("signal") or {}
            rec = {"t": t, "sector": s["id"], "name": info.get("shortName") or names.get(t) or t,
                   "price": close[-1] if close else None,
                   "chg1y": num((close[-1] / close[0] - 1) * 100, 2) if len(close) > 1 else None,
                   "share": (d.get("portfolio", {}).get("sector_share_latest") or {}).get(t),
                   "news_tone": sig.get("tone"), "news_pressure": sig.get("pressure"), "news_n": sig.get("n"),
                   **stats_for(e)}
            members.append(rec)
            stocks[t] = rec
            pr = d.get("portfolio", {})
            if t in (pr.get("returns") or {}):
                returns[t] = pd.Series(pr["returns"][t], index=pd.to_datetime(pr["returns_dates"]))
        reg = d.get("regimes", {}).get("current") or {}
        sectors.append({
            "id": s["id"], "name": s["name"], "short": s["short"], "etf": s.get("etf"), "source": s.get("source"),
            "tickers": d.get("tickers", []), "not_modelled": d.get("not_modelled", []),
            **stats_for(idx),
            "realized": {"dates": rv.get("dates", []), "values": rv.get("values", [])},
            "forecast_path": mean_path(idx),
            "regime": reg, "regime_now": max(reg, key=reg.get) if reg else None,
            "track_day": tr, "track_since": (sec_track.get("since") or {}).get("day"),
            "news": news.get("signal"),
            "top": max(members, key=lambda m: m["avg"] or 0)["t"] if members else None,
            "generated": d.get("generated"), "data_through": d.get("data_through"),
        })

    # ---- market regime: HMM on the S&P 500 (SPY) ----
    market = {}
    try:
        px, _ = M.download_prices([C.MARKET_TICKER])
        r = (np.log(px[C.MARKET_TICKER] / px[C.MARKET_TICKER].shift(1)) * 100).dropna()
        hmm, order = M.fit_hmm(r)
        idx, probs, _labels, trans = M.get_regimes(hmm, order, r)
        p_tail = pd.DataFrame(probs, index=idx, columns=C.REGIMES).tail(C.N_HIST)
        market = {"ticker": C.MARKET_TICKER, "dates": days(p_tail.index), **{k: nums(p_tail[k].values, 3) for k in C.REGIMES},
                  "current": {k: num(v, 3) for k, v in zip(C.REGIMES, probs[-1])}}
    except Exception as exc:
        prev = read_json(C.MARKET_FILE)
        market = prev.get("market_regime", {})
        print(f"market regime unavailable, kept previous: {type(exc).__name__}: {exc}", file=sys.stderr)

    write_json(C.MARKET_FILE, {
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "data_through": max(through) if through else None,
        "horizon_days": C.HORIZON, "horizon_label": "next ~2 months",
        "universe": {"refreshed": universe.get("refreshed"), "quarter": universe.get("quarter")},
        "market_regime": market,
        "sectors": sectors,
        "stocks": stocks,
    })

    # ---- cross-sector correlation for combining any stocks ----
    if returns:
        df = pd.DataFrame(returns).sort_index().tail(C.PCA_WINDOW)
        corr = df.corr(min_periods=60)
        tick = list(corr.columns)
        write_json(CORR_FILE, {"window_days": C.PCA_WINDOW, "through": days(df.index[-1:])[0], "tickers": tick,
                               "matrix": [nums(corr[t].reindex(tick).values, 3) for t in tick]})
    print(f"wrote market.json ({len(sectors)} sectors, {len(stocks)} stocks) and correlation.json in {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
