"""The Lab's study models: six textbook ways to forecast volatility, run on every stock.

All six forecast the same thing as the main models' 2-month figure: annualized volatility
over the next 42 trading days, sqrt(252 * mean(r^2)) of daily log returns in %. They work
on the log of volatility (volatility is skewed; its log is close to normal) and are
scored on volatility itself.

Inputs for stock i on day t (all known at the close of day t):
  vol_5d, vol_22d, vol_66d   the stock's own realized volatility over 1 week / 1 month /
                              3 months (the HAR model of Corsi, 2009)
  sector_vol_22d             its sector's equal-weight return volatility, 1 month
  market_vol_22d             the S&P 500's (SPY) volatility, 1 month
  return_22d                 the stock's own return over the month (falling prices tend to
                              raise volatility: the leverage effect)

Models
  lr           linear regression on the six inputs (HAR-X), pooled across all stocks
  arima        ARIMA(1,0,1) on each stock's own daily log 22-day volatility, nothing else
  rf           random forest (scikit-learn), pooled
  xgboost      gradient-boosted trees (scikit-learn HistGradientBoosting, the same family
               as XGBoost), pooled
  lstm         a small LSTM over the last 30 days of inputs, pooled (PyTorch)
  transformer  a small Transformer encoder over the same 30-day windows, pooled (PyTorch)

Backtest: walk-forward over the last year in six non-overlapping 2-month windows. For each
window start, every model is trained only on samples whose 2-month outcome had finished by
that day (no look-ahead), then forecasts each stock; the forecast is compared with what
volatility turned out to be.
"""

from __future__ import annotations

import math
import time
import warnings

import numpy as np
import pandas as pd

from . import config as C

FEATURES = ["vol_5d", "vol_22d", "vol_66d", "sector_vol_22d", "market_vol_22d", "return_22d"]
MODELS = {
    "lr": {"name": "Linear regression", "family": "Statistical",
           "about": "A weighted sum of recent volatility over a week, a month and three months, plus the sector, the market and the month's return. Fitted on every stock at once."},
    "arima": {"name": "ARIMA", "family": "Statistical",
              "about": "Looks only at the stock's own volatility history and projects it forward, pulling it back toward its long-run level."},
    "rf": {"name": "Random forest", "family": "Machine learning",
           "about": "Hundreds of decision trees, each fitted on a random slice of the data; the forecast is their average."},
    "xgboost": {"name": "Gradient boosting (XGBoost-style)", "family": "Machine learning",
                "about": "Trees added one at a time, each correcting the errors of the ones before. Same family as XGBoost."},
    "lstm": {"name": "LSTM", "family": "Deep learning",
             "about": "A recurrent neural network that reads the last 30 days in order and carries a memory forward."},
    "transformer": {"name": "Transformer", "family": "Deep learning",
                    "about": "An attention network that weighs all of the last 30 days against each other at once (the architecture behind TimesFM, at toy scale)."},
}
SEQ = 30             # days the sequence models read
STEP = 3             # training samples every STEP days per stock (neighbouring days overlap heavily)
N_WINDOWS = 6        # backtest windows, each one horizon long
SEED = 7


# ---------------------------------------------------------------- features

def _rv(r: pd.DataFrame | pd.Series, n: int):
    return np.sqrt((r ** 2).rolling(n, min_periods=max(3, int(n * 0.8))).mean() * C.TRADING_DAYS)


def build_panel(returns: pd.DataFrame, sector_of: dict[str, str], market: pd.Series):
    """Feature panel {name: DataFrame dates x tickers} and target (log future vol).

    Features are logs of volatility (and the plain 22-day return). target[t] is the log of
    realized volatility over days t+1 .. t+HORIZON, NaN where that is not known yet.
    """
    tick = list(returns.columns)
    sec_ret = {s: returns[[t for t in tick if sector_of[t] == s]].mean(axis=1, skipna=True)
               for s in set(sector_of.values())}
    sec_vol = pd.DataFrame({s: _rv(v, 22) for s, v in sec_ret.items()})
    mkt = _rv(market.reindex(returns.index), 22)
    f = {
        "vol_5d": np.log(_rv(returns, 5).clip(lower=1)),
        "vol_22d": np.log(_rv(returns, 22).clip(lower=1)),
        "vol_66d": np.log(_rv(returns, 66).clip(lower=1)),
        "sector_vol_22d": np.log(pd.DataFrame({t: sec_vol[sector_of[t]] for t in tick}).clip(lower=1)),
        "market_vol_22d": np.log(pd.DataFrame({t: mkt for t in tick}).clip(lower=1)),
        "return_22d": returns.rolling(22, min_periods=18).sum() / 10.0,
    }
    fut = (returns ** 2)[::-1].rolling(C.HORIZON, min_periods=C.HORIZON).mean()[::-1].shift(-1)
    target = np.log(np.sqrt(fut * C.TRADING_DAYS).clip(lower=1))
    return f, target


