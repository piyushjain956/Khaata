"""Nightly data pipeline. Run after the NSE close (GitHub Action or locally):

    python pipeline.py            # everything
    python pipeline.py --skip-fundamentals

Writes small CSV/JSON files into data/. The dashboard only reads these files,
so it loads instantly and never depends on NSE accepting cloud requests.
Every step is independent: if one source fails, the others still update and
the previous file for the failed source is kept. Status goes into data/meta.json.
"""
from __future__ import annotations

import argparse
import io
import json
import time as _time
import traceback
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import requests
import yfinance as yf

import scanner_core as sc
from market_config import FRED_SERIES, VALUATION_INDICES, all_market_tickers
from themes import theme_symbols

DATA = sc.DATA
DATA.mkdir(exist_ok=True)
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
STATUS: dict[str, str] = {}


def step(name):
    """Decorator: run a step, record ok/error, never let one failure stop the run."""
    def wrap(fn):
        def inner(*a, **k):
            t0 = _time.time()
            try:
                res = fn(*a, **k)
                STATUS[name] = f"ok ({_time.time() - t0:.0f}s)"
                print(f"[ok] {name}")
                return res
            except Exception as exc:  # noqa: BLE001
                STATUS[name] = f"error: {exc}"[:300]
                print(f"[FAIL] {name}: {exc}")
                traceback.print_exc()
                return None
        return inner
    return wrap


# ---------------------------------------------------------------------------
# NSE session helper (NSE needs a cookie from the homepage first)
# ---------------------------------------------------------------------------
_nse = None


def nse_get(url: str, referer: str = "https://www.nseindia.com/") -> requests.Response:
    global _nse
    if _nse is None:
        _nse = requests.Session()
        _nse.headers.update({"User-Agent": UA, "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9"})
        _nse.get("https://www.nseindia.com/option-chain", timeout=20)
    r = _nse.get(url, headers={"Referer": referer}, timeout=30)
    r.raise_for_status()
    return r


