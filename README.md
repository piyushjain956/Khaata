# Khaata — India market dashboard

Macro + micro view of the Indian market, with a nightly Telegram report.

## How it fits together

| File | Role |
|---|---|
| `pipeline.py` | Nightly job. Downloads everything and writes small CSVs into `data/`. |
| `scanner_core.py` | The one place for indicators, the BUY/SELL rule, breadth and the backtest. |
| `dashboard.py` | Streamlit app. Only reads `data/` (plus on-demand single-stock charts). |
| `alerts.py` | Telegram report built from `data/`. |
| `market_config.py` | Index, sector, global and macro tickers. |
| `themes.py` | Hand-curated theme lists (unverified estimates). |
| `data/events.csv` | Your own calendar: add RBI policy dates, results, Fed meetings. |

## Data sources

* Yahoo Finance — prices for the Nifty 500 + theme stocks, sector/broad indices, India VIX, USD/INR, DXY, Brent, metals, global indices, fundamentals (weekly)
* NSE — Nifty 500 list, FII/DII cash flows, index P/E·P/B·dividend yield, advance/decline, Nifty put/call ratio, F&O expiries, bulk & block deals, delivery % (bhavcopy)
* FRED/OECD — India 10Y yield, call money rate, US 10Y, Fed funds, OECD leading indicator for India
* MOSPI — CPI inflation, IIP growth

Flows, valuation and PCR history start from the first pipeline run and grow each day.

## Run locally

```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python pipeline.py          # ~3 min; first run also pulls fundamentals
.venv\Scripts\streamlit run dashboard.py
```

## Your holdings and watchlist (private)

This repo is public, so holdings are never committed. Use the format in
`portfolio.example.csv` (leave `Qty` blank for watchlist rows) and put it in:

* **Your PC:** `private/portfolio.csv` (git-ignored)
* **Hosted app:** Streamlit secret `PORTFOLIO_CSV` — paste the CSV as a multi-line string; shown only after the owner password is entered
* **Telegram alerts:** GitHub secret `PORTFOLIO_CSV` — same text

## Secrets

* GitHub Actions: `TG_TOKEN`, `TG_CHAT_ID`, `PORTFOLIO_CSV` (optional)
* Streamlit Cloud: `TG_TOKEN`, `TG_CHAT_ID`, `ADMIN_PASSWORD` (Telegram buttons and holdings stay locked without it), `PORTFOLIO_CSV` (optional)

Example `.streamlit/secrets.toml`:

```toml
ADMIN_PASSWORD = "choose-something"
PORTFOLIO_CSV = """
Symbol,Qty,Buy Price,Buy Date,Stop,Note
RELIANCE,10,1250,2025-06-12,1150,
HAL,,,,,watchlist
"""
```

See `CHANGELOG.md` for everything that has been added.

## Note on NSE from GitHub Actions

NSE sometimes blocks cloud IP ranges. Every pipeline step is independent, so if
NSE refuses the Action, prices/macro still update and the NSE files keep their
last values (see "Data source status" in the app). Running `python pipeline.py`
on your own PC and pushing `data/` always works.
