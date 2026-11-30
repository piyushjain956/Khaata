"""Your holdings and watchlist — kept private.

The GitHub repo is public, so holdings are NEVER committed. They are read from
the first source that exists:
  1. env var  PORTFOLIO_CSV            (GitHub Actions secret, for Telegram alerts)
  2. Streamlit secret  PORTFOLIO_CSV   (for the hosted dashboard)
  3. local file  private/portfolio.csv (git-ignored, for running on your PC)
  4. a CSV uploaded in the dashboard (this browser session only)

Format (see portfolio.example.csv). Rows with no Qty are watchlist only:
  Symbol,Qty,Buy Price,Buy Date,Stop,Note
  RELIANCE,10,1250,2025-06-12,1150,core
  HAL,,,,,watch for dip
"""
from __future__ import annotations

import io
import os
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

import scanner_core as sc

LOCAL_FILE = sc.ROOT / "private" / "portfolio.csv"
COLUMNS = ["Symbol", "Qty", "Buy Price", "Buy Date", "Stop", "Note"]
RESULT_SOON_DAYS = 7


def parse_portfolio(text: str) -> pd.DataFrame:
    df = pd.read_csv(io.StringIO(text.strip()))
    df.columns = [c.strip() for c in df.columns]
    for c in COLUMNS:
        if c not in df:
            df[c] = np.nan
    df["Symbol"] = df["Symbol"].astype(str).str.strip().str.upper().str.replace(".NS", "", regex=False)
    df = df[df["Symbol"].ne("") & df["Symbol"].ne("NAN")]
    for c in ["Qty", "Buy Price", "Stop"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["Buy Date"] = pd.to_datetime(df["Buy Date"], errors="coerce")
    df["Holding"] = df["Qty"].fillna(0) > 0
    # Merge duplicate buys of the same stock into one position (weighted average price).
    held = df[df["Holding"]].copy()
    if not held.empty:
        held["cost"] = held["Qty"] * held["Buy Price"]
        held = held.groupby("Symbol", as_index=False).agg(
            Qty=("Qty", "sum"), cost=("cost", "sum"), **{"Buy Date": ("Buy Date", "min")},
            Stop=("Stop", "max"), Note=("Note", lambda s: "; ".join(s.dropna().astype(str))))
        held["Buy Price"] = held["cost"] / held["Qty"]
        held["Holding"] = True
        held = held.drop(columns="cost")
    watch = df[~df["Holding"]].drop_duplicates("Symbol")
    watch = watch[~watch["Symbol"].isin(held["Symbol"] if not held.empty else [])]
    return pd.concat([held, watch], ignore_index=True)[COLUMNS + ["Holding"]]


def load_portfolio(streamlit_secret: str | None = None) -> tuple[pd.DataFrame, str]:
    """Return (portfolio, source description). Empty frame if none configured."""
    env = os.getenv("PORTFOLIO_CSV", "").strip()
    if env:
        return parse_portfolio(env), "GitHub secret PORTFOLIO_CSV"
    if streamlit_secret and streamlit_secret.strip():
        return parse_portfolio(streamlit_secret), "Streamlit secret PORTFOLIO_CSV"
    if LOCAL_FILE.exists():
        return parse_portfolio(LOCAL_FILE.read_text(encoding="utf-8")), "private/portfolio.csv"
    return pd.DataFrame(columns=COLUMNS + ["Holding"]), "none"


def _scan_missing(symbols: list[str], bench_close: pd.Series | None) -> pd.DataFrame:
    """Compute scan rows on the fly for stocks outside the nightly universe."""
    rows = []
    for s in symbols:
        try:
            d = yf.download(sc.yahoo_symbol(s), period="2y", interval="1d", progress=False,
                            auto_adjust=True, threads=False)
            if isinstance(d.columns, pd.MultiIndex):
                d.columns = d.columns.get_level_values(0)
            d = sc.drop_incomplete_today(d.dropna(subset=["Close"]))
            rec = sc.summarize_stock(s, d, bench_close)
            if rec:
                rec["Industry"] = "Outside Nifty 500"
                rows.append(rec)
        except Exception:
            continue
    return pd.DataFrame(rows)


def enrich(port: pd.DataFrame, scan: pd.DataFrame, results: pd.DataFrame,
           bench_close: pd.Series | None, deals: pd.DataFrame | None = None,
           board: pd.DataFrame | None = None, scan_missing_fn=None) -> pd.DataFrame:
    """Join holdings with prices, signals, results and deals; compute P&L."""
    if port.empty:
        return port
    missing = sorted(set(port["Symbol"]) - set(scan["Symbol"]))
    extra = (scan_missing_fn or _scan_missing)(missing, bench_close) if missing else pd.DataFrame()
    base = pd.concat([scan, extra], ignore_index=True) if not extra.empty else scan
    cols = ["Symbol", "Company", "Industry", "Price", "1D %", "1M %", "1Y %", "Signal", "RSI",
            "Above 200DMA", "Crossed 200DMA", "SMA200", "Stop (2ATR)", "Volume Ratio", "From 52W High %",
            "PE", "Market Cap Cr"]
    df = port.merge(base[[c for c in cols if c in base]], on="Symbol", how="left")
    for c in cols:  # tolerate an older scan.csv that lacks newer columns
        if c not in df:
            df[c] = np.nan
    if not results.empty:
        rcols = ["Symbol", "Next Result", "Last Result", "Latest Quarter", "Revenue YoY %", "Profit YoY %",
                 "Profit QoQ %", "EPS YoY %", "Last Surprise %", "Beats (last 4)", "P&L Stale"]
        df = df.merge(results[[c for c in rcols if c in results]], on="Symbol", how="left")

    # NSE board-meeting calendar overrides Yahoo's (often estimated) result date.
    if board is not None and not board.empty:
        b = board[board["Purpose"].str.contains("Result", case=False, na=False)]
        b = b[b["Date"] >= str(datetime.now().date())].sort_values("Date").drop_duplicates("Symbol")
        bm = b.set_index("Symbol")["Date"]
        df["Next Result"] = df["Symbol"].map(bm).fillna(df.get("Next Result"))
        df["Result Date Source"] = np.where(df["Symbol"].isin(bm.index), "NSE board meeting", "Yahoo estimate")

    h = df["Holding"]
    df["Cost"] = np.where(h, df["Qty"] * df["Buy Price"], np.nan)
    df["Value"] = np.where(h, df["Qty"] * df["Price"], np.nan)
    df["P&L"] = df["Value"] - df["Cost"]
    df["P&L %"] = (df["Price"] / df["Buy Price"] - 1) * 100
    df["Day P&L"] = np.where(h, df["Value"] - df["Value"] / (1 + df["1D %"] / 100), np.nan)
    total = df["Value"].sum()
    df["Weight %"] = df["Value"] / total * 100 if total else np.nan
    df["Stop Used"] = df["Stop"].fillna(df["Stop (2ATR)"])
    df["Stop Hit"] = h & df["Price"].notna() & (df["Price"] <= df["Stop Used"])

    # Return vs Nifty 50 over the same holding period.
    df["Nifty Since Buy %"] = np.nan
    if bench_close is not None and not bench_close.empty:
        last = bench_close.iloc[-1]
        for i, r in df[h & df["Buy Date"].notna()].iterrows():
            base_px = bench_close[bench_close.index >= r["Buy Date"]]
            if len(base_px):
                df.at[i, "Nifty Since Buy %"] = (last / base_px.iloc[0] - 1) * 100
    df["vs Nifty pp"] = df["P&L %"] - df["Nifty Since Buy %"]

    today = pd.Timestamp(datetime.now().date())
    nr = pd.to_datetime(df.get("Next Result"), errors="coerce")
    df["Days To Result"] = (nr - today).dt.days
    if deals is not None and not deals.empty:
        recent = deals[deals["Date"] >= str((today - pd.Timedelta(days=3)).date())]
        df["Recent Deal"] = df["Symbol"].isin(recent["Symbol"])
    else:
        df["Recent Deal"] = False
    return df


def holding_alerts(df: pd.DataFrame) -> pd.DataFrame:
    """Things worth knowing today about your stocks, most urgent first."""
    if df is None or df.empty:
        return pd.DataFrame(columns=["Priority", "Symbol", "Alert"])
    out = []
    today = str(datetime.now().date())
    for _, r in df.iterrows():
        s, held = r["Symbol"], bool(r["Holding"])
        if pd.isna(r.get("Price")):
            out.append((1, s, "No price data — check the symbol"))
            continue
        if held and r.get("Stop Hit"):
            out.append((1, s, f"Stop hit: ₹{r['Price']:,.2f} ≤ stop ₹{r['Stop Used']:,.2f}"))
        if r.get("Crossed 200DMA") == "Down":
            out.append((1 if held else 2, s, "Fell below its 200-day average today"))
        if r.get("Crossed 200DMA") == "Up":
            out.append((2, s, "Moved above its 200-day average today"))
        lr = r.get("Last Result")
        if isinstance(lr, str) and lr >= str((pd.Timestamp(today) - pd.Timedelta(days=3)).date()):
            msg = f"Results out ({lr})"
            if pd.notna(r.get("Profit YoY %")) and not r.get("P&L Stale"):
                msg += f": profit {r['Profit YoY %']:+.0f}% YoY"
            elif pd.notna(r.get("EPS YoY %")):
                msg += f": EPS {r['EPS YoY %']:+.0f}% YoY"
            if pd.notna(r.get("Last Surprise %")):
                msg += f", EPS {'beat' if r['Last Surprise %'] > 0 else 'missed'} by {abs(r['Last Surprise %']):.1f}%"
            out.append((1 if held else 2, s, msg))
        d = r.get("Days To Result")
        if pd.notna(d) and 0 <= d <= RESULT_SOON_DAYS:
            out.append((2, s, f"Results due {r['Next Result']} (in {int(d)} days, {r.get('Result Date Source', 'Yahoo estimate')})"))
        if r.get("Recent Deal"):
            out.append((2, s, "Bulk/block deal in the last 3 days"))
        if pd.notna(r.get("1D %")) and abs(r["1D %"]) >= 5:
            out.append((2 if held else 3, s, f"Big move today: {r['1D %']:+.1f}%"))
        if pd.notna(r.get("Volume Ratio")) and r["Volume Ratio"] >= 2.5:
            out.append((3, s, f"Volume {r['Volume Ratio']:.1f}x normal"))
        if pd.notna(r.get("RSI")):
            if r["RSI"] < 30:
                out.append((3, s, f"Oversold (RSI {r['RSI']:.0f})"))
            elif r["RSI"] > 75:
                out.append((3, s, f"Overbought (RSI {r['RSI']:.0f})"))
    a = pd.DataFrame(out, columns=["Priority", "Symbol", "Alert"]).sort_values(["Priority", "Symbol"])
    a["Priority"] = a["Priority"].map({1: "🔴 High", 2: "🟠 Medium", 3: "⚪ Info"})
    return a.reset_index(drop=True)
