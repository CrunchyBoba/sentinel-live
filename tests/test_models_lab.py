import math

import numpy as np
import pandas as pd
import pytest

from sentinel import config as C


def test_last_closed_day_drops_intraday_bar():
    from sentinel.models import last_closed_day
    idx = pd.DatetimeIndex(["2026-12-03", "2026-12-04"])
    ny = "America/New_York"
    assert last_closed_day(idx, pd.Timestamp("2026-12-04 14:00", tz=ny)) == idx[0]
    assert last_closed_day(idx, pd.Timestamp("2026-12-04 17:00", tz=ny)) == idx[1]
    assert last_closed_day(idx, pd.Timestamp("2026-12-05 09:00", tz=ny)) == idx[1]


def test_lab_target_uses_only_the_future_and_features_only_the_past():
    from sentinel import lab as L
    rng = np.random.default_rng(0)
    idx = pd.bdate_range("2024-01-01", periods=200)
    r = pd.DataFrame(rng.normal(0, 1, (200, 2)), index=idx, columns=["AAA", "BBB"])
    f, target = L.build_panel(r, {"AAA": "x", "BBB": "x"}, pd.Series(rng.normal(0, 1, 200), index=idx))
    t = 100
    fut = r["AAA"].iloc[t + 1:t + 1 + C.HORIZON]
    assert math.exp(target["AAA"].iloc[t]) == pytest.approx(math.sqrt((fut ** 2).mean() * C.TRADING_DAYS))
    assert target["AAA"].iloc[-C.HORIZON:].isna().all()          # outcome not known yet
    # changing the future must not change today's features
    r2 = r.copy()
    r2.iloc[t + 1:] *= 5
    f2, _ = L.build_panel(r2, {"AAA": "x", "BBB": "x"}, pd.Series(rng.normal(0, 1, 200), index=idx))
    for k in ("vol_5d", "vol_22d", "vol_66d", "return_22d"):
        assert f[k]["AAA"].iloc[t] == pytest.approx(f2[k]["AAA"].iloc[t])
