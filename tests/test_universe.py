import io
from datetime import date

import pytest

from sentinel import config as C
from sentinel import universe as U


def holdings_xlsx(rows):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Fund Name:", "Technology Select Sector SPDR Fund"])
    ws.append(["Ticker Symbol:", "XLK"])
    ws.append(["Holdings:", "As of 03-Dec-2026"])
    ws.append([])
    ws.append(["Name", "Ticker", "Identifier", "SEDOL", "Weight", "Sector", "Shares Held", "Local Currency"])
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_parse_holdings_orders_dedupes_and_skips():
    data = holdings_xlsx([
        ["ALPHABET INC CL C", "GOOG", "", "", 4.0, "", 1, "USD"],
        ["ALPHABET INC CL A", "GOOGL", "", "", 5.0, "", 1, "USD"],
        ["BERKSHIRE HATHAWAY INC CL B", "BRK.B", "", "", 3.0, "", 1, "USD"],
        ["SSI US GOV MONEY MARKET CLASS", "-", "", "", 0.5, "", 1, "USD"],
        ["US DOLLAR", "CASH_USD", "", "", 0.1, "", 1, "USD"],
        ["NVIDIA CORP", "NVDA", "", "", 9.0, "", 1, "USD"],
    ])
    as_of, rows = U.parse_holdings(data)
    assert as_of == "2026-12-03"
    assert [r["t"] for r in rows] == ["NVDA", "GOOGL", "BRK-B"]       # largest first, one Alphabet
    assert rows[0]["weight"] == 9.0


def test_quarter_and_due():
    assert U.quarter(date(2026, 12, 4)) == "2026-Q4"
    assert U.quarter(date(2027, 1, 1)) == "2027-Q1"
    full = {"quarter": "2026-Q4", "sectors": [{"id": s} for s in C.SECTOR_IDS]}
    assert not U.due(full, date(2026, 12, 4))
    assert U.due(full, date(2027, 1, 2))
    assert U.due({"quarter": "2026-Q4", "sectors": [{"id": "technology"}]}, date(2026, 12, 4))
    assert U.due({}, date(2026, 12, 4))


def test_committed_universe_is_consistent():
    u = U.load()
    assert [s["id"] for s in u["sectors"]] == C.SECTOR_IDS
    tickers = [m["t"] for s in u["sectors"] for m in s["members"]]
    assert len(tickers) == len(set(tickers)), "a stock is listed in two sectors"
    for s in u["sectors"]:
        assert 1 <= len(s["members"]) <= C.STOCKS_PER_SECTOR
    airlines = next(s for s in u["sectors"] if s["id"] == "airlines")
    assert [m["t"] for m in airlines["members"]] == C.AIRLINES
