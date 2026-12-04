"""Sentinel's volatility models, in one place.

Used by the daily pipeline (pipeline/update_sector.py) and by the Colab notebook, so the
website and the notebook always run the same maths. Every function takes the list of
tickers it works on, so the same code serves every sector.

Models
  EGARCH(1,1,1)   volatility clustering + asymmetry (bad news raises risk more)
  TimesFM-3       Google's pre-trained forecaster, run zero-shot on each stock's
                  20-day rolling volatility, alone and with its sector as a covariate
  HMM (3 states)  Calm / Stressed / Crisis regimes from a return series
  PCA             share of each stock's risk explained by its sector's common factor

Units: returns are daily log returns x100 (percent). Volatility is annualized %.
"""

from __future__ import annotations

import time
import warnings

import numpy as np
import pandas as pd

from .config import (CONTEXT, HORIZON, MIN_HISTORY, MODELS, N_SIMS, PCA_WINDOW, SECTOR_KEY,
                     START, TIMESFM_CHECKPOINT, TRADING_DAYS, VOL_WINDOW)

warnings.filterwarnings("ignore")


# --------------------------------------------------------------------------- data
def download_prices(tickers: list[str], start: str = START):
    """Daily close and volume (yfinance). Columns are in the order given; a ticker with no
    data comes back as an all-NaN column rather than disappearing."""
    import yfinance as yf

    raw = yf.download(tickers, start=start, progress=False, auto_adjust=False, threads=True)
    prices = raw["Close"].reindex(columns=tickers)
    volume = raw["Volume"].reindex(columns=tickers)
    # Yahoo sometimes drops a ticker when many jobs download at once (rate limiting):
    # retry each missing one on its own, after a pause.
    for attempt in range(3):
        missing = [t for t in tickers if prices[t].isna().all()]
        if not missing:
            break
        time.sleep(5 * (attempt + 1))
        for t in missing:
            try:
                one = yf.download(t, start=start, progress=False, auto_adjust=False, threads=False)
            except Exception:
                continue
            if one is None or one.empty:
                continue
            close, vol = one["Close"], one["Volume"]
            close = close.iloc[:, 0] if isinstance(close, pd.DataFrame) else close
            vol = vol.iloc[:, 0] if isinstance(vol, pd.DataFrame) else vol
            idx = prices.index.union(close.index)
            prices, volume = prices.reindex(idx), volume.reindex(idx)
            prices[t], volume[t] = close.reindex(idx), vol.reindex(idx)
    prices = prices.dropna(how="all")
    prices = prices.loc[:last_closed_day(prices.index)]
    return prices, volume.reindex(prices.index)


def last_closed_day(index: pd.DatetimeIndex, now: pd.Timestamp | None = None) -> pd.Timestamp:
    """The last date in `index` whose close is final. While the U.S. market is open (before
    16:15 New York time) today's bar is a moving intraday price, so it is left out."""
    now = now or pd.Timestamp.now(tz="America/New_York")
    last = index[-1]
    if last.date() == now.date() and (now.hour, now.minute) < (16, 15) and len(index) > 1:
        return index[-2]
    return last


def make_returns(prices: pd.DataFrame):
    """Log returns in %, the sector's equal-weight average return, and 20-day rolling
    volatility for every stock and for the sector.

    The sector average uses whichever members traded that day, so a recent listing joins
    the average from its first day instead of shortening everyone's history.
    """
    returns = (np.log(prices / prices.shift(1)) * 100).iloc[1:].dropna(how="all")
    sector = returns.mean(axis=1, skipna=True)
    vol_df = returns.rolling(VOL_WINDOW).std() * np.sqrt(TRADING_DAYS)
    sector_vol = sector.rolling(VOL_WINDOW).std() * np.sqrt(TRADING_DAYS)
    return returns, sector, vol_df, sector_vol


def modelable(returns: pd.DataFrame, tickers: list[str]) -> list[str]:
    """Tickers with at least MIN_HISTORY days of returns up to the last row given."""
    return [t for t in tickers if t in returns and returns[t].notna().sum() >= MIN_HISTORY]


# --------------------------------------------------------------------------- HMM
def fit_hmm(returns: pd.Series):
    """3-state Gaussian HMM; returns the model and the state order calm -> crisis."""
    from hmmlearn.hmm import GaussianHMM

    X = returns.dropna().values.reshape(-1, 1)
    hmm = GaussianHMM(n_components=3, covariance_type="full", n_iter=200, random_state=0).fit(X)
    order = np.argsort(hmm.covars_.flatten())
    return hmm, order