def append_dedupe(path, new: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
    if path.exists():
        old = pd.read_csv(path)
        new = pd.concat([old, new], ignore_index=True)
    new = new.drop_duplicates(subset=keys, keep="last")
    new.to_csv(path, index=False)
    return new


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------
@step("universe")
def refresh_universe():
    r = requests.get("https://archives.nseindia.com/content/indices/ind_nifty500list.csv",
                     headers={"User-Agent": UA}, timeout=30)
    r.raise_for_status()
    df = pd.read_csv(io.StringIO(r.text))
    if len(df) < 450 or "Symbol" not in df:
        raise ValueError(f"Unexpected Nifty 500 file ({len(df)} rows)")
    df.to_csv(sc.UNIVERSE_FILE, index=False)


def _download(tickers: list[str], period: str) -> dict[str, pd.DataFrame]:
    out: dict[str, pd.DataFrame] = {}
    for i in range(0, len(tickers), 60):
        chunk = tickers[i:i + 60]
        data = yf.download(chunk, period=period, interval="1d", group_by="ticker",
                           progress=False, threads=True, auto_adjust=True)
        for t in chunk:
            try:
                d = data[t] if isinstance(data.columns, pd.MultiIndex) else data
                d = d.dropna(subset=["Close"])
                if not d.empty:
                    out[t] = d
            except KeyError:
                pass
    # Retry misses one by one (Yahoo's shared cache sometimes locks under threads).
    for t in [t for t in tickers if t not in out]:
        try:
            d = yf.download(t, period=period, interval="1d", progress=False,
                            threads=False, auto_adjust=True)
            if isinstance(d.columns, pd.MultiIndex):
                d.columns = d.columns.get_level_values(0)
            d = d.dropna(subset=["Close"])
            if not d.empty:
                out[t] = d
        except Exception:
            pass
    return {t: sc.drop_incomplete_today(d) for t, d in out.items()}


@step("market indices & macro prices")
def market_prices():
    tickers = all_market_tickers()
    raw = _download(sorted(set(tickers.values())), "5y")
    closes = pd.DataFrame({name: raw[t]["Close"] for name, t in tickers.items() if t in raw})
    closes.index = pd.to_datetime(closes.index).tz_localize(None).normalize()
    closes = closes.groupby(level=0).last().sort_index()
    closes.index.name = "Date"
    closes.round(4).to_csv(DATA / "indices.csv")
    missing = [n for n, t in tickers.items() if t not in raw]
    if missing:
        STATUS["market indices missing"] = ", ".join(missing)
    return closes


@step("stock prices & scan")
def stocks_and_scan(bench_close: pd.Series | None):
    uni = sc.load_universe()
    extra = sorted(theme_symbols() - set(uni["Symbol"]))
    symbols = list(uni["Symbol"]) + extra
    raw = _download([sc.yahoo_symbol(s) for s in symbols], "6y")
    history = {s: raw[sc.yahoo_symbol(s)] for s in symbols if sc.yahoo_symbol(s) in raw}

    rows = []
    for s, df in history.items():
        rec = sc.summarize_stock(s, df, bench_close)
        if rec:
            rows.append(rec)
    scan = pd.DataFrame(rows)
    meta = uni.set_index("Symbol")
    scan["Company"] = scan["Symbol"].map(meta["Company"])
    scan["Industry"] = scan["Symbol"].map(meta["Industry"]).fillna("Theme (outside Nifty 500)")
    scan["In Nifty 500"] = scan["Symbol"].isin(meta.index)
    STATUS["stocks scanned"] = f"{len(scan)} of {len(symbols)}"
    missing = sorted(set(symbols) - set(history))
    if missing:
        STATUS["stocks missing"] = ", ".join(missing[:40])
    return scan, history


@step("breadth history")
def breadth(history: dict[str, pd.DataFrame], nifty500: set[str]):
    closes = pd.DataFrame({s: d["Close"] for s, d in history.items() if s in nifty500})
    closes.index = pd.to_datetime(closes.index).tz_localize(None).normalize()
    closes = closes.groupby(level=0).last()
    b = sc.breadth_history(closes)
    b.to_csv(DATA / "breadth.csv")


@step("backtest")
def backtest(history: dict[str, pd.DataFrame], bench_close: pd.Series, nifty500: set[str]):
    bt = sc.backtest_universe({s: d for s, d in history.items() if s in nifty500}, bench_close)
    parts = []
    for group in (None, "STRONG BUY", "WEAK BUY"):
        s = sc.summarize_backtest(bt, group)
        s.insert(0, "group", group or "ALL RSI<40 ENTRIES")
        parts.append(s)
    summary = pd.concat(parts, ignore_index=True)
    summary.round(3).to_csv(DATA / "backtest_summary.csv", index=False)
    if not bt.empty:
        bt.tail(300).round(3).to_csv(DATA / "backtest_recent_trades.csv", index=False)


@step("delivery % (NSE bhavcopy)")
def delivery(trading_days: list[pd.Timestamp], keep_symbols: set[str] | None = None):
    path = DATA / "delivery.csv"
    have = set(pd.read_csv(path)["Date"]) if path.exists() else set()
    frames = []
    for d in trading_days[-25:]:
        ds = d.strftime("%Y-%m-%d")
        if ds in have:
            continue
        url = f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{d.strftime('%d%m%Y')}.csv"
        try:
            r = nse_get(url)
        except Exception:
            continue
        df = pd.read_csv(io.StringIO(r.text))
        df.columns = [c.strip() for c in df.columns]
        df = df[df["SERIES"].str.strip() == "EQ"]
        if keep_symbols:
            df = df[df["SYMBOL"].str.strip().isin(keep_symbols)]
        df = pd.DataFrame({
            "Date": ds,
            "Symbol": df["SYMBOL"].str.strip(),
            "Deliv %": pd.to_numeric(df["DELIV_PER"], errors="coerce"),
            "Turnover Lacs": pd.to_numeric(df["TURNOVER_LACS"], errors="coerce"),
        })
        frames.append(df)
    if not frames and not path.exists():
        raise RuntimeError("No bhavcopy files could be downloaded")
    allp = pd.concat(([pd.read_csv(path)] if path.exists() else []) + frames, ignore_index=True)
    keep_dates = sorted(allp["Date"].unique())[-25:]
    if keep_symbols:
        allp = allp[allp["Symbol"].isin(keep_symbols)]
    allp = allp[allp["Date"].isin(keep_dates)].drop_duplicates(["Date", "Symbol"], keep="last")
    allp.to_csv(path, index=False)
    STATUS["delivery days stored"] = str(len(keep_dates))


@step("FII/DII flows")
def flows():
    j = nse_get("https://www.nseindia.com/api/fiidiiTradeReact").json()
    rows = [{
        "Date": str(pd.to_datetime(x["date"], format="%d-%b-%Y").date()),
        "Category": "FII" if "FII" in x["category"] else "DII",
        "Buy Cr": float(x["buyValue"]), "Sell Cr": float(x["sellValue"]), "Net Cr": float(x["netValue"]),
    } for x in j]
    append_dedupe(DATA / "flows.csv", pd.DataFrame(rows), ["Date", "Category"])


@step("index valuation & market A/D")
def valuation():
    j = nse_get("https://www.nseindia.com/api/allIndices").json()
    date = None
    rows = []
    for x in j["data"]:
        if x["index"] in VALUATION_INDICES:
            date = str(pd.to_datetime(x.get("previousDay") or datetime.now(), format="%d-%b-%Y").date()) if date is None else date
            rows.append({"Index": x["index"], "Last": x["last"],
                         "PE": pd.to_numeric(x.get("pe"), errors="coerce"),
                         "PB": pd.to_numeric(x.get("pb"), errors="coerce"),
                         "DivYield": pd.to_numeric(x.get("dy"), errors="coerce")})
    # 'timestamp' is the session the values belong to.
    ts = pd.to_datetime(j.get("timestamp"), errors="coerce")
    date = str(ts.date()) if pd.notna(ts) else date
    v = pd.DataFrame(rows)
    v.insert(0, "Date", date)
    append_dedupe(DATA / "valuation.csv", v, ["Date", "Index"])
    ad = pd.DataFrame([{"Date": date, "Advances": int(j.get("advances", 0)),
                        "Declines": int(j.get("declines", 0)), "Unchanged": int(j.get("unchanged", 0))}])
    append_dedupe(DATA / "market_ad.csv", ad, ["Date"])


@step("Nifty put/call ratio")
def pcr():
    info = nse_get("https://www.nseindia.com/api/option-chain-contract-info?symbol=NIFTY",
                   "https://www.nseindia.com/option-chain").json()
    expiries = info["expiryDates"]
    pd.DataFrame({"Expiry": [str(pd.to_datetime(e, format="%d-%b-%Y").date()) for e in expiries]}) \
        .to_csv(DATA / "expiries.csv", index=False)
    j = nse_get(f"https://www.nseindia.com/api/option-chain-v3?type=Indices&symbol=NIFTY&expiry={expiries[0]}",
                "https://www.nseindia.com/option-chain").json()
    ce, pe = j["filtered"]["CE"]["totOI"], j["filtered"]["PE"]["totOI"]
    ts = pd.to_datetime(j["records"].get("timestamp"), errors="coerce")
    date = str(ts.date()) if pd.notna(ts) else str(datetime.now(sc.IST).date())
    row = pd.DataFrame([{"Date": date, "Expiry": expiries[0], "Call OI": ce, "Put OI": pe,
                         "PCR": round(pe / ce, 3) if ce else np.nan,
                         "Underlying": j["records"].get("underlyingValue")}])
    append_dedupe(DATA / "pcr.csv", row, ["Date"])


@step("bulk & block deals")
def deals():
    j = nse_get("https://www.nseindia.com/api/snapshot-capital-market-largedeal").json()
    frames = []
    for key, kind in (("BULK_DEALS_DATA", "Bulk"), ("BLOCK_DEALS_DATA", "Block")):
        d = pd.DataFrame(j.get(key) or [])
        if not d.empty:
            d["Type"] = kind
            frames.append(d)
    if frames:
        d = pd.concat(frames, ignore_index=True)
        d = d.rename(columns={"date": "Date", "symbol": "Symbol", "name": "Company", "clientName": "Client",
                              "buySell": "Side", "qty": "Qty", "watp": "Avg Price"})
        d["Qty"] = pd.to_numeric(d["Qty"], errors="coerce")
        d["Avg Price"] = pd.to_numeric(d["Avg Price"], errors="coerce")
        d["Value Cr"] = (d["Qty"] * d["Avg Price"] / 1e7).round(2)
        cols = ["Date", "Type", "Symbol", "Company", "Client", "Side", "Qty", "Avg Price", "Value Cr"]
        d = d[[c for c in cols if c in d]]
        d["Date"] = pd.to_datetime(d["Date"], format="%d-%b-%Y", errors="coerce").dt.date.astype(str)
        all_d = append_dedupe(DATA / "deals.csv", d, ["Date", "Type", "Symbol", "Client", "Side", "Qty"])
        cutoff = str((datetime.now() - timedelta(days=60)).date())
        all_d[all_d["Date"] >= cutoff].to_csv(DATA / "deals.csv", index=False)


@step("FRED macro")
def fred():
    frames = []
    for sid, label in FRED_SERIES.items():
        # FRED resets connections from the `requests` library's TLS client, so use urllib.
        url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&cosd=2015-01-01"
        text = None
        for attempt in range(3):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "khaata-pipeline/1.0"})
                with urllib.request.urlopen(req, timeout=60) as resp:
                    text = resp.read().decode("utf-8")
                break
            except OSError:
                if attempt == 2:
                    raise
                _time.sleep(5)
        d = pd.read_csv(io.StringIO(text))
        d.columns = ["Date", "Value"]
        d["Value"] = pd.to_numeric(d["Value"], errors="coerce")
        d = d.dropna()
        d = d[d["Date"] >= "2015-01-01"]
        d.insert(0, "Series", sid)
        d.insert(1, "Label", label)
        frames.append(d)
    pd.concat(frames).to_csv(DATA / "macro_fred.csv", index=False)


