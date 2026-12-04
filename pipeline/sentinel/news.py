"""Recent, important news for every stock, and a daily news signal.

Nothing here is generated: every item is a real headline or filing with its real link,
source and date, as returned by the source. Nothing is summarised or rewritten.

Sources
  Yahoo Finance   per-ticker news feed (headline, source, time, image, link)
  Google News     RSS search on the company's name (headline, source, time, link)
  SEC EDGAR       8-K filings: the events a company must disclose (results, officer changes,
                  material agreements, acquisitions, restatements, bankruptcy). Needs the
                  SEC_CONTACT environment variable (a contact email, required by the SEC);
                  without it this source is skipped.

Each item gets a category and an importance (0 to 1) from keyword rules, and a tone
(-1 to +1) from VADER with a finance word list on top. Items with no importance category
(general market chatter that only mentions the company in passing) are dropped.

The signal, per stock, from items in the last 30 days, each weighted by importance and
by recency (half-life 7 days):
  tone      weighted average tone, -1 (bad news) to +1 (good news)
  pressure  how much important news there is, 0 (quiet) to 1 (very busy):
            1 - exp(-sum of weights / 1.5). It says nothing about direction.
"""

from __future__ import annotations

import email.utils
import hashlib
import html
import json
import math
import os
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

UA = "SentinelResearch/1.0 (github.com/CrunchyBoba/sentinel-live)"
KEEP_DAYS = 90            # items older than this leave the file
MAX_ITEMS = 30            # per stock
SIGNAL_DAYS = 30
HALF_LIFE = 7.0
PRESSURE_SCALE = 1.5
HISTORY_DAYS = 180

# (category, importance, pattern). First match wins, so the most important come first.
CATEGORIES = [
    ("bankruptcy", 1.0, r"\b(bankrupt\w*|chapter 11|insolven\w*|default(ed|s)? on)\b"),
    ("legal", 0.9, r"\b(lawsuit|sued|sues|suing|class action|probe|investigat\w*|subpoena|indict\w*|antitrust|settle(s|d|ment)?|fined?|penalt\w*|doj|ftc|sec charges|fraud|whistleblower|injunction)\b"),
    ("earnings", 0.9, r"\b(reports? (q[1-4]|quarterly|first|second|third|fourth)|q[1-4] (results|earnings|revenue|profit|sales)|quarterly (results|earnings|profit|revenue|loss)|earnings (beat|miss|report|call|results|surprise)|beats? (estimates|expectations|forecasts)|miss(es|ed)? (estimates|expectations|forecasts)|(profit|revenue|sales|earnings) (rose|fell|jump\w*|drop\w*|surge\w*|declin\w*|beat|miss\w*|warning))\b"),
    ("guidance", 0.8, r"\b(guidance|outlook|forecast(s|ed)? (raised|cut|lowered)|raises? (its )?(forecast|outlook)|cuts? (its )?(forecast|outlook)|warns?)\b"),
    ("leadership", 0.85, r"\b(ceo|cfo|coo|chair(man|woman)?|chief executive|chief financial|president) .{0,40}\b(resign\w*|step(s|ped)? down|retire\w*|depart\w*|ousted|fired|appoint\w*|named|hire[sd]?|succe\w*)\b|\b(resign\w*|steps? down|appoint\w*|named) .{0,40}\b(ceo|cfo|chief executive|chair\w*)\b"),
    ("deal", 0.8, r"\b(acquir\w*|acquisition|merger|merge[sd]?|takeover|buyout|to buy|agrees to buy|deal to (buy|acquire)|divest\w*|spin[- ]?off|stake in)\b"),
    ("regulatory", 0.75, r"\b(fda|approv\w*|recall\w*|export (ban|controls?|rules?)|tariff\w*|sanction\w*|ban(s|ned)?|grounded|faa|nhtsa|license|halt(s|ed)?)\b"),
    ("operations", 0.6, r"\b(layoffs?|job cuts|strike|outage|shortage|plant|factory|data center|contract (award|win)|wins? (a )?contract|launch(es|ed)?|unveil\w*)\b"),
    ("capital", 0.5, r"\b(buyback|repurchase|dividend|stock split|share offering|debt offering|bond sale|raises? \$|ipo)\b"),
    ("analyst", 0.4, r"\b((upgrade|downgrade)[sd]? (to|at|by)|(upgrade|downgrade)[sd]? .{0,30}\b(stock|shares|rating)|price target|initiat\w* coverage|rating (cut|raised)|(cuts|raises|lifts|lowers) (its )?(rating|price target))\b"),
]
# Opinion, valuation and listicle headlines: not events, so never kept as news.
NOISE = re.compile(r"(fair value|undervalued|overvalued|fully valued|valuation|is it time to|should you (buy|sell)|(buy|sell) now|can .{0,40}\b(stock|shares) (jump|rise|soar|double|climb)|\d+% upside|top (\d+ )?pick|drew fresh attention|trades? at a (discount|premium)|stock may be|here'?s why|why (is|are|did) .{0,40}\b(shares|stock)|industry outlook|zacks rank|stocks? to (buy|watch|own)|is .{0,40}\b(a buy|a sell)|price prediction|\b(\d+|two|three|four|five) (reasons|things|stocks)\b|better buy|millionaire|\bvs\.? |\?$)", re.I)

