# CLAUDE.md — working on Sentinel

Sentinel is a static research site (GitHub Pages, repo `CrunchyBoba/sentinel-live`) that forecasts
two-month volatility for 120 U.S. stocks: the ten largest holdings of each of the 11 Select Sector SPDR ETFs
plus ten airlines (DAL UAL AAL LUV ALK JBLU SKYW ULCC ALGT RJET). It compares the 12 sectors, shows each
stock's important recent news, runs six study models in a live Lab, tracks visitors' holdings (localStorage),
shows the airline sector on a 3D globe, and publicly scores its own forecasts. A GitHub Action re-runs daily.

Read before changing anything: `HANDOFF.md` (project history, decisions and open items), `README.md`
(how it all works), `PRODUCT.md` (what the product must and must not do), `DESIGN.md` (the visual system;
it is authoritative for look and wording).

## Pushing to `main` is publishing
- GitHub Pages serves `main` at the repo root. Every push to `main` is live within about a minute.
- The owner has asked for direct pushes to `main` (no PR) unless they say otherwise.
- The data bot commits to `main` daily. Always `git pull --rebase origin main` before you commit.
- Never commit secrets. OpenSky credentials live only in the repo secrets
  `OPENSKY_CLIENT_ID` / `OPENSKY_CLIENT_SECRET`.

## Layout
```
index.html            page shell; loads assets/* with a ?v=<date> cache-buster
assets/app.js         router + Overview, sectors / sector / stock pages, Portfolio (+ holdings), Lab, Glossary
assets/globe.js       Globe tab (airlines only); loaded before app.js. Top-level names are shared with app.js: don't reuse them
assets/styles.css     all tokens and styles (dark default, light theme)
data/                 everything the site reads (see "Data files")
pipeline/sentinel/    shared package: config (sectors, constants), universe, models, track, news, lab, output
pipeline/update_*.py  universe (quarterly), sector, news, market, lab (weekly), globe_data; check_data.py
tests/                pytest, no network
notebooks/            Colab notebook for any sector; imports pipeline/sentinel (no duplicate model code)
vendor/               Chart.js 4.4.1, MapLibre GL 5.24.0, topojson-client — bundled, no CDN
.github/workflows/daily-update.yml   the only workflow: test -> prepare -> 12 sector jobs -> publish
```
Routes: `#/stocks` (12 sectors), `#/stocks/<sector>`, `#/stocks/<sector>/<TICKER>` (old `#/stocks/DAL` redirects),
`#/portfolio/<sector>`, `#/lab`. The app loads `market.json` at start and a sector's file on demand into `DATA`.

## Data files
| File | Written by | Rule |
|---|---|---|
| `data/universe.json` | `update_universe.py` | Quarterly from SPDR holdings; airlines fixed in `config.AIRLINES`. |
| `data/sectors/<id>.json` | `update_sector.py` | Never hand-edit. Valid browser JSON only (`write_json` uses `allow_nan=False`). |
| `data/logs/<id>.csv` | `update_sector.py` | **Append-only.** A forecast is written before its outcome exists and never changed. Resetting it is a big deal: only for a proven bug, tell the owner, and only re-log "live" rows whose outcome doesn't exist yet. Airlines' log is the old `forecast_log.csv`, moved. |
| `data/news/<id>.json` | `update_news.py` | Real items only, original links; keeps 90 days. |
| `data/market.json`, `data/correlation.json` | `update_market.py` | Built from the sector and news files. |
| `data/lab.json` | `update_lab.py` | Retrained weekly. |
| `data/globe_data.json` | `update_globe_data.py` | Each source records ok / error / last_ok under `sources`. |
| `data/airports.csv` | by hand | One row per carrier × airport, with coordinates. Editing it triggers the Action. |