@step("MOSPI CPI & IIP")
def mospi():
    frames = []
    urls = {
        "CPI inflation % (YoY, combined)": (
            "https://api.mospi.gov.in/api/cpi/getCPIIndex?base_year=2012&series=Current&level=Group"
            "&state_code=99&group_code=0&sector_code=3&Format=JSON&limit=200", "inflation"),
        "IIP growth % (YoY, general)": (
            "https://api.mospi.gov.in/api/iip/getIIPMonthly?base_year=2011-12&type=General&Format=JSON&limit=200",
            "growth_rate"),
    }
    for label, (url, field) in urls.items():
        r = requests.get(url, headers={"User-Agent": UA}, timeout=40)
        r.raise_for_status()
        d = pd.DataFrame(r.json().get("data") or [])
        if d.empty:
            continue
        if "category" in d:
            d = d[d["category"].fillna("General") == "General"]
        d["Date"] = pd.to_datetime(d["month"] + " " + d["year"].astype(str), format="%B %Y", errors="coerce")
        d = pd.DataFrame({"Series": label, "Date": d["Date"].dt.date.astype(str),
                          "Value": pd.to_numeric(d[field], errors="coerce")}).dropna()
        frames.append(d.drop_duplicates("Date").sort_values("Date"))
    if not frames:
        raise RuntimeError("MOSPI returned no data")
    pd.concat(frames).to_csv(DATA / "macro_mospi.csv", index=False)


