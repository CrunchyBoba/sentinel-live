"""Constants shared by every pipeline step. Change model settings here, nowhere else."""

from __future__ import annotations

import os

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# SENTINEL_DATA points the pipeline at another folder, e.g. a scratch copy for testing.
DATA = os.environ.get("SENTINEL_DATA") or os.path.join(ROOT, "data")
UNIVERSE_FILE = os.path.join(DATA, "universe.json")
MARKET_FILE = os.path.join(DATA, "market.json")
SECTOR_DIR = os.path.join(DATA, "sectors")
LOG_DIR = os.path.join(DATA, "logs")


def sector_file(sector_id: str) -> str:
    return os.path.join(SECTOR_DIR, f"{sector_id}.json")


def log_file(sector_id: str) -> str:
    return os.path.join(LOG_DIR, f"{sector_id}.csv")


# ---------------------------------------------------------------- sectors
# The eleven S&P 500 sectors, each represented by its SPDR Select Sector ETF, plus airlines,
# Sentinel's original coverage. For SPDR sectors the members are the ETF's ten largest
# holdings, refreshed quarterly (pipeline/update_universe.py). Airlines is a fixed list:
# the ten largest U.S.-listed passenger airlines.
SECTORS = [
    {"id": "technology", "name": "Information Technology", "short": "Technology", "etf": "XLK"},
    {"id": "financials", "name": "Financials", "short": "Financials", "etf": "XLF"},
    {"id": "health-care", "name": "Health Care", "short": "Health Care", "etf": "XLV"},
    {"id": "consumer-discretionary", "name": "Consumer Discretionary", "short": "Cons. Discretionary", "etf": "XLY"},
    {"id": "communication-services", "name": "Communication Services", "short": "Communication", "etf": "XLC"},
    {"id": "industrials", "name": "Industrials", "short": "Industrials", "etf": "XLI"},
    {"id": "consumer-staples", "name": "Consumer Staples", "short": "Cons. Staples", "etf": "XLP"},
    {"id": "energy", "name": "Energy", "short": "Energy", "etf": "XLE"},
    {"id": "utilities", "name": "Utilities", "short": "Utilities", "etf": "XLU"},
    {"id": "real-estate", "name": "Real Estate", "short": "Real Estate", "etf": "XLRE"},
    {"id": "materials", "name": "Materials", "short": "Materials", "etf": "XLB"},
    {"id": "airlines", "name": "Airlines", "short": "Airlines", "etf": None},
]
SECTOR_IDS = [s["id"] for s in SECTORS]
SECTOR_BY_ID = {s["id"]: s for s in SECTORS}

AIRLINES = ["DAL", "UAL", "AAL", "LUV", "ALK", "JBLU", "SKYW", "ULCC", "ALGT", "RJET"]
STOCKS_PER_SECTOR = 10
SPDR_HOLDINGS_URL = ("https://www.ssga.com/us/en/intermediary/etfs/library-content/products/"
                     "fund-data/etfs/us/holdings-daily-us-en-{etf}.xlsx")
MARKET_TICKER = "SPY"          # market-wide regime for the Overview

# The ticker under which a sector's own series (equal-weight average of its members) is
# forecast, logged and scored, next to its stocks.
SECTOR_KEY = "SECTOR"

# ---------------------------------------------------------------- models
START = "2018-01-01"          # includes COVID so the models see a real crisis
HORIZON = 42                  # trading days ahead, about 2 months
N_SIMS = 300                  # simulations for multi-day EGARCH forecasts
PCA_WINDOW = 120              # trading days per PCA window
TRADING_DAYS = 252
VOL_WINDOW = 20               # TimesFM forecasts this rolling-volatility series
CONTEXT = 512                 # days of history TimesFM sees
MIN_HISTORY = 260             # a stock needs about a year of prices before it is modelled
REGIMES = ["Calm", "Stressed", "Crisis"]
TIMESFM_CHECKPOINT = "google/timesfm-3.0-pytorch"
MODELS = {"egarch": "EGARCH", "timesfm_alone": "TimesFM", "timesfm_together": "TimesFM + sector"}

# ---------------------------------------------------------------- track record
LOG_COLS = ["made_on", "ticker", "model", "d1_vol", "w1_vol", "m2_vol", "source", "logged_at"]
TRACK_START = "2026-10-26"     # the live track record is reported from this trading day
BACKFILL_DAYS = 126            # about six months of reconstructed history for new stocks
N_HIST = 252                   # days of history shipped to the site
Z95 = 1.959964
WEEK = 5

INFO_KEYS = ["shortName", "longName", "longBusinessSummary", "sector", "industry", "website",
             "fullTimeEmployees", "marketCap", "currentPrice", "regularMarketPrice",
             "bid", "ask", "trailingPE", "forwardPE", "pegRatio", "trailingPegRatio",
             "fiftyTwoWeekHigh", "fiftyTwoWeekLow", "beta", "averageVolume"]
INFO_MAX_AGE_DAYS = 7          # company facts are refreshed weekly, prices daily
