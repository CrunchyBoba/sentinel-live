# Sentinel — Risk Intelligence

Built on data. Tested against outcomes.

A static website (GitHub Pages) that forecasts volatility over the next ~2 months for **120 U.S. stocks**: the
ten largest holdings of each of the eleven Select Sector SPDR ETFs (one per S&P 500 sector) plus the ten major
airlines. It compares the twelve sectors, collects each company's important recent news, runs six textbook
study models next to the production ones in a live **Lab**, tracks a visitor's own holdings, shows the airline
sector on a 3D globe, and keeps an honest **track record** of every forecast. A GitHub Action updates
everything after every trading day.

Sections: **Overview, Stocks (sectors → sector → stock), Portfolio (incl. Your holdings), Globe, Lab, Glossary.**

*Not financial advice. Sentinel is an investment-research and education project.*

---

## What's in the repository

```
index.html                     the page GitHub Pages serves from the top level
README.md  DESIGN.md  PRODUCT.md  HANDOFF.md  CLAUDE.md

assets/                        the website's own code
  app.js                       router and every page: Overview, sectors, sector, stock, Portfolio, Lab, Glossary
  globe.js                     the 3D globe (airlines)
  styles.css                   all colours, fonts and layout

data/                          everything the site reads (all written by the pipeline unless noted)
  universe.json                the 120 stocks by sector (SPDR holdings, refreshed quarterly)
  market.json                  every sector's forecast, regime, news signal; every stock's summary; S&P 500 regime
  correlation.json             return correlation across all 120 stocks (last 120 trading days)
  sectors/<id>.json            one sector: prices, forecasts, regimes, PCA, company facts, track record
  logs/<id>.csv                every forecast ever made for that sector, append-only
  news/<id>.json               recent important news per stock, with the tone / pressure signal
  lab.json                     the six study models: forecasts, walk-forward backtest, explanations
  globe_data.json              flights, delays, weather, hazards, fuel
  airports.csv                 each airline's hubs and airports (edit by hand)
  world-110m.json              world outline for the globe

pipeline/                      the code the daily Action runs
  sentinel/                    shared package: config, universe, models, track, news, lab, output
  update_universe.py           stock lists from SPDR holdings (quarterly)
  update_sector.py             one sector: EGARCH, TimesFM, HMM, PCA, logging and scoring
  update_news.py               one sector's news (Yahoo Finance, Google News, SEC 8-K filings)
  update_market.py             market.json and correlation.json
  update_lab.py                the Lab's study models (weekly)
  update_globe_data.py         globe layers
  check_data.py                fails the run if any data file isn't valid browser JSON
  requirements.txt  requirements-light.txt

tests/                         pytest, no network: python -m pytest tests
notebooks/Sentinel_Volatility_Models.ipynb    Colab notebook for any sector; imports pipeline/sentinel
vendor/                        Chart.js, MapLibre, topojson-client, bundled (no CDN)
.github/workflows/daily-update.yml
```

## How it updates (nothing to do by hand)

The **Daily update** Action runs after the U.S. close (22:30 UTC):

1. **test** runs the unit tests; **prepare** refreshes the stock lists on the first run of each quarter.
2. **sector**, twelve jobs in parallel, one per sector: downloads prices, re-fits EGARCH, runs TimesFM-3 (alone
   and with the sector), the HMM regimes and PCA, appends today's forecasts to `data/logs/<id>.csv`, scores
   every past forecast whose outcome is now known, then collects the sector's news.
   A stock that joins a sector gets ~6 months of history rebuilt walk-forward (logged as "reconstructed").
3. **publish** builds `market.json` and `correlation.json`, retrains the Lab's study models once a week,
   refreshes the globe, checks every data file, and commits `data/`. Pages republishes a minute later.

Today's bar is ignored while the market is still open, so a forecast is never made from an intraday price.
On weekends and holidays there's no new close and the model step skips itself.

**Run it now:** repository → **Actions** → **Daily update** → **Run workflow**. Tick *Re-run the models* to
recompute even if today's close is already logged, or *Retrain the Lab* to retrain the study models now.
**Change the time or frequency:** edit the `cron` line in `.github/workflows/daily-update.yml`.

If one source fails (a website is down, an API changes), the others still update, the previous values are kept,
and the Globe's "Where this data comes from" list says which source failed and when it last worked.

### Settings the Action needs (already done)
- **Settings → Actions → General → Workflow permissions → Read and write**, so it can commit data.
- Repository secrets `OPENSKY_CLIENT_ID` and `OPENSKY_CLIENT_SECRET` for flights.
- Repository secret `SEC_CONTACT`: a contact email, which the SEC requires from automated clients. Without it,
  SEC 8-K filings are skipped and news comes from Yahoo Finance and Google News only. Every other source is keyless.

## The track record

Every forecast is written to `data/logs/<sector>.csv` **before** its outcome exists and is never edited afterwards.
Each stock page then scores the three models at three horizons:

| Horizon | Question | What "good" looks like |
|---|---|---|
| Next day | Did the next day's move land inside the forecast's 95% range? | About 95 in 100 inside. Far fewer = underestimating risk; nearly all = overestimating. |
| 1 week | Forecast volatility vs actual volatility over the next 5 trading days | Small average miss, bias near zero |
| 2 months | Forecast volatility vs actual over the next 42 trading days (the model's real target) | Small average miss, bias near zero |

The record starts with about six months **reconstructed walk-forward** (each day re-run using only prices
available that day), followed by **live** forecasts logged by the daily run. The site labels which is which, and
reports both the full history and the results since **Oct 26, 2026**.

## Preview locally

Browsers block a page from reading local data files, so run a small server:

```bash
python -m http.server 8000      # then open http://localhost:8000
```

To run the pipeline yourself: `pip install torch --index-url https://download.pytorch.org/whl/cpu`,
`pip install -r pipeline/requirements.txt`, then `python pipeline/update_sector.py --all`,
`python pipeline/update_news.py --all`, `python pipeline/update_market.py`, `python pipeline/update_lab.py --force`
and `python pipeline/update_globe_data.py` (flights need the two OpenSky variables set). Set `SENTINEL_DATA` to
another folder to write somewhere other than `data/`.

## Customizing

- **An airline's network:** edit `data/airports.csv` in Excel or Google Sheets (carrier, IATA and ICAO codes,
  role, name, city, country, lat, lon). The Action re-runs on save.
- **Sectors, airlines list, model settings** (horizon, simulations, windows): `pipeline/sentinel/config.py`.
- **News categories, noise filter, finance word list:** `pipeline/sentinel/news.py`.
- **Colours / fonts:** the tokens at the top of `assets/styles.css`; rules in `DESIGN.md`.
- **Glossary terms:** the `GLOSSARY` array in `assets/app.js`.
- **After changing anything in `assets/`:** update the `?v=` date on its links in `index.html`, so returning visitors get the new files straight away.

## Placeholders (labelled on the site)

- Globe: only the Airlines sector is live; the others are shown as **Offline**.
- Fuel / operations scores on airline stock pages appear only once they reach the daily data.

## Notes

- Flight positions are a **daily snapshot**, not a continuous live feed.
- TimesFM-3 weights are licensed for research and non-commercial use.
- SkyWest and Republic fly for several airlines at once, so their flights aren't attributed to a carrier; both are
  modelled on the Stocks pages but not drawn on the globe.
- News items are real headlines and filings with their original links; Sentinel never writes or summarises them.