CATEGORY_RE = [(c, w, re.compile(p, re.I)) for c, w, p in CATEGORIES]

# 8-K item codes worth showing, with category and importance.
SEC_ITEMS = {
    "1.01": ("deal", 0.75, "Material agreement"), "1.03": ("bankruptcy", 1.0, "Bankruptcy or receivership"),
    "2.01": ("deal", 0.85, "Acquisition or disposal completed"), "2.02": ("earnings", 0.9, "Results of operations"),
    "2.05": ("operations", 0.7, "Exit or restructuring costs"), "2.06": ("earnings", 0.75, "Material impairment"),
    "3.01": ("regulatory", 0.85, "Delisting notice"), "4.02": ("legal", 0.95, "Prior financials no longer reliable"),
    "5.02": ("leadership", 0.85, "Director or officer change"),
}

# Finance words VADER misreads or lacks (VADER's scale is roughly -4..+4 per word).
FINANCE_LEXICON = {
    "beat": 2.0, "beats": 2.0, "tops": 1.5, "topped": 1.5, "exceeds": 1.5, "surpasses": 1.5, "raises": 1.2,
    "raised": 1.0, "upgrade": 2.0, "upgraded": 2.0, "upgrades": 2.0, "outperform": 1.5, "overweight": 1.0,
    "record": 1.2, "surge": 2.0, "surges": 2.0, "soar": 2.2, "soars": 2.2, "jumps": 1.8, "rally": 1.5,
    "rallies": 1.5, "gains": 1.2, "approval": 1.8, "approved": 1.8, "approves": 1.8, "buyback": 1.2,
    "dividend": 0.8, "wins": 1.5, "expands": 1.0, "growth": 1.0, "profit": 1.0, "profitable": 1.5,
    "miss": -2.0, "misses": -2.0, "missed": -2.0, "cut": -1.2, "cuts": -1.2, "lowers": -1.5, "lowered": -1.5,
    "downgrade": -2.0, "downgraded": -2.0, "downgrades": -2.0, "underperform": -1.5, "underweight": -1.0,
    "sued": -2.5, "sues": -2.2, "lawsuit": -2.5, "probe": -2.0, "investigation": -2.0, "subpoena": -2.0,
    "indicted": -3.0, "fraud": -3.2, "fined": -2.0, "penalty": -1.8, "antitrust": -1.5, "recall": -2.3,
    "recalls": -2.3, "grounded": -2.3, "halts": -2.0, "halted": -2.0, "ban": -1.8, "banned": -2.0,
    "tariff": -1.0, "tariffs": -1.0, "sanctions": -1.5, "layoffs": -1.8, "slump": -2.0, "slumps": -2.0,
    "plunge": -2.6, "plunges": -2.6, "tumbles": -2.4, "sinks": -2.0, "falls": -1.2, "drops": -1.2,
    "loss": -1.8, "losses": -1.8, "warns": -1.8, "warning": -1.6, "weak": -1.5, "weaker": -1.5,
    "bankruptcy": -3.5, "default": -2.5, "restatement": -2.5, "resigns": -1.2, "ousted": -2.0,
    "shortage": -1.5, "delay": -1.4, "delays": -1.4, "outage": -1.8, "strike": -1.3,
    "safety": 0.0, "lapses": -1.5, "volatile": -0.5, "shares": 0.0, "stock": 0.0,
}

_analyzer = None


def analyzer():
    global _analyzer
    if _analyzer is None:
        from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

        _analyzer = SentimentIntensityAnalyzer()
        _analyzer.lexicon.update(FINANCE_LEXICON)
    return _analyzer


def tone(text: str) -> float:
    return round(float(analyzer().polarity_scores(text)["compound"]), 3)


