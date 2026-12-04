"""Which ten stocks represent each sector.

SPDR sectors use the ten largest holdings of their Select Sector ETF, read from the daily
holdings file State Street publishes. The list is refreshed once a quarter, so a stock's
track record stays continuous between refreshes. Airlines is a fixed list (config.AIRLINES).

A refresh that fails for one sector keeps that sector's previous list, so a bad download
can never empty the site.
"""

from __future__ import annotations

import io
import json
import os
import re
import urllib.request
from datetime import date, datetime, timezone

from . import config as C

UA = "SentinelResearch/1.0 (github.com/CrunchyBoba/sentinel-live)"
# Holdings that are not common stock of a listed company.
_SKIP = re.compile(r"(CASH|FUTURE|MINI|INDEX|TREASURY|MONEY MARKET|USD|SWAP|FX )", re.I)
# Share-class words dropped when deciding whether two holdings are the same company.
_CLASS = re.compile(r"\b(CLASS|CL|SERIES)\s+[A-Z]\b|\bNON[- ]VOTING\b|\bVOTING\b", re.I)


def yahoo_symbol(ticker: str) -> str:
    """State Street writes share classes with a dot (BRK.B); Yahoo uses a dash (BRK-B)."""
    return ticker.strip().upper().replace(".", "-").replace("/", "-")


def company_key(name: str) -> str:
    return re.sub(r"[^A-Z0-9 ]", "", _CLASS.sub("", name.upper())).strip()


def parse_holdings(xlsx_bytes: bytes) -> tuple[str | None, list[dict]]:
    """Rows of (name, ticker, weight) from a SPDR holdings file, largest first, one row per company."""
    import pandas as pd

    raw = pd.read_excel(io.BytesIO(xlsx_bytes), header=None)
    as_of = None
    for _, row in raw.head(6).iterrows():
        cell = str(row.iloc[1]) if len(row) > 1 else ""
        m = re.search(r"As of (\d{1,2}-[A-Za-z]{3}-\d{4})", cell)
        if m:
            as_of = datetime.strptime(m.group(1), "%d-%b-%Y").date().isoformat()
    header = next(i for i, row in raw.iterrows() if str(row.iloc[0]).strip().lower() == "name")
    df = raw.iloc[header + 1:].copy()
    df.columns = [str(c).strip().lower() for c in raw.iloc[header]]
    df = df.dropna(subset=["ticker", "weight"])
    df["weight"] = pd.to_numeric(df["weight"], errors="coerce")
    df = df.dropna(subset=["weight"]).sort_values("weight", ascending=False)
    seen, out = set(), []
    for _, r in df.iterrows():
        name, ticker = str(r["name"]).strip(), str(r["ticker"]).strip()
        if not ticker or ticker == "-" or _SKIP.search(name) or not re.fullmatch(r"[A-Z][A-Z0-9./]{0,7}", ticker):
            continue
        key = company_key(name)
        if key in seen:                       # e.g. GOOG after GOOGL: keep the larger class only
            continue
        seen.add(key)
        out.append({"t": yahoo_symbol(ticker), "name": name.title(), "weight": round(float(r["weight"]), 3)})
    return as_of, out


def fetch_sector(etf: str) -> tuple[str | None, list[dict]]:
    url = C.SPDR_HOLDINGS_URL.format(etf=etf.lower())
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        return parse_holdings(r.read())


def load() -> dict:
    if not os.path.exists(C.UNIVERSE_FILE):
        return {}
    with open(C.UNIVERSE_FILE) as f:
        return json.load(f)


def quarter(d: date) -> str:
    return f"{d.year}-Q{(d.month - 1) // 3 + 1}"


def due(universe: dict, today: date | None = None) -> bool:
    """A refresh is due on the first run of each calendar quarter, or when any sector is missing."""
    today = today or datetime.now(timezone.utc).date()
    if not universe or set(C.SECTOR_IDS) - {s["id"] for s in universe.get("sectors", [])}:
        return True
    return universe.get("quarter") != quarter(today)


def refresh(previous: dict | None = None) -> tuple[dict, dict]:
    """Build a new universe; returns it and a per-sector status for the run summary."""
    previous = previous or {}
    prev_by_id = {s["id"]: s for s in previous.get("sectors", [])}
    today = datetime.now(timezone.utc).date()
    sectors, status = [], {}
    for s in C.SECTORS:
        entry = {"id": s["id"], "name": s["name"], "short": s["short"], "etf": s["etf"]}
        if s["etf"] is None:
            entry.update(source="fixed list", members=[{"t": t} for t in C.AIRLINES])
            status[s["id"]] = "fixed"
        else:
            try:
                as_of, rows = fetch_sector(s["etf"])
                if len(rows) < C.STOCKS_PER_SECTOR:
                    raise ValueError(f"only {len(rows)} usable holdings")
                entry.update(source=f"{s['etf']} holdings", holdings_as_of=as_of,
                             members=rows[:C.STOCKS_PER_SECTOR])
                status[s["id"]] = "refreshed"
            except Exception as exc:          # keep the last good list
                old = prev_by_id.get(s["id"])
                if not old:
                    raise RuntimeError(f"{s['etf']}: no holdings and no previous list ({exc})") from exc
                entry.update({k: old[k] for k in ("source", "holdings_as_of", "members") if k in old})
                status[s["id"]] = f"kept previous ({type(exc).__name__})"
        sectors.append(entry)
    universe = {"refreshed": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "quarter": quarter(today), "sectors": sectors}
    return universe, status


def save(universe: dict) -> None:
    os.makedirs(os.path.dirname(C.UNIVERSE_FILE), exist_ok=True)
    with open(C.UNIVERSE_FILE, "w") as f:
        json.dump(universe, f, indent=1)


def members(universe: dict, sector_id: str) -> list[str]:
    for s in universe.get("sectors", []):
        if s["id"] == sector_id:
            return [m["t"] for m in s["members"]]
    raise KeyError(sector_id)