FUND_FIELDS = {
    "marketCap": "Market Cap Cr", "trailingPE": "PE", "forwardPE": "Fwd PE", "priceToBook": "PB",
    "returnOnEquity": "ROE %", "debtToEquity": "Debt/Equity", "earningsGrowth": "EPS Growth %",
    "revenueGrowth": "Revenue Growth %", "profitMargins": "Net Margin %", "dividendYield": "Div Yield %",
    "heldPercentInsiders": "Promoter/Insider %", "heldPercentInstitutions": "Institutions %",
}


@step("fundamentals (weekly)")
def fundamentals(symbols: list[str], force: bool = False):
    path = DATA / "fundamentals.csv"
    if path.exists() and not force:
        age = datetime.now() - datetime.fromtimestamp(path.stat().st_mtime)
        old = pd.read_csv(path)
        if age < timedelta(days=6) and len(set(symbols) - set(old["Symbol"])) < 10:
            STATUS["fundamentals (weekly)"] = "skipped (fresh)"
            return

    def one(sym):
        try:
            info = yf.Ticker(sc.yahoo_symbol(sym)).info
        except Exception:
            return None
        rec = {"Symbol": sym}
        for k, label in FUND_FIELDS.items():
            v = info.get(k)
            rec[label] = float(v) if isinstance(v, (int, float)) else np.nan
        return rec

    with ThreadPoolExecutor(max_workers=6) as ex:
        rows = [r for r in ex.map(one, symbols) if r]
    df = pd.DataFrame(rows)
    df["Market Cap Cr"] = df["Market Cap Cr"] / 1e7
    for c in ["ROE %", "EPS Growth %", "Revenue Growth %", "Net Margin %",
              "Promoter/Insider %", "Institutions %"]:
        df[c] = df[c] * 100
    df["Updated"] = str(datetime.now(sc.IST).date())
    df.round(2).to_csv(path, index=False)
    STATUS["fundamentals rows"] = str(len(df))


