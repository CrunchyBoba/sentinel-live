"""The forecast log and its scoring.

Every forecast is appended to data/logs/<sector>.csv before its outcome exists and is never
edited afterwards. Rows are "live" (made by the daily run) or "reconstructed" (rebuilt
walk-forward for a past day, using only prices available on that day).

Scoring, at three horizons:
  next day  did the next day's move land inside the 95% range implied by the forecast?
  1 week    forecast vs actual volatility over the next 5 trading days
  2 months  forecast vs actual volatility over the next 42 trading days (the model's target)
"""

from __future__ import annotations

import csv
import math
import os
import sys
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from . import config as C
from .output import num, nums


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def rms(a) -> float:
    a = np.asarray(a, dtype=float)
    return float(np.sqrt(np.mean(a ** 2)))


# --------------------------------------------------------------------------- the log
def read_log(path: str) -> pd.DataFrame:
    if not os.path.exists(path):
        return pd.DataFrame(columns=C.LOG_COLS)
    return pd.read_csv(path, dtype={"made_on": str, "ticker": str, "model": str, "source": str})


def append_log(path: str, rows: list[dict]) -> None:
    if not rows:
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    new = not os.path.exists(path)
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=C.LOG_COLS)
        if new:
            w.writeheader()
        for r in rows:
            w.writerow(r)


def log_rows(made_on: str, paths: dict, source: str) -> list[dict]:
    stamp = now_iso()
    rows = []
    for model, by_t in paths.items():
        for t, p in by_t.items():
            p = np.asarray(p, dtype=float)
            if not np.isfinite(p).all():
                print(f"skipping non-finite {model} forecast for {t} on {made_on}", file=sys.stderr)
                continue
            rows.append({"made_on": made_on, "ticker": t, "model": model,
                         "d1_vol": round(float(p[0]), 4), "w1_vol": round(rms(p[:C.WEEK]), 4),
                         "m2_vol": round(rms(p[:C.HORIZON]), 4), "source": source, "logged_at": stamp})
    return rows


# --------------------------------------------------------------------------- verdicts
def verdict_band(hit: float | None, calib: float | None) -> str | None:
    if hit is None or calib is None:
        return None
    if calib > 1.25 or hit < 0.90:
        return "under"
    if calib < 0.80:
        return "over"
    return "ok"


def verdict_bias(bias: float | None, actual_mean: float | None) -> str | None:
    if bias is None or not actual_mean:
        return None
    rel = bias / actual_mean
    if rel > 0.15:
        return "over"
    if rel < -0.15:
        return "under"
    return "ok"


# --------------------------------------------------------------------------- scoring
def outcomes(log: pd.DataFrame, returns: pd.DataFrame) -> pd.DataFrame:
    """Join every logged forecast to what happened afterwards. `returns` must include a
    column for every ticker in the log, including SECTOR_KEY for sector-level rows."""
    idx = {d.strftime("%Y-%m-%d"): i for i, d in enumerate(returns.index)}
    n = len(returns)
    recs = []
    for r in log.itertuples(index=False):
        try:
            vals = [float(r.d1_vol), float(r.w1_vol), float(r.m2_vol)]
        except (TypeError, ValueError):
            continue
        if not all(math.isfinite(v) and 0 < v < 1000 for v in vals):
            continue                      # a broken forecast is never scored as if it were real
        i = idx.get(r.made_on)
        if i is None or r.ticker not in returns:
            continue
        ret = returns[r.ticker].values
        sig_d = float(r.d1_vol) / math.sqrt(C.TRADING_DAYS)       # forecast daily sd, in %
        rec = {"made_on": r.made_on, "ticker": r.ticker, "model": r.model, "source": r.source,
               "sigma_d": sig_d, "w1_vol": float(r.w1_vol), "m2_vol": float(r.m2_vol)}
        if i + 1 < n and np.isfinite(ret[i + 1]):
            rec["next_ret"] = float(ret[i + 1])
            rec["next_date"] = returns.index[i + 1].strftime("%Y-%m-%d")
            rec["inside"] = 1.0 if abs(ret[i + 1]) <= C.Z95 * sig_d else 0.0
            rec["z"] = ret[i + 1] / sig_d if sig_d else np.nan
        for key, h in (("w1", C.WEEK), ("m2", C.HORIZON)):
            if i + h < n:
                fut = ret[i + 1:i + 1 + h]
                fut = fut[np.isfinite(fut)]
                if len(fut) == h:
                    rec[key + "_actual"] = rms(fut) * math.sqrt(C.TRADING_DAYS)
        recs.append(rec)
    return pd.DataFrame(recs)


def summarise(d: pd.DataFrame) -> dict:
    out = {}
    nd = d.dropna(subset=["next_ret"]) if "next_ret" in d else d.iloc[0:0]
    if len(nd):
        hit = float(nd["inside"].astype(float).mean())
        calib = float(np.sqrt(np.nanmean(nd["z"].astype(float) ** 2)))
        out["day"] = {"n": int(len(nd)), "inside": int(nd["inside"].astype(float).sum()), "hit": num(hit, 4),
                      "calib": num(calib, 3), "verdict": verdict_band(hit, calib)}
    for key in ("w1", "m2"):
        col = key + "_actual"
        if col in d:
            dd = d.dropna(subset=[col])
            if len(dd):
                err = dd[key + "_vol"] - dd[col]
                out[key] = {"n": int(len(dd)), "mae": num(err.abs().mean(), 2),
                            "bias": num(err.mean(), 2), "actual_mean": num(dd[col].mean(), 2),
                            "verdict": verdict_bias(float(err.mean()), float(dd[col].mean()))}
    return out


def windows(d: pd.DataFrame) -> dict:
    return {"all": summarise(d), "since": summarise(d[d["made_on"] >= C.TRACK_START]),
            "live": summarise(d[d["source"] == "live"])}


def score(log: pd.DataFrame, returns: pd.DataFrame, tickers: list[str]) -> dict:
    """Track record per model: the sector's stocks pooled ("sector"), each stock, and the
    sector's own series ("index"). Only current members are scored per stock."""
    df = outcomes(log, returns)
    track = {"tickers": {}, "sector": {}, "index": {}}
    if df.empty:
        return track
    for m in C.MODELS:
        dm = df[df["model"] == m]
        if dm.empty:
            continue
        stocks = dm[dm["ticker"].isin(tickers)]
        if len(stocks):
            track["sector"][m] = windows(stocks)
        di = dm[dm["ticker"] == C.SECTOR_KEY]
        if len(di):
            track["index"][m] = windows(di)
        for t in tickers + [C.SECTOR_KEY]:
            dt = dm[dm["ticker"] == t].sort_values("made_on")
            if dt.empty:
                continue
            tail = dt.tail(C.BACKFILL_DAYS + 30)
            entry = windows(dt)
            col = lambda name: tail[name] if name in tail else pd.Series([None] * len(tail))
            entry["series"] = {
                "made_on": tail["made_on"].tolist(),
                "next_date": [d if isinstance(d, str) else None for d in col("next_date")],
                "source": [s[0] for s in tail["source"]],                      # l = live, r = reconstructed
                "band": nums(C.Z95 * tail["sigma_d"], 3),                       # 95% range for the next day, in %
                "next_ret": nums(col("next_ret"), 3),
                "m2_vol": nums(tail["m2_vol"], 2), "m2_actual": nums(col("m2_actual"), 2),
                "w1_vol": nums(tail["w1_vol"], 2), "w1_actual": nums(col("w1_actual"), 2),
            }
            track["tickers"].setdefault(t, {})[m] = entry
    return track