def get_regimes(hmm, order, returns: pd.Series):
    """Daily regime probabilities (Calm, Stressed, Crisis), labels and transition table."""
    r = returns.dropna()
    probs = hmm.predict_proba(r.values.reshape(-1, 1))[:, order]
    return r.index, probs, probs.argmax(axis=1), hmm.transmat_[np.ix_(order, order)]


# --------------------------------------------------------------------------- EGARCH
def _egarch(r: pd.Series, dist: str = "normal"):
    from arch import arch_model

    return arch_model(r, vol="EGARCH", p=1, o=1, q=1, dist=dist)


def _arch_path(fitted, horizon: int) -> np.ndarray:
    f = fitted.forecast(horizon=horizon, method="simulation", simulations=N_SIMS,
                        reindex=False, random_state=np.random.RandomState(0))
    return f.variance.values[-1]


def _own_path(fitted, horizon: int) -> np.ndarray:
    """Direct simulation of the fitted EGARCH equation (normal shocks)."""
    p = fitted.params
    omega, alpha, gamma, beta = p["omega"], p["alpha[1]"], p["gamma[1]"], p["beta[1]"]
    rng = np.random.default_rng(0)
    log_var = np.full(N_SIMS, np.log(fitted.conditional_volatility.iloc[-1] ** 2))
    z = np.full(N_SIMS, fitted.std_resid.iloc[-1])
    out = []
    with np.errstate(over="ignore", invalid="ignore"):
        for _ in range(horizon):
            log_var = omega + alpha * (np.abs(z) - np.sqrt(2 / np.pi)) + gamma * z + beta * log_var
            out.append(np.exp(log_var).mean())
            z = rng.standard_normal(N_SIMS)
    return np.array(out)


def _plausible(path, r: pd.Series) -> bool:
    """A daily-variance path is plausible if it stays within a wide band around the stock's own history."""
    path = np.asarray(path, dtype=float)
    if path.size == 0 or not np.isfinite(path).all() or (path <= 0).any():
        return False
    sd = np.sqrt(path)
    long_sd, recent_sd = float(r.std()), float(r.tail(60).std())
    return sd.max() < 4 * max(long_sd, recent_sd) and sd.min() > min(long_sd, recent_sd) / 5


def _fit_ok(fitted) -> bool:
    p = fitted.params
    return bool(np.isfinite(p.values).all()) and abs(float(p["beta[1]"])) < 0.999 and np.isfinite(fitted.conditional_volatility.iloc[-1])


# Tried in order until one gives a stable fit and a plausible forecast. The first is the model;
# the others exist because short, jumpy histories can make the normal-shock fit diverge.
EGARCH_VARIANTS = [("egarch", "normal", None), ("egarch-t", "t", None), ("egarch-3y", "normal", 756), ("egarch-t-3y", "t", 756)]


def egarch_variance_path(r: pd.Series, horizon: int = HORIZON):
    """Daily variance forecast (%^2) for the next `horizon` days, and the variant used.

    The variant is "egarch" normally; anything else means the standard fit was unstable on this
    history and a more robust EGARCH was used ("realized" = every fit failed, so the forecast is
    simply recent realized variance, held flat).
    """
    r = r.dropna()
    for name, dist, last_n in EGARCH_VARIANTS:
        rr = r.tail(last_n) if last_n else r
        try:
            fitted = _egarch(rr, dist).fit(disp="off", options={"maxiter": 500})
        except Exception:
            continue
        if not _fit_ok(fitted):
            continue
        try:
            path = _arch_path(fitted, horizon)
        except Exception:
            path = None
        if dist == "normal":
            own = _own_path(fitted, horizon)
            if path is None or not _plausible(path, r) or not (0.8 < path[0] / own[0] < 1.25):
                path = own
        if path is not None and _plausible(path, r):
            return np.asarray(path, dtype=float), name
    var = float(r.tail(VOL_WINDOW).var())
    return np.full(horizon, var), "realized"


def ann_vol(var_path) -> np.ndarray:
    """Daily variance path (%^2) -> annualized volatility path (%)."""
    return np.sqrt(np.asarray(var_path)) * np.sqrt(TRADING_DAYS)