@step("board meetings (NSE results calendar)")
def board_meetings():
    j = nse_get("https://www.nseindia.com/api/event-calendar").json()
    d = pd.DataFrame(j)
    if d.empty:
        return
    d = d.rename(columns={"symbol": "Symbol", "company": "Company", "purpose": "Purpose",
                          "bm_desc": "Details", "date": "Date"})
    d["Date"] = pd.to_datetime(d["Date"], format="%d-%b-%Y", errors="coerce").dt.date.astype(str)
    allm = append_dedupe(DATA / "board_meetings.csv", d[["Date", "Symbol", "Company", "Purpose", "Details"]],
                         ["Date", "Symbol", "Purpose"])
    cutoff = str((datetime.now() - timedelta(days=30)).date())
    allm[allm["Date"] >= cutoff].sort_values("Date").to_csv(DATA / "board_meetings.csv", index=False)


@step("recent result filings (NSE)")
def recent_filings() -> set[str]:
    """Symbols that filed quarterly results on NSE in the last 5 days."""
    j = nse_get("https://www.nseindia.com/api/corporates-financial-results?index=equities&period=Quarterly").json()
    d = pd.DataFrame(j)
    if d.empty:
        return set()
    d["Filed"] = pd.to_datetime(d["broadCastDate"], format="%d-%b-%Y %H:%M:%S", errors="coerce")
    d = d[d["Filed"] >= pd.Timestamp.now() - pd.Timedelta(days=5)]
    out = d[["Filed", "symbol", "companyName", "toDate", "consolidated", "audited"]].rename(columns={
        "symbol": "Symbol", "companyName": "Company", "toDate": "Period End",
        "consolidated": "Basis", "audited": "Audited"})
    out.sort_values("Filed", ascending=False).to_csv(DATA / "recent_filings.csv", index=False)
    return set(out["Symbol"])