def classify(text: str) -> tuple[str | None, float]:
    for cat, w, rx in CATEGORY_RE:
        if rx.search(text):
            return cat, w
    return None, 0.0


def _get(url: str, headers: dict | None = None, timeout: int = 30, tries: int = 3) -> bytes:
    """GET with a short backoff on rate limits and server errors (Google News sends 503s in bursts)."""
    import time
    import urllib.error

    h = {"User-Agent": UA}
    h.update(headers or {})
    for k in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504) or k == tries - 1:
                raise
            time.sleep(2 * 2 ** k)
    raise RuntimeError("unreachable")


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", t.lower())[:90]


def _mentions(text: str, ticker: str, names: list[str]) -> bool:
    syms = "|".join(re.escape(x) for x in {ticker, ticker.replace("-", ".")})
    # Short tickers (T, C, O, MA, SO) are ordinary capitals in headlines: only count them
    # in ticker form, "(T)", "$T", "NYSE: T".
    rx = (rf"(\$|\(|(?i:nyse|nasdaq)\s*:\s*)({syms})\b" if len(ticker) <= 2
          else rf"\b({syms})\b")
    if re.search(rx, text):
        return True
    low = text.lower()
    return any(n and n.lower() in low for n in names)


def name_variants(info: dict, member_name: str | None) -> list[str]:
    """Short company names to match headlines against, e.g. 'Nvidia' from 'NVIDIA Corporation'."""
    raw = [info.get("shortName"), info.get("longName"), member_name]
    out = set()
    for n in raw:
        if not n:
            continue
        n = re.sub(r",?\s+(inc|incorporated|corp|corporation|co|company|holdings?|group|plc|ltd|n\.?v\.?|s\.?a\.?|the|class [a-z]|cl [a-z]|& co)\.?$", "", n.strip(), flags=re.I)
        n = re.sub(r",?\s+(inc|corp|co|holdings?|group|plc|ltd)\.?$", "", n, flags=re.I).strip()
        first = n.split()[0] if n.split() else ""
        out.add(n)
        if len(first) >= 4 and first.lower() not in {"american", "united", "general", "first", "national", "international"}:
            out.add(first)
    return sorted(out, key=len)


# --------------------------------------------------------------------------- sources
def from_yahoo(ticker: str) -> list[dict]:
    import yfinance as yf

    items = []
    for raw in yf.Ticker(ticker).get_news(count=25) or []:
        c = raw.get("content") or raw
        url = ((c.get("clickThroughUrl") or {}) or {}).get("url") or ((c.get("canonicalUrl") or {}) or {}).get("url")
        title, when = c.get("title"), c.get("pubDate") or c.get("displayTime")
        if not url or not title or not when:
            continue
        thumb = None
        for res in ((c.get("thumbnail") or {}).get("resolutions") or []):
            if res.get("tag") == "170x128" or (thumb is None and res.get("width", 9999) <= 800):
                thumb = res.get("url")
        items.append({"title": title.strip(), "summary": (c.get("summary") or "").strip()[:300], "url": url,
                      "source": ((c.get("provider") or {}).get("displayName")) or "Yahoo Finance",
                      "published": when, "image": thumb, "kind": "article", "via": "yahoo"})
    return items