def _stack(f: dict, target: pd.DataFrame, rows: np.ndarray):
    """Long table (date index i, ticker index j, X, y) for the given date positions."""
    cube = np.stack([f[k].values[rows] for k in FEATURES], axis=-1)      # (d, n, k)
    y = target.values[rows]                                               # (d, n)
    di, tj = np.meshgrid(rows, np.arange(cube.shape[1]), indexing="ij")
    X = cube.reshape(-1, len(FEATURES))
    yy = y.reshape(-1)
    ok = np.isfinite(X).all(axis=1)
    return di.reshape(-1)[ok], tj.reshape(-1)[ok], X[ok], yy[ok]


# ---------------------------------------------------------------- models

def _fit_tabular(kind: str, X, y):
    if kind == "lr":
        from sklearn.linear_model import LinearRegression
        return LinearRegression().fit(X, y)
    if kind == "rf":
        from sklearn.ensemble import RandomForestRegressor
        return RandomForestRegressor(n_estimators=150, max_depth=10, min_samples_leaf=20, max_features=0.6,
                                     n_jobs=-1, random_state=SEED).fit(X, y)
    if kind == "xgboost":
        from sklearn.ensemble import HistGradientBoostingRegressor
        return HistGradientBoostingRegressor(max_iter=300, learning_rate=0.05, max_leaf_nodes=31,
                                             min_samples_leaf=40, l2_regularization=1.0, random_state=SEED).fit(X, y)
    raise ValueError(kind)


def _sequences(f: dict, rows: np.ndarray, tj: np.ndarray, mu, sd):
    """(n, SEQ, k) windows ending at each (row, ticker); NaNs filled with the training mean."""
    cube = np.stack([f[k].values for k in FEATURES], axis=-1)            # (D, N, k)
    cube = (cube - mu) / sd
    cube = np.nan_to_num(cube, nan=0.0)
    idx = rows[:, None] - np.arange(SEQ - 1, -1, -1)[None, :]           # (n, SEQ)
    idx = np.clip(idx, 0, None)
    return cube[idx, tj[:, None], :].astype(np.float32)


def _torch_model(kind: str, k: int):
    import torch
    from torch import nn

    class LSTM(nn.Module):
        def __init__(self):
            super().__init__()
            self.rnn = nn.LSTM(k, 32, batch_first=True)
            self.out = nn.Linear(32, 1)

        def forward(self, x):
            h, _ = self.rnn(x)
            return self.out(h[:, -1]).squeeze(-1)

    class Encoder(nn.Module):
        def __init__(self):
            super().__init__()
            self.inp = nn.Linear(k, 32)
            self.pos = nn.Parameter(torch.zeros(1, SEQ, 32))
            layer = nn.TransformerEncoderLayer(32, 4, 64, dropout=0.1, batch_first=True)
            self.enc = nn.TransformerEncoder(layer, 1, enable_nested_tensor=False)
            self.out = nn.Linear(32, 1)

        def forward(self, x):
            h = self.enc(self.inp(x) + self.pos)
            return self.out(h[:, -1]).squeeze(-1)

    return LSTM() if kind == "lstm" else Encoder()


def _fit_predict_torch(kind, Xtr, ytr, Xte, epochs=4):
    import torch

    torch.manual_seed(SEED)
    model = _torch_model(kind, Xtr.shape[-1])
    opt = torch.optim.Adam(model.parameters(), lr=2e-3)
    ym = float(ytr.mean())
    Xt, yt = torch.from_numpy(Xtr), torch.from_numpy((ytr - ym).astype(np.float32))
    g = torch.Generator().manual_seed(SEED)
    model.train()
    for _ in range(epochs):
        perm = torch.randperm(len(Xt), generator=g)
        for b in range(0, len(Xt), 512):
            i = perm[b:b + 512]
            opt.zero_grad()
            loss = torch.nn.functional.huber_loss(model(Xt[i]), yt[i], delta=0.5)
            loss.backward()
            opt.step()
    model.eval()
    with torch.no_grad():
        return model(torch.from_numpy(Xte)).numpy() + ym


def _arima(series: pd.Series, horizon: int) -> float | None:
    """Forecast of 2-month volatility from ARIMA(1,0,1) on daily log 22-day volatility."""
    from statsmodels.tsa.arima.model import ARIMA

    s = series.dropna().tail(750)
    if len(s) < 200:
        return None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        fit = ARIMA(s.values, order=(1, 0, 1)).fit()
        path = fit.forecast(horizon)
    # 22-day volatility h days ahead covers days h-21..h; average the variance over the window
    return float(np.log(np.sqrt(np.mean(np.exp(2 * np.asarray(path))))))


# ---------------------------------------------------------------- run

