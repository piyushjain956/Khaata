# What we added to Khaata

## What was missing (audit of the original app, 30 Nov 2026)

What the app did before, and what it lacked. Every item marked ✅ was added in Round 1 or Round 2 below.

**Broken**
- ✅ The live app scanned 5 stocks instead of 500, quietly
- ✅ Stocks with `&` in the name were skipped (M&M, M&MFIN, J&KBANK)
- ✅ The dashboard and Telegram scanner gave opposite BUY/SELL calls
- ✅ Anyone visiting the public app could send messages to your Telegram
- ✅ The backtest counted one dip many times and ignored costs
- ✅ 3Y/5Y returns used a shorter period without saying so
- ✅ Nothing was saved; every visit re-downloaded 500 stocks and kept no history

**Missing on the macro side** (the "Market Drivers" box was fixed placeholder text)
- ✅ Market mood: India VIX, large vs mid vs small caps
- ✅ Money flows: daily FII/DII
- ✅ Rates and currency: USD/INR, India 10Y vs US 10Y, call money rate, Fed funds, Dollar Index
- ✅ Inflation and growth: CPI, IIP, OECD leading indicator
- ✅ Commodities in rupees: Brent and gold in ₹
- ✅ Valuation: Nifty P/E, P/B, earnings yield vs bond yield
- ✅ Event calendar: F&O expiries, your own events file
- ⬜ RBI repo rate, GDP, PMI, GST collections (no reliable free feed; the call money rate stands in for the repo rate)

**Missing on the micro side**
- ✅ Breadth over time: % above 50/200-day averages, new highs/lows, A/D line
- ✅ Strength vs Nifty and sector rotation
- ✅ Fundamentals: P/E, P/B, ROE, debt, EPS growth, promoter holding
- ✅ Quarterly results and earnings surprises
- ✅ Delivery %, bulk and block deals, Nifty put/call ratio
- ✅ Market-cap weighted and median sector returns (were simple averages)
- ✅ Themes showed hand-typed numbers only; now with live prices and fundamentals
- ✅ Your own holdings and watchlist with alerts

## Still missing (ideas for next rounds)

- ⬜ **FII positioning in futures and options:** NSE data on open contracts by type of trader (are FIIs net long or short Nifty?), plus each stock's new-buying vs short-covering pattern and the Nifty "max pain" level
- ⬜ **Quarterly shareholding changes:** FII, mutual fund and promoter holding changes, promoter pledges, insider trades from SEBI disclosures
- ⬜ **Domestic money flows:** AMFI monthly equity inflows, SIP totals, new demat accounts
- ⬜ **More frequent economic data:** GST collections, auto sales, power demand, RBI forex reserves, bank credit growth, monsoon rainfall
- ⬜ **Long P/E history** (15–20 years from niftyindices.com) to compare today's valuation with the long-run average
- ⬜ **Signal track record:** log each day's signals and score what actually happened; backtest the SELL rule too
- ⬜ **Event-driven market alerts:** VIX spike, FII selling streak, sudden breadth surge, a sector turning "leading"
- ⬜ **IPO tracker:** subscription levels and listing gains, as a gauge of retail froth
- ⬜ **Pre-market view:** GIFT Nifty, US index futures, premium on US-listed Indian shares
- ⬜ **AI daily note:** a 5-line plain-English summary of the day sent to Telegram
- ⬜ **Past index members:** use NSE's old Nifty 500 lists so breadth and backtest results aren't flattered by today's survivors
- ⬜ **Better results data:** Yahoo has gaps in quarterly revenue/profit (YoY shows for ~43% of stocks); NSE's XBRL filings could fill them

## Round 2 — your stocks and quarterly results (30 Nov 2026)