def from_google(name: str) -> list[dict]:
    q = urllib.parse.quote(f'"{name}" stock when:30d')
    root = ET.fromstring(_get(f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"))
    items = []
    for it in root.iter("item"):
        title, link, pub = it.findtext("title"), it.findtext("link"), it.findtext("pubDate")
        if not title or not link or not pub:
            continue
        src = it.find("source")
        source = src.text if src is not None and src.text else ""
        if source and title.endswith(" - " + source):
            title = title[: -len(" - " + source)]
        items.append({"title": html.unescape(title).strip(), "summary": "", "url": link, "source": source or "Google News",
                      "published": _iso(email.utils.parsedate_to_datetime(pub)), "image": None,
                      "kind": "article", "via": "google"})
    return items[:25]


_CIK = None


def sec_contact() -> str | None:
    v = os.environ.get("SEC_CONTACT", "").strip()
    return v or None


def _sec_headers() -> dict:
    return {"User-Agent": f"SentinelResearch {sec_contact()}", "Accept-Encoding": "identity"}


def cik_for(ticker: str) -> int | None:
    global _CIK
    if _CIK is None:
        m = json.loads(_get("https://www.sec.gov/files/company_tickers.json", _sec_headers()))
        _CIK = {v["ticker"].upper(): int(v["cik_str"]) for v in m.values()}
    return _CIK.get(ticker.upper()) or _CIK.get(ticker.upper().replace("-", "."))


def from_sec(ticker: str, since_days: int = KEEP_DAYS) -> list[dict]:
    cik = cik_for(ticker)
    if not cik:
        return []
    s = json.loads(_get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json", _sec_headers()))
    r = s.get("filings", {}).get("recent", {})
    cutoff = (datetime.now(timezone.utc) - timedelta(days=since_days)).date().isoformat()
    items = []
    for i, form in enumerate(r.get("form", [])):
        if form != "8-K" or r["filingDate"][i] < cutoff:
            continue
        codes = [c.strip() for c in (r.get("items", [""] * (i + 1))[i] or "").split(",") if c.strip()]
        hits = [SEC_ITEMS[c] for c in codes if c in SEC_ITEMS]
        if not hits:
            continue
        cat, imp, _ = max(hits, key=lambda h: h[1])
        acc = r["accessionNumber"][i]
        url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{r['primaryDocument'][i]}"
        items.append({"title": "8-K: " + "; ".join(h[2] for h in hits), "summary": "", "url": url,
                      "source": "SEC EDGAR", "published": r["filingDate"][i] + "T00:00:00Z", "image": None,
                      "kind": "filing", "via": "sec", "category": cat, "importance": imp,
                      "items": codes})
    return items


# --------------------------------------------------------------------------- per stock
def item_id(it: dict) -> str:
    return hashlib.sha1((it["url"] if it["kind"] == "filing" else _norm_title(it["title"])).encode()).hexdigest()[:12]


def enrich(it: dict, ticker: str, names: list[str]) -> dict | None:
    """Add category, importance and tone; None if the item isn't about this company or isn't important."""
    text = f"{it['title']}. {it.get('summary', '')}"
    if it["kind"] == "article":
        if not _mentions(it["title"], ticker, names) and not _mentions(it.get("summary", ""), ticker, names):
            return None
        if NOISE.search(it["title"]):
            return None
        cat, imp = classify(text)
        if cat is None:
            return None
        it.update(category=cat, importance=imp)
    it["tone"] = tone(text) if it["kind"] == "article" else 0.0
    it["id"] = item_id(it)
    return it


def merge(previous: list[dict], fresh: list[dict], now: datetime) -> list[dict]:
    """Keep earlier items (sources only show the latest few), add new ones, drop old and duplicates."""
    cutoff = _iso(now - timedelta(days=KEEP_DAYS))
    by_id = {it["id"]: it for it in previous if it.get("published", "") >= cutoff}
    titles = {_norm_title(it["title"]) for it in by_id.values()}
    for it in fresh:
        if it["id"] in by_id or (it["kind"] == "article" and _norm_title(it["title"]) in titles):
            continue
        by_id[it["id"]] = it
        titles.add(_norm_title(it["title"]))
    items = sorted(by_id.values(), key=lambda x: x["published"], reverse=True)
    # keep the most important within the cap, newest first among equals
    if len(items) > MAX_ITEMS:
        keep = sorted(items, key=lambda x: (x.get("importance", 0), x["published"]), reverse=True)[:MAX_ITEMS]
        items = sorted(keep, key=lambda x: x["published"], reverse=True)
    return items


def signal(items: list[dict], now: datetime) -> dict:
    cutoff = now - timedelta(days=SIGNAL_DAYS)
    tw, ws, n, cats = 0.0, 0.0, 0, {}
    for it in items:
        when = datetime.fromisoformat(it["published"].replace("Z", "+00:00"))
        if when < cutoff:
            continue
        age = max(0.0, (now - when).total_seconds() / 86400)
        w = it.get("importance", 0) * 0.5 ** (age / HALF_LIFE)
        ws += w
        tw += w * it.get("tone", 0.0) if it["kind"] == "article" else 0.0
        n += 1
        cats[it["category"]] = cats.get(it["category"], 0) + 1
    art_w = sum(it.get("importance", 0) * 0.5 ** (max(0.0, (now - datetime.fromisoformat(it["published"].replace("Z", "+00:00"))).total_seconds() / 86400) / HALF_LIFE)
                for it in items if it["kind"] == "article" and datetime.fromisoformat(it["published"].replace("Z", "+00:00")) >= cutoff)
    return {"tone": round(tw / art_w, 3) if art_w > 0 else None,
            "pressure": round(1 - math.exp(-ws / PRESSURE_SCALE), 3),
            "n": n, "categories": cats}
