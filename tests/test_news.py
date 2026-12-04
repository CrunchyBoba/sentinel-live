from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("vaderSentiment")
from sentinel import news as N  # noqa: E402

NOW = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)


def art(title, days_ago=1, summary="", url=None):
    return {"kind": "article", "title": title, "summary": summary, "source": "Test",
            "url": url or f"https://example.com/{abs(hash(title))}",
            "published": N._iso(NOW - timedelta(days=days_ago))}


@pytest.mark.parametrize("title,cat", [
    ("Nvidia CEO Jensen Huang steps down", "leadership"),
    ("Intel hit with shareholder class action over foundry losses", "legal"),
    ("Delta reports third-quarter results, beats estimates", "earnings"),
    ("Boeing to acquire Spirit AeroSystems", "deal"),
    ("FAA grounds United flights after outage", "regulatory"),
    ("Apple shares are trading higher today", None),
])
def test_classify(title, cat):
    assert N.classify(title)[0] == cat


def test_tone_reads_finance_words():
    assert N.tone("Delta beats estimates and raises guidance") > 0.3
    assert N.tone("United sued over safety lapses") < -0.3


def test_enrich_requires_mention_and_drops_noise():
    names = ["Nvidia"]
    assert N.enrich(art("Nvidia CEO resigns"), "NVDA", names)["category"] == "leadership"
    assert N.enrich(art("AMD CEO resigns"), "NVDA", names) is None                       # other company
    assert N.enrich(art("Is Nvidia undervalued after its CEO resigned?"), "NVDA", names) is None  # opinion
    assert N.enrich(art("Nvidia shares tick up"), "NVDA", names) is None                 # no event


def test_short_tickers_need_ticker_form():
    assert not N._mentions("T-Mobile sued by regulators", "T", [])
    assert N._mentions("AT&T (T) sued by regulators", "T", [])
    assert N._mentions("Shares of $C fell after the probe", "C", [])
    assert N._mentions("Strong quarter at BRK.B", "BRK-B", [])


def test_merge_dedupes_and_expires():
    a = N.enrich(art("Nvidia CEO resigns", 2), "NVDA", ["Nvidia"])
    b = N.enrich(art("Nvidia CEO resigns", 1, url="https://other.example/x"), "NVDA", ["Nvidia"])
    old = N.enrich(art("Nvidia CEO resigns in 2020", N.KEEP_DAYS + 5), "NVDA", ["Nvidia"])
    items = N.merge([a, old], [b], NOW)
    assert len(items) == 1 and items[0]["id"] == a["id"]


def test_signal_ranges_and_decay():
    good = [N.enrich(art(f"Nvidia beats estimates, record profit {i}", 1), "NVDA", ["Nvidia"]) for i in range(3)]
    bad = [N.enrich(art(f"Nvidia sued in fraud probe {i}", 1), "NVDA", ["Nvidia"]) for i in range(3)]
    sg, sb = N.signal(good, NOW), N.signal(bad, NOW)
    assert 0 < sg["tone"] <= 1 and -1 <= sb["tone"] < 0
    assert 0 < sg["pressure"] < 1 and sg["n"] == 3
    stale = [N.enrich(art("Nvidia sued in fraud probe", 25), "NVDA", ["Nvidia"])]
    assert N.signal(stale, NOW)["pressure"] < N.signal(bad[:1], NOW)["pressure"]
    assert N.signal([], NOW) == {"tone": None, "pressure": 0.0, "n": 0, "categories": {}}