# --------------------------------------------------------------------------- TimesFM
class TimesFM:
    """Lazy wrapper so the model is downloaded and loaded only when used."""

    def __init__(self):
        self._m = None

    def _load(self):
        if self._m is None:
            import torch
            from timesfm3 import ModelConfig, TimesFM3Evaluator

            self._m = TimesFM3Evaluator(ModelConfig(
                checkpoint_path=TIMESFM_CHECKPOINT, per_core_batch_size=16,
                device="cuda" if torch.cuda.is_available() else "cpu"))
        return self._m

    def paths_many(self, jobs: list[tuple[pd.Series, pd.Series | None]], horizon: int = HORIZON):
        """Forecast many volatility series in one batch.

        jobs: (series, covariate or None) pairs; each series is used up to its last row. A
        covariate is aligned to the series' own dates. Returns one (alone, together) pair of
        annualized-vol paths per job; `together` is None when no covariate was given.
        Each series keeps its own history length, so a recent listing never shortens the others.
        """
        m = self._load()
        ctx, covs, has_cov = [], [], []
        for series, cov in jobs:
            s = series.dropna().iloc[-CONTEXT:]
            ctx.append(s.values.astype(np.float32))
            if cov is not None:
                c = cov.reindex(s.index).ffill().bfill()
                covs.append(c.values[None, :].astype(np.float32))
                has_cov.append(True)
            else:
                has_cov.append(False)
        alone = [np.asarray(o.forecast) for o in m.predict_batch(
            ctx, horizon=horizon, univariate=True, return_quantiles=True, use_symmetric_averaging=False)]
        idx = [i for i, h in enumerate(has_cov) if h]
        together = [None] * len(jobs)
        if idx:
            outs = m.predict_batch([ctx[i][None, :] for i in idx], horizon=horizon, past_only_covariates=covs,
                                   return_quantiles=True, use_symmetric_averaging=False)
            for i, o in zip(idx, outs):
                together[i] = np.asarray(o.forecast).reshape(-1)[:horizon]
        return list(zip(alone, together))


# --------------------------------------------------------------------------- PCA
def sector_share(window: pd.DataFrame) -> pd.Series:
    """Share of each stock's variance explained by the first principal component (0 to 1).
    Stocks with gaps in the window are left out of that window."""
    from sklearn.decomposition import PCA

    w = window.dropna(axis=1)
    z = (w - w.mean()) / w.std()
    pca = PCA(n_components=1).fit(z)
    return pd.Series(pca.components_[0] ** 2 * pca.explained_variance_[0], index=w.columns).reindex(window.columns)


def pca_history(returns: pd.DataFrame, n_days: int, step: int = 5) -> pd.DataFrame:
    """Rolling sector share over roughly the last n_days, one point every `step` days."""
    rows = {}
    start = max(PCA_WINDOW, len(returns) - n_days)
    for end in range(start, len(returns) + 1, step):
        rows[returns.index[end - 1]] = sector_share(returns.iloc[end - PCA_WINDOW:end])
    return pd.DataFrame(rows).T


# --------------------------------------------------------------------------- forecasts for one date
def forecast_all(returns: pd.DataFrame, sector: pd.Series, vol_df: pd.DataFrame, sector_vol: pd.Series,
                 tickers: list[str], tfm: TimesFM | None, horizon: int = HORIZON, with_sector: bool = True):
    """Every model's annualized-vol path for every ticker, using all rows passed in.

    With with_sector, the sector's own series is forecast too, under the key SECTOR_KEY
    (EGARCH and TimesFM alone; "with the sector" would be the series itself).
    Returns {model: {ticker: np.ndarray(horizon)}} and {ticker: variant} for robust EGARCH fits.
    """
    out = {k: {} for k in MODELS}
    backups = {}
    names = list(tickers) + ([SECTOR_KEY] if with_sector else [])
    for t in names:
        r = sector if t == SECTOR_KEY else returns[t]
        var, variant = egarch_variance_path(r, horizon)
        out["egarch"][t] = ann_vol(var)
        if variant != "egarch":
            backups[t] = variant
    if tfm is not None and names:
        jobs = [(sector_vol, None) if t == SECTOR_KEY else (vol_df[t], sector_vol) for t in names]
        for t, (alone, together) in zip(names, tfm.paths_many(jobs, horizon)):
            out["timesfm_alone"][t] = alone
            if together is not None:
                out["timesfm_together"][t] = together
    return out, backups
