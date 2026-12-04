"""Daily model run for one sector: prices -> forecasts -> data/sectors/<id>.json, plus its track record.

Steps
  1. Download prices for the sector's ten stocks (members come from data/universe.json).
  2. Forecast the next 42 trading days with EGARCH and TimesFM (alone / with the sector) for
     every stock and for the sector's own equal-weight series; fit HMM regimes and PCA.
  3. Append today's forecasts to data/logs/<id>.csv (append-only; written before outcomes exist).
  4. Rebuild, walk-forward, any of the last BACKFILL_DAYS trading days missing for a stock
     (a new sector, or a stock that just joined), logged as "reconstructed".
  5. Score every logged forecast whose outcome is now known.

Usage:  python pipeline/update_sector.py --sector airlines [--backfill 126] [--no-timesfm] [--force]
        python pipeline/update_sector.py --all  (every sector in turn, sharing one TimesFM load)
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sentinel import config as C  # noqa: E402
from sentinel import models as M  # noqa: E402
from sentinel import track as T  # noqa: E402
from sentinel import universe as U  # noqa: E402
from sentinel.output import days, num, nums, read_json, write_json  # noqa: E402

LEGACY_FILE = os.path.join(C.DATA, "sentinel_data.json")   # read by the pre-sector site; removed with it


def company_info(t: str, prev: dict) -> dict:
    """Company facts change slowly: refresh weekly, otherwise keep last week's."""
    old = prev.get("info") or {}
    at = prev.get("info_at")
    fresh = at and datetime.now(timezone.utc) - datetime.fromisoformat(at.replace("Z", "+00:00")) < timedelta(days=C.INFO_MAX_AGE_DAYS)
    if old and fresh:
        return {"info": old, "info_at": at}
    try:
        import yfinance as yf

        info = yf.Ticker(t).info or {}
        snap = {k: info.get(k) for k in C.INFO_KEYS}
        if not any(snap.values()):
            raise ValueError("empty")
        return {"info": snap, "info_at": T.now_iso()}
    except Exception:
        return {"info": old, "info_at": at}


def missing_backfill(log: pd.DataFrame, returns: pd.DataFrame, names: list[str], n_back: int) -> dict[int, list[str]]:
    """{row index: [names missing a forecast that day]} over the last n_back trading days."""
    have = set(zip(log["made_on"], log["ticker"], log["model"])) if len(log) else set()
    last_i = len(returns) - 1
    out = {}
    for i in range(max(C.CONTEXT + C.VOL_WINDOW, last_i - n_back), last_i):
        d = returns.index[i].strftime("%Y-%m-%d")
        hist = returns.iloc[:i + 1]
        need = []
        for t in names:
            if t != C.SECTOR_KEY and hist[t].notna().sum() < C.MIN_HISTORY:
                continue
            if any((d, t, m) not in have for m in C.MODELS if not (t == C.SECTOR_KEY and m == "timesfm_together")):
                need.append(t)
        if need:
            out[i] = need
    return out