**⭐ My Stocks tab** (holdings + watchlist, kept private)
- Portfolio value, invested amount, total P&L and today's P&L
- Each holding: P&L %, weight, return vs Nifty 50 since your buy date, signal, RSI, 200-day trend, next result date, last results
- Pie charts by stock and by industry, with a warning when one industry is more than 35% of the portfolio
- Line chart of your holdings vs Nifty 50 from your first buy date
- Watchlist rows (no quantity) with price, momentum, P/E and next results
- Alerts, most urgent first:
  - 🔴 stop-loss hit (your own stop, or 2× ATR if you left it blank)
  - 🔴 fell below the 200-day average today
  - 🔴/🟠 results just announced (profit growth, EPS beat or miss)
  - 🟠 results due within 7 days
  - 🟠 bulk/block deal in the last 3 days, or a ±5% day
  - ⚪ volume over 2.5× normal, RSI below 30 or above 75
- Stocks outside the Nifty 500 are fetched on demand, so any NSE stock works
- Holdings are never committed to the public repo. They are read from a GitHub/Streamlit secret, the git-ignored `private/portfolio.csv`, or a CSV you upload for one session

**📑 Results tab**
- Results season scorecard: how many reported, % that beat EPS estimates, median profit and revenue growth
- Upcoming results for the next 7–90 days, with each company's EPS estimate and how often it beat in its last 4 quarters
- Latest results table: revenue and profit (₹ Cr), YoY and QoQ growth, operating margin and its change, EPS vs estimate
- Industry view: median revenue and profit growth, and beat rate
- Companies that filed results on NSE in the last 5 days
- Result dates come from NSE board-meeting notices when available, otherwise Yahoo's estimate

**Elsewhere**
- 🔍 Stock tab: quarterly revenue, profit and margin chart, plus next/last result and EPS surprise
- Telegram:
  - a "My stocks" section in the report
  - an extra message on any day a 🔴 alert fires
  - a list of Nifty 500 results due in the next 7 days
- Pipeline:
  - full results refresh every week
  - daily refresh of companies that just reported
  - NSE board-meeting calendar saved

## Round 1 — fixes, data pipeline, macro and micro (30 Nov 2026)

**Bugs fixed**
- The live app scanned only 5 stocks (NSE blocked the Nifty 500 download from Streamlit Cloud). The list is now saved in the repo.
- Symbols with `&` (M&M, M&MFIN, J&KBANK) were dropped
- The dashboard and the Telegram scanner used different BUY/SELL rules; now there is one
- Anyone could send messages to your Telegram from the public app; buttons now need the owner password
- Backtest counted the same dip many times and ignored costs; now one entry per dip, net of 0.25% costs
- 3Y/5Y returns silently used a shorter period for younger stocks; now left blank
- The alert-day rule fired on both the 31st and the 1st
- The GitHub Action threw away its results; it now saves them and runs on weekdays after FII/DII data is out

**New data pipeline** (`pipeline.py`, nightly)
- Prices for the Nifty 500 plus theme stocks, 17 sector indices, broad indices, global indices
- Breadth history, backtest, fundamentals (weekly), delivery %, FII/DII flows, index P/E·P/B, advance/decline, Nifty put/call ratio, F&O expiries, bulk/block deals
- Macro from FRED (India 10Y, call money, US 10Y, Fed funds, OECD leading indicator) and MOSPI (CPI, IIP)
- If one source fails, the rest still update; status is shown in the app

**New dashboard tabs**
- 🌏 **Macro:** rates, inflation, rupee, crude in ₹, gold in ₹, VIX, global markets, and an auto-generated "what is driving the market" table
- 📊 **Market Pulse:** large vs mid vs small caps, % of stocks above 50/200-day averages, new highs vs lows, A/D line, FII/DII flows, valuation, VIX, put/call ratio
- 🔄 **Sectors:** sector return heatmap, sector rotation chart, industry returns by median and market cap
- 🔎 **Scanner:** strength vs Nifty, distance from 52-week high, delivery %, P/E, ROE, EPS growth, debt, promoter holding, with filters
- 📈 **Signals:** one rule set with backtest results and a quality gate
- 🔍 **Stock:** candle chart, moving averages, RSI, fundamentals, delivery %, deals
- 🧮 **Portfolio Builder:** fixed filters and percentile scoring
- 🔥 **Themes:** live prices and fundamentals for each theme
- 🥇 **Commodities:** in USD and ₹
- 📅 **Events & Deals:** F&O expiries, your own calendar, and bulk/block deals
