import json
import math

import numpy as np
import pandas as pd
import pytest

from sentinel import config as C
from sentinel import track as T
from sentinel.output import clean, write_json


def test_outcomes_scores_band_and_two_month_vol():
    idx = pd.bdate_range("2026-01-01", periods=60)
    r = pd.DataFrame({"AAA": [1.0, -1.0] * 30}, index=idx)        # daily sd 1% -> ~15.9% annualized
    vol = math.sqrt(C.TRADING_DAYS)
    log = pd.DataFrame([{"made_on": idx[0].strftime("%Y-%m-%d"), "ticker": "AAA", "model": "egarch",
                         "d1_vol": vol, "w1_vol": vol, "m2_vol": vol, "source": "live", "logged_at": ""}])
    out = T.outcomes(log, r)
    row = out.iloc[0]
    assert row["inside"] == 1.0                                  # a 1% move inside a 1.96% band
    assert row["m2_actual"] == pytest.approx(vol)
    s = T.summarise(out)
    assert s["m2"]["mae"] == pytest.approx(0, abs=1e-6)


def test_outcomes_skips_broken_forecasts():
    idx = pd.bdate_range("2026-01-01", periods=5)
    r = pd.DataFrame({"AAA": [1.0] * 5}, index=idx)
    log = pd.DataFrame([{"made_on": idx[0].strftime("%Y-%m-%d"), "ticker": "AAA", "model": "egarch",
                         "d1_vol": "nan", "w1_vol": 1, "m2_vol": 1, "source": "live", "logged_at": ""}])
    assert T.outcomes(log, r).empty


def test_append_log_is_append_only(tmp_path):
    p = tmp_path / "x.csv"
    rows = [{"made_on": "2026-01-02", "ticker": "AAA", "model": "egarch", "d1_vol": 1, "w1_vol": 1, "m2_vol": 1,
             "source": "live", "logged_at": "t"}]
    T.append_log(str(p), rows)
    T.append_log(str(p), rows)
    lines = p.read_text().strip().splitlines()
    assert lines[0].split(",") == C.LOG_COLS and len(lines) >= 2


def test_written_json_is_browser_safe(tmp_path):
    p = tmp_path / "a.json"
    write_json(str(p), {"a": float("nan"), "b": [1.0, float("inf")], "c": np.float64(2.5)})
    text = p.read_text()
    assert "NaN" not in text and "Infinity" not in text
    assert json.loads(text) == {"a": None, "b": [1.0, None], "c": 2.5}
    assert clean({"x": (float("-inf"),)}) == {"x": [None]}