def run_sector(sector_id: str, universe: dict, tfm, args) -> dict:
    t0 = time.time()
    meta = C.SECTOR_BY_ID[sector_id]
    members = U.members(universe, sector_id)
    out_file, log_file = C.sector_file(sector_id), C.log_file(sector_id)
    prev = read_json(out_file)
    status = dict(prev.get("pipeline", {}).get("models", {}))

    prices, volume = M.download_prices(members)
    returns, sector, vol_df, sector_vol = M.make_returns(prices)
    tickers = M.modelable(returns, members)
    skipped = [t for t in members if t not in tickers]
    last = returns.index[-1].strftime("%Y-%m-%d")
    log = T.read_log(log_file)
    names = tickers + [C.SECTOR_KEY]
    print(f"[{sector_id}] prices to {last}; {len(tickers)} modelled{' (too little history: ' + ', '.join(skipped) + ')' if skipped else ''}; {len(log)} logged rows")

    live_today = set(log.loc[(log["made_on"] == last) & (log["source"] == "live"), "ticker"]) if len(log) else set()
    n_back = args.backfill if args.backfill is not None else C.BACKFILL_DAYS
    gaps = missing_backfill(log, returns.assign(**{C.SECTOR_KEY: sector}), names, n_back)
    if set(names) <= live_today and not gaps and not args.force:
        print(f"[{sector_id}] nothing new since the last run")
        return {"sector": sector_id, "skipped": True}

    # ---- walk-forward rebuild of missing past days ----
    if gaps:
        rows = []
        for k, (i, need) in enumerate(sorted(gaps.items())):
            d = returns.index[i].strftime("%Y-%m-%d")
            stocks = [t for t in need if t != C.SECTOR_KEY]
            paths, _ = M.forecast_all(returns.iloc[:i + 1], sector.iloc[:i + 1], vol_df.iloc[:i + 1],
                                      sector_vol.iloc[:i + 1], stocks, tfm, with_sector=C.SECTOR_KEY in need)
            rows += T.log_rows(d, paths, "reconstructed")
            if k % 20 == 0:
                print(f"[{sector_id}]   rebuilt {d} ({len(need)} series, {time.time() - t0:.0f}s)", flush=True)
        T.append_log(log_file, rows)
        print(f"[{sector_id}] rebuilt {len(rows)} reconstructed forecasts over {len(gaps)} days")

    # ---- today's forecasts ----
    paths, backups = M.forecast_all(returns, sector, vol_df, sector_vol, tickers, tfm)
    todo = {m: {t: p for t, p in by_t.items() if t not in live_today} for m, by_t in paths.items()}
    T.append_log(log_file, T.log_rows(last, todo, "live"))
    status["egarch"] = {"ok": True, "at": T.now_iso(), "robust_variant": backups}
    status["timesfm"] = {"ok": tfm is not None, "at": T.now_iso()} if tfm is not None else \
        {**status.get("timesfm", {}), "ok": False, "at": T.now_iso()}
    log = T.read_log(log_file)

    # ---- regimes and PCA ----
    hmm, order = M.fit_hmm(sector)
    reg_idx, probs, _labels, trans = M.get_regimes(hmm, order, sector)
    rets = returns[tickers]
    win = rets.tail(C.PCA_WINDOW).dropna(axis=1)
    from sklearn.decomposition import PCA
    z = (win - win.mean()) / win.std()
    pca3 = PCA(n_components=min(3, z.shape[1])).fit(z)
    hist = M.pca_history(rets, C.N_HIST)
    latest_share = M.sector_share(rets.tail(C.PCA_WINDOW))

    # ---- assemble the sector file ----
    future = pd.bdate_range(returns.index[-1] + pd.Timedelta(days=1), periods=C.HORIZON)
    avg = lambda p: num(T.rms([v for v in (p or []) if v is not None]), 2) if p else None

    def series_entry(key, realized, prev_s):
        def path(model, k):
            p = paths.get(model, {}).get(key)
            return nums(p, 2) if p is not None else prev_s.get(k)
        eg, ta, tt = path("egarch", "egarch_path"), path("timesfm_alone", "timesfm_alone_path"), path("timesfm_together", "timesfm_together_path")
        realized = realized.dropna().tail(C.N_HIST)
        return {"realized_vol": {"dates": days(realized.index), "values": nums(realized.values, 2)},
                "egarch_path": eg, "timesfm_alone_path": ta, "timesfm_together_path": tt,
                "forecast_avg": {"egarch": avg(eg), "timesfm_alone": avg(ta), "timesfm_together": avg(tt)}}

    out = {
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "data_through": last,
        "sector": {**{k: meta[k] for k in ("id", "name", "short", "etf")},
                   "source": next(s.get("source") for s in universe["sectors"] if s["id"] == sector_id)},
        "horizon_days": C.HORIZON,
        "horizon_label": "next ~2 months",
        "tickers": tickers,
        "not_modelled": skipped,
        "forecast_dates": days(future),
        "stocks": {},
        "index": series_entry(C.SECTOR_KEY, sector_vol, prev.get("index", {})),
        "composite": prev.get("composite", {}),
    }
    for t in tickers:
        px = prices[t].dropna()
        tail = px.tail(C.N_HIST)
        prev_s = prev.get("stocks", {}).get(t, {})
        out["stocks"][t] = {
            **company_info(t, prev_s),
            "price": {"dates": days(tail.index), "close": nums(tail.values, 2),
                      "ma50": nums(px.rolling(50).mean().reindex(tail.index).values, 2),
                      "ma200": nums(px.rolling(200).mean().reindex(tail.index).values, 2),
                      "volume": nums(volume[t].reindex(tail.index).values, 0)},
            **series_entry(t, vol_df[t], prev_s),
        }
    p_tail = pd.DataFrame(probs, index=reg_idx, columns=C.REGIMES).tail(C.N_HIST)
    out["regimes"] = {"dates": days(p_tail.index), **{k: nums(p_tail[k].values, 3) for k in C.REGIMES},
                      "current": {k: num(v, 3) for k, v in zip(C.REGIMES, probs[-1])},
                      "transition": [nums(r, 3) for r in trans]}
    corr = rets.tail(C.PCA_WINDOW).corr()
    rt = rets.tail(C.N_HIST)
    out["portfolio"] = {
        "returns_dates": days(rt.index),
        "returns": {t: nums(rt[t].values, 3) for t in tickers},
        "correlation": {t: nums(corr[t].reindex(tickers).values, 3) for t in tickers},
        "pca_explained": nums(pca3.explained_variance_ratio_, 3),
        "pca_loadings": {t: nums(pca3.components_[:, k], 3) for k, t in enumerate(win.columns)},
        "sector_share_latest": {t: num(latest_share.get(t), 3) for t in tickers},
        "sector_share_history": {"dates": days(hist.index), **{t: nums(hist[t].values, 3) for t in tickers if t in hist}},
    }
    scored = returns.assign(**{C.SECTOR_KEY: sector})
    out["track"] = T.score(log, scored, tickers)
    live = log.loc[log["source"] == "live", "made_on"]
    out["track"].update({"start": C.TRACK_START, "z95": C.Z95, "models": C.MODELS,
                         "first_live": live.min() if len(live) else None})
    out["pipeline"] = {"models": status, "seconds": round(time.time() - t0)}
    size = write_json(out_file, out)
    if sector_id == "airlines":
        write_json(LEGACY_FILE, out)
    print(f"[{sector_id}] wrote {out_file} ({size / 1024:.0f} KB) in {time.time() - t0:.0f}s")
    return {"sector": sector_id, "seconds": round(time.time() - t0)}


def main() -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--sector", choices=C.SECTOR_IDS)
    g.add_argument("--all", action="store_true")
    ap.add_argument("--backfill", type=int, default=None, help="rebuild up to this many past trading days")
    ap.add_argument("--no-timesfm", action="store_true")
    ap.add_argument("--force", action="store_true", help="re-run even if today's close is already logged")
    args = ap.parse_args()

    universe = U.load()
    if not universe:
        print("data/universe.json is missing: run pipeline/update_universe.py first", file=sys.stderr)
        return 1
    tfm = None
    if not args.no_timesfm:
        try:
            tfm = M.TimesFM()
            tfm._load()
        except Exception as exc:
            print(f"TimesFM unavailable: {type(exc).__name__}: {str(exc)[:300]}", file=sys.stderr)
            tfm = None
    failed = []
    for sid in (C.SECTOR_IDS if args.all else [args.sector]):
        try:
            run_sector(sid, universe, tfm, args)
        except Exception as exc:             # one sector failing never blocks the others
            failed.append(sid)
            print(f"[{sid}] FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
    return 1 if failed and not args.all else 0


if __name__ == "__main__":
    sys.exit(main())