## Rules that matter (from PRODUCT.md / DESIGN.md)
- Risk information, never advice: no buy/sell/hold wording, no BULLISH/BEARISH-style labels unless live data backs them.
- Anything not built or not live is labelled as such ("Not live yet", "Offline", "Study module") with a dashed border. Never show invented or example values.
- The "Not financial advice" disclaimer stays visible on every page.
- Misses are shown as plainly as hits in the track record.
- After changing anything in `assets/`, bump the `?v=` value on its links in `index.html`.
- Two typefaces only (Switzer, DM Mono); no entrance animation on charts; colours come from tokens in `assets/styles.css`.

## The daily pipeline
- `sentinel/models.py`: EGARCH(1,1,1) with robust fallbacks (Student-t, last 3 years, then flat realized
  variance); the variant used is stored in `pipeline.models.egarch.robust_variant`. TimesFM-3 pinned to
  google-research/timesfm commit `e51928e`, batched across series. HMM (3 regimes), PCA. Today's bar is dropped
  while the market is open (`last_closed_day`).
- `update_sector.py`: per sector; skips when today's close is already logged; rebuilds missing days (up to 126)
  walk-forward as `reconstructed`. Scores next-day 95% range, 1-week and 2-month horizons. `TRACK_START = 2026-10-26`.
  Each sector's own equal-weight series is forecast and scored under ticker `SECTOR`.
- `update_news.py`: Yahoo Finance + Google News RSS (+ SEC 8-K when the `SEC_CONTACT` secret is set). Keyword
  categories with importance, a NOISE filter for opinion/listicle headlines, VADER + finance lexicon for tone.
  Signal per stock: tone (−1..+1) and pressure (0..1) over 30 days, half-life 7 days.
- `update_lab.py`: LR (HAR-X), ARIMA, random forest, HistGradientBoosting ("XGBoost-style"), LSTM, Transformer;
  six non-overlapping 2-month walk-forward windows; ~3 minutes on CPU.
- `update_globe_data.py`: OpenSky (key), FlightAware board, FAA NAS status, aviationweather.gov METAR, NWS
  alerts, USGS, NASA EONET, NOAA NHC, Yahoo (fuel). A failing source keeps previous data and records why.
- The workflow runs on schedule (22:30 UTC), on pushes to `pipeline/**`, `data/airports.csv` or the workflow
  file, and on demand ("force_models", "force_lab").

## Testing
- Local preview: `python -m http.server 8000` at the repo root (opening `index.html` directly can't load `data/`).
- Claude's cloud sandbox usually **cannot reach** Yahoo, OpenSky, FAA, NOAA, USGS, NASA or Hugging Face.
  Test pipeline parsing with mocked responses or stubbed `yfinance`/`timesfm3` modules, then verify the
  real run on GitHub: push (or dispatch), wait for the run, pull, and inspect `data/` and the
  `sources` / `pipeline` blocks. Step logs need auth; the committed data is the reliable check.
- Check pages in headless Chromium (Playwright is preinstalled) for console errors; the globe needs
  `--use-gl=angle --use-angle=swiftshader --enable-unsafe-swiftshader`.

## Known issues / open items (keep this list current)
- **Workflow file not yet pushed (2026-12-04):** the stored GitHub token lacks the `workflow` scope, so the new
  `.github/workflows/daily-update.yml` (matrix version) was not pushed. Until the owner updates it on GitHub, the
  old workflow runs the deleted `update_model.py` and the new data does not refresh automatically.
- Live forecasts logged before 2026-12-04 were made around 19:30 UTC from intraday prices (old cron drift). The
  pipeline now drops an unfinished bar and the cron is 22:30 UTC.
- FAA "Airport Closures" includes partial NOTAM-style closures, so the globe's FAA ring can over-flag.
- `PRODUCT.md` still describes the airline-only product in places.
- News classification is keyword-based: some opinion pieces still get through and short tickers are matched
  only in ticker form ("(T)", "$T").
- Placeholders still to build: Globe sectors other than Airlines, the fuel/operations composite in daily data,
  holdings alerts / accounts (deliberately not built).
- Ideas discussed, not started: a site chatbot (needs a small server, e.g. a Cloudflare Worker, for the API key).