def forecast_at(f, target, origin: int, tickers: list[str], models: list[str], log_vol22: pd.DataFrame) -> dict:
    """Train every model on samples known by `origin` and forecast each ticker from `origin`."""
    last_train = origin - C.HORIZON                       # outcomes of samples up to here are known
    rows = np.arange(70, last_train + 1)
    rows = rows[(last_train - rows) % STEP == 0]
    di, tj, X, y = _stack(f, target, rows)
    keep = np.isfinite(y)
    di, tj, X, y = di[keep], tj[keep], X[keep], y[keep]
    _, tj_now, X_now, _ = _stack(f, target, np.array([origin]))
    out = {m: {} for m in models}
    expl = {}
    for m in models:
        t0 = time.time()
        if m in ("lr", "rf", "xgboost"):
            est = _fit_tabular(m, X, y)
            pred = est.predict(X_now)
            if m == "lr":
                expl[m] = {"coef": dict(zip(FEATURES, [round(float(c), 4) for c in est.coef_])),
                           "intercept": round(float(est.intercept_), 4)}
            elif m == "rf":
                expl[m] = {"importance": dict(zip(FEATURES, [round(float(v), 4) for v in est.feature_importances_]))}
        elif m in ("lstm", "transformer"):
            mu, sd = X.mean(axis=0), X.std(axis=0) + 1e-9
            sub = np.arange(len(y)) % 2 == 0          # neighbouring windows overlap; half is plenty
            Xs = _sequences(f, di[sub], tj[sub], mu, sd)
            Xn = _sequences(f, np.full(len(tj_now), origin), tj_now, mu, sd)
            pred = _fit_predict_torch(m, Xs, y[sub], Xn)
        elif m == "arima":
            pred = np.array([_arima(log_vol22[tickers[j]].iloc[:origin + 1], C.HORIZON) or np.nan for j in tj_now])
        for j, p in zip(tj_now, pred):
            if np.isfinite(p):
                out[m][tickers[j]] = round(float(np.exp(p)), 2)
        out[m]["_seconds"] = round(time.time() - t0, 1)
    return out, expl


def run(returns: pd.DataFrame, sector_of: dict[str, str], market: pd.Series, models: list[str] | None = None,
        windows: int = N_WINDOWS, log=print) -> dict:
    import torch
    torch.set_num_threads(max(1, torch.get_num_threads()))
    models = models or list(MODELS)
    tickers = list(returns.columns)
    f, target = build_panel(returns, sector_of, market)
    log_vol22 = f["vol_22d"]
    actual = np.exp(target)
    last = len(returns) - 1
    origins = [last - C.HORIZON * k for k in range(windows, 0, -1)]
    bt = {m: {t: [] for t in tickers} for m in models}
    act = {t: [] for t in tickers}
    timing = {m: 0.0 for m in models}
    for o in origins:
        preds, _ = forecast_at(f, target, o, tickers, models, log_vol22)
        for m in models:
            timing[m] += preds[m].pop("_seconds")
            for t in tickers:
                bt[m][t].append(preds[m].get(t))
        for t in tickers:
            a = actual[t].iloc[o]
            act[t].append(round(float(a), 2) if np.isfinite(a) else None)
        log(f"  lab window {returns.index[o].date()} done")
    now, expl = forecast_at(f, target, last, tickers, models, log_vol22)
    for m in models:
        timing[m] += now[m].pop("_seconds")

    def score(pairs):
        e = [p - a for p, a in pairs if p is not None and a is not None]
        if not e:
            return {"mae": None, "bias": None, "n": 0}
        return {"mae": round(float(np.mean(np.abs(e))), 2), "bias": round(float(np.mean(e)), 2), "n": len(e)}

    # a naive yardstick: next two months will look like the last month
    naive = {t: [round(float(np.exp(log_vol22[t].iloc[o])), 2) if np.isfinite(log_vol22[t].iloc[o]) else None
                 for o in origins] for t in tickers}
    pooled = {m: score([(p, a) for t in tickers for p, a in zip(bt[m][t], act[t])]) for m in models}
    pooled["naive"] = score([(p, a) for t in tickers for p, a in zip(naive[t], act[t])])
    secs = sorted(set(sector_of.values()))
    by_sector = {s: {m: score([(p, a) for t in tickers if sector_of[t] == s for p, a in zip(src[t], act[t])])
                     for m, src in [*((m, bt[m]) for m in models), ("naive", naive)]} for s in secs}
    by_window = {m: [score([(bt[m][t][k], act[t][k]) for t in tickers]) for k in range(len(origins))] for m in models}
    return {
        "horizon_days": C.HORIZON,
        "data_through": returns.index[-1].strftime("%Y-%m-%d"),
        "models": {m: MODELS[m] for m in models},
        "features": FEATURES,
        "forecast": {t: {m: now[m].get(t) for m in models} for t in tickers},
        "current_vol_22d": {t: (round(float(np.exp(log_vol22[t].iloc[-1])), 2) if np.isfinite(log_vol22[t].iloc[-1]) else None)
                            for t in tickers},
        "explain": expl,
        "backtest": {
            "windows": [returns.index[o].strftime("%Y-%m-%d") for o in origins],
            "pooled": pooled, "by_sector": by_sector, "by_window": by_window,
            "by_ticker": {t: {"actual": act[t], "naive": naive[t], **{m: bt[m][t] for m in models}} for t in tickers},
        },
        "seconds_by_model": {m: round(v, 1) for m, v in timing.items()},
    }