@step("quarterly results")
def quarterly_results(symbols: list[str], recent: set[str], force: bool = False):
    """Full refresh weekly; in between, refresh only stocks that just reported."""
    from results import fetch_results

    spath, hpath = DATA / "results.csv", DATA / "results_quarters.csv"
    old_s = pd.read_csv(spath) if spath.exists() else pd.DataFrame(columns=["Symbol"])
    old_h = pd.read_csv(hpath) if hpath.exists() else pd.DataFrame(columns=["Symbol"])
    full = force or not spath.exists() or \
        datetime.now() - datetime.fromtimestamp(spath.stat().st_mtime) > timedelta(days=6)
    if full:
        todo = symbols
    else:
        today = str(datetime.now(sc.IST).date())
        week_ago = str((datetime.now() - timedelta(days=4)).date())
        due = set()
        if "Next Result" in old_s:
            due = set(old_s[(old_s["Next Result"] >= week_ago) & (old_s["Next Result"] <= today)]["Symbol"])
        todo = sorted((recent | due | (set(symbols) - set(old_s["Symbol"]))) & set(symbols))
    if not todo:
        STATUS["quarterly results"] = "nothing new"
        return

    def one(sym):
        try:
            return fetch_results(sym, sc.yahoo_symbol(sym))
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=6) as ex:
        got = [r for r in ex.map(one, todo) if r]
    new_s = pd.DataFrame([g[0] for g in got])
    new_h = pd.concat([g[1] for g in got if not g[1].empty], ignore_index=True) if got else pd.DataFrame()
    done = set(new_s["Symbol"]) if not new_s.empty else set()
    s = pd.concat([old_s[~old_s["Symbol"].isin(done)], new_s], ignore_index=True)
    h = pd.concat([old_h[~old_h["Symbol"].isin(done)], new_h], ignore_index=True)
    s["Updated"] = s.get("Updated", pd.Series(dtype=str))
    s.loc[s["Symbol"].isin(done), "Updated"] = str(datetime.now(sc.IST).date())
    s.round(2).to_csv(spath, index=False)
    h.round(2).to_csv(hpath, index=False)
    STATUS["results refreshed"] = f"{len(done)} stocks ({'full' if full else 'recent filers only'})"


# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-fundamentals", action="store_true")
    ap.add_argument("--force-fundamentals", action="store_true")
    ap.add_argument("--skip-results", action="store_true")
    ap.add_argument("--force-results", action="store_true")
    args = ap.parse_args()
    started = datetime.now(sc.IST)

    refresh_universe()
    closes = market_prices()
    bench = closes["Nifty 50"].dropna() if closes is not None and "Nifty 50" in closes else None

    res = stocks_and_scan(bench)
    if res:
        scan, history = res
        nifty500 = set(sc.load_universe()["Symbol"])
        breadth(history, nifty500)
        if bench is not None:
            backtest(history, bench, nifty500)
        if not args.skip_fundamentals:
            fundamentals(list(scan["Symbol"]), force=args.force_fundamentals)
        trading_days = list(bench.index) if bench is not None else []
        delivery(trading_days, set(scan["Symbol"]))
        flows()
        valuation()
        pcr()
        deals()
        board_meetings()
        recent = recent_filings() or set()
        bm = DATA / "board_meetings.csv"
        if bm.exists():  # companies whose results board meeting was in the last 4 days
            b = pd.read_csv(bm)
            lo = str((datetime.now() - timedelta(days=4)).date())
            hi = str(datetime.now(sc.IST).date())
            b = b[b["Purpose"].str.contains("Result", case=False, na=False) & (b["Date"] >= lo) & (b["Date"] <= hi)]
            recent |= set(b["Symbol"])
        if not args.skip_results:
            quarterly_results(list(scan["Symbol"]), recent, force=args.force_results)

        # Merge fundamentals and delivery into the scan snapshot.
        fpath = DATA / "fundamentals.csv"
        if fpath.exists():
            scan = scan.merge(pd.read_csv(fpath).drop(columns=["Updated"], errors="ignore"),
                              on="Symbol", how="left")
        dpath = DATA / "delivery.csv"
        if dpath.exists():
            dl = pd.read_csv(dpath)
            last = dl[dl["Date"] == dl["Date"].max()].set_index("Symbol")["Deliv %"]
            avg = dl.groupby("Symbol")["Deliv %"].mean()
            scan["Deliv %"] = scan["Symbol"].map(last)
            scan["Deliv % 20D avg"] = scan["Symbol"].map(avg)
        scan.round(3).to_csv(DATA / "scan.csv", index=False)
    else:
        delivery([])
        flows()
        valuation()
        pcr()
        deals()

    fred()
    mospi()

    last_session = str(bench.index[-1].date()) if bench is not None and len(bench) else None
    meta = {
        "last_run": started.strftime("%d %b %Y, %I:%M %p IST"),
        "last_run_iso": started.isoformat(),
        "last_session": last_session,
        "status": STATUS,
    }
    (DATA / "meta.json").write_text(json.dumps(meta, indent=2))
    print(json.dumps(meta, indent=2))


if __name__ == "__main__":
    main()
