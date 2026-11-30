"""Shared market logic used by the nightly pipeline, Telegram alerts and dashboard.

One definition of every indicator and every BUY/SELL rule lives here, so the
dashboard, the Telegram report and the backtest always agree.
"""
from __future__ import annotations

from datetime import datetime, time
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import ta

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
UNIVERSE_FILE = DATA / "nifty500.csv"
BENCHMARK = "^NSEI"

# Round-trip cost assumed in the backtest: brokerage + STT + stamp + slippage.
ROUND_TRIP_COST_PCT = 0.25
# After an RSI<40 entry, ignore further entries in the same stock for this many
# sessions so one dip is counted as one trade, not ten.
ENTRY_COOLDOWN = 20

SIGNAL_ORDER = ["STRONG BUY", "WEAK BUY", "STRONG SELL", "WEAK SELL", "HOLD"]
SIGNAL_EMOJI = {
    "STRONG BUY": "🟢", "WEAK BUY": "🟩", "STRONG SELL": "🔴",
    "WEAK SELL": "🟠", "HOLD": "⚪",
}


# ---------------------------------------------------------------------------
# Universe
# ---------------------------------------------------------------------------
def load_universe() -> pd.DataFrame:
    """Nifty 500 constituents from the CSV committed in data/.

    Columns: Symbol, Company, Industry, Yahoo. The file is refreshed by the
    pipeline when NSE is reachable; the app never depends on NSE being up.
    """
    df = pd.read_csv(UNIVERSE_FILE)
    df = df.rename(columns={"Company Name": "Company"})
    df["Symbol"] = df["Symbol"].astype(str).str.strip()
    df["Yahoo"] = df["Symbol"] + ".NS"  # Yahoo accepts '&' (e.g. M&M.NS)
    return df[["Symbol", "Company", "Industry", "Yahoo"]]


def yahoo_symbol(symbol: str) -> str:
    return symbol if symbol.endswith(".NS") or symbol.startswith("^") else f"{symbol}.NS"


# ---------------------------------------------------------------------------
# Data hygiene
# ---------------------------------------------------------------------------
def drop_incomplete_today(df: pd.DataFrame) -> pd.DataFrame:
    """Drop today's bar if the NSE session has not closed yet."""
    if df.empty:
        return df
    now = datetime.now(IST)
    last_date = pd.Timestamp(df.index[-1]).date()
    if last_date == now.date() and now.time() < time(15, 35):
        return df.iloc[:-1]
    return df


def get_ret(close: pd.Series, sessions: int) -> float:
    """Exact N-session return in %. NaN when the stock lacks that much history
    (never silently substitutes a shorter window)."""
    close = close.dropna()
    if len(close) <= sessions:
        return float("nan")
    start, end = close.iloc[-(sessions + 1)], close.iloc[-1]
    if pd.isna(start) or pd.isna(end) or start == 0:
        return float("nan")
    return float((end / start - 1.0) * 100.0)


PERIODS = {"1W": 5, "1M": 21, "3M": 63, "6M": 126, "1Y": 252, "3Y": 756, "5Y": 1260}


# ---------------------------------------------------------------------------
# Indicators and the single signal definition
# ---------------------------------------------------------------------------
def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    close, high, low, volume = out["Close"], out["High"], out["Low"], out["Volume"]

    out["RSI14"] = ta.momentum.RSIIndicator(close, window=14).rsi()
    macd_obj = ta.trend.MACD(close, window_slow=26, window_fast=12, window_sign=9)
    out["MACD"] = macd_obj.macd()
    out["MACD_SIGNAL"] = macd_obj.macd_signal()
    out["SMA50"] = close.rolling(50, min_periods=50).mean()
    out["SMA200"] = close.rolling(200, min_periods=200).mean()
    out["ATR14"] = ta.volatility.AverageTrueRange(high, low, close, window=14).average_true_range()
    out["CMF20"] = ta.volume.ChaikinMoneyFlowIndicator(
        high, low, close, volume, window=20
    ).chaikin_money_flow()
    out["VOL_AVG20_PRIOR"] = volume.shift(1).rolling(20, min_periods=20).mean()

    daily = close.pct_change()
    # Classic 12-1 / 6-1 momentum: skip the latest month (short-term reversal).
    out["MOM6M_EX21"] = close.shift(21) / close.shift(126) - 1
    out["MOM12M_EX21"] = close.shift(21) / close.shift(252) - 1
    vol6 = daily.rolling(126, min_periods=100).std() * np.sqrt(252)
    vol12 = daily.rolling(252, min_periods=200).std() * np.sqrt(252)
    out["VOL_ADJ_MOM"] = (
        0.5 * out["MOM6M_EX21"] / vol6.replace(0, np.nan)
        + 0.5 * out["MOM12M_EX21"] / vol12.replace(0, np.nan)
    )
    out["VOL_1Y"] = vol12
    return out


def classify_row(row: pd.Series) -> Optional[str]:
    """The one BUY/SELL rule used everywhere.

    BUY  = oversold (RSI<40); STRONG when money is flowing in (CMF>0).
    SELL = trend damage: below 50DMA and/or MACD below its signal line.
    """
    needed = ["RSI14", "MACD", "MACD_SIGNAL", "SMA50", "CMF20"]
    if any(pd.isna(row.get(k)) for k in needed):
        return None
    rsi, cmf = float(row["RSI14"]), float(row["CMF20"])
    below_50 = float(row["Close"]) < float(row["SMA50"])
    macd_down = float(row["MACD"]) < float(row["MACD_SIGNAL"])
    if rsi < 40 and cmf > 0:
        return "STRONG BUY"
    if rsi < 40:
        return "WEAK BUY"
    if below_50 and macd_down:
        return "STRONG SELL"
    if below_50 or macd_down:
        return "WEAK SELL"
    return "HOLD"


def max_drawdown(close: pd.Series) -> float:
    close = close.dropna()
    if close.empty:
        return float("nan")
    return float((close / close.cummax() - 1).min())


def summarize_stock(symbol: str, df: pd.DataFrame, bench_close: pd.Series | None) -> Optional[dict]:
    """Every per-stock metric the dashboard and alerts need, from one OHLCV frame."""
    df = df.dropna(subset=["Close"])
    if len(df) < 30:
        return None
    ind = add_indicators(df)
    row = ind.iloc[-1]
    close = df["Close"]
    price = float(close.iloc[-1])

    rec: dict = {"Symbol": symbol, "Price": price, "History": len(df)}
    for label, n in PERIODS.items():
        rec[f"{label} %"] = get_ret(close, n)

    sig = classify_row(row)
    rec["Signal"] = sig if sig else "N/A"
    rec["RSI"] = float(row["RSI14"]) if pd.notna(row["RSI14"]) else np.nan
    rec["CMF"] = float(row["CMF20"]) if pd.notna(row["CMF20"]) else np.nan
    rec["SMA50"] = float(row["SMA50"]) if pd.notna(row["SMA50"]) else np.nan
    rec["SMA200"] = float(row["SMA200"]) if pd.notna(row["SMA200"]) else np.nan
    rec["Above 50DMA"] = bool(pd.notna(row["SMA50"]) and price > row["SMA50"])
    rec["Above 200DMA"] = (bool(price > row["SMA200"]) if pd.notna(row["SMA200"]) else None)
    rec["MACD Down"] = bool(pd.notna(row["MACD"]) and row["MACD"] < row["MACD_SIGNAL"])
    rec["1D %"] = get_ret(close, 1)
    prev = ind.iloc[-2] if len(ind) > 1 else None
    rec["Crossed 200DMA"] = None
    if prev is not None and pd.notna(row["SMA200"]) and pd.notna(prev["SMA200"]):
        was, now_ = prev["Close"] > prev["SMA200"], price > row["SMA200"]
        rec["Crossed 200DMA"] = "Up" if now_ and not was else "Down" if was and not now_ else None
    atr = float(row["ATR14"]) if pd.notna(row["ATR14"]) else np.nan
    rec["ATR"] = atr
    rec["Stop (2ATR)"] = price - 2 * atr if pd.notna(atr) else np.nan
    rec["Target 2R"] = price + 4 * atr if pd.notna(atr) else np.nan
    rec["Target 3R"] = price + 6 * atr if pd.notna(atr) else np.nan
    rec["Vol Adj Mom"] = float(row["VOL_ADJ_MOM"]) if pd.notna(row["VOL_ADJ_MOM"]) else np.nan
    rec["Mom 12-1 %"] = float(row["MOM12M_EX21"] * 100) if pd.notna(row["MOM12M_EX21"]) else np.nan
    rec["Mom 6-1 %"] = float(row["MOM6M_EX21"] * 100) if pd.notna(row["MOM6M_EX21"]) else np.nan
    rec["Volatility 1Y"] = float(row["VOL_1Y"]) if pd.notna(row["VOL_1Y"]) else np.nan
    avg_vol = row["VOL_AVG20_PRIOR"]
    rec["Volume Ratio"] = float(df["Volume"].iloc[-1] / avg_vol) if pd.notna(avg_vol) and avg_vol > 0 else np.nan
    rec["Turnover Cr (20D)"] = float((close * df["Volume"]).tail(20).mean() / 1e7)
    hi52 = close.tail(252).max()
    lo52 = close.tail(252).min()
    rec["From 52W High %"] = float((price / hi52 - 1) * 100)
    rec["From 52W Low %"] = float((price / lo52 - 1) * 100)
    rec["Max DD 3Y %"] = max_drawdown(close.tail(756)) * 100

    # Relative strength vs Nifty 50 over 3M / 6M / 1Y (percentage-point excess).
    if bench_close is not None and not bench_close.empty:
        for label, n in (("3M", 63), ("6M", 126), ("1Y", 252)):
            stock_r = rec[f"{label} %"]
            bench_r = get_ret(bench_close.loc[: close.index[-1]], n)
            rec[f"RS {label} pp"] = stock_r - bench_r if pd.notna(stock_r) and pd.notna(bench_r) else np.nan
    return rec


# ---------------------------------------------------------------------------
# Breadth history (computed from the whole universe's closes)
# ---------------------------------------------------------------------------
def breadth_history(closes: pd.DataFrame) -> pd.DataFrame:
    """Daily market breadth from a wide Close frame (columns = stocks)."""
    closes = closes.sort_index()
    sma50 = closes.rolling(50, min_periods=50).mean()
    sma200 = closes.rolling(200, min_periods=200).mean()
    hi52 = closes.rolling(252, min_periods=200).max()
    lo52 = closes.rolling(252, min_periods=200).min()
    chg = closes.diff()

    valid50 = sma50.notna().sum(axis=1)
    valid200 = sma200.notna().sum(axis=1)
    out = pd.DataFrame(index=closes.index)
    out["pct_above_50dma"] = (closes > sma50).sum(axis=1) / valid50.replace(0, np.nan) * 100
    out["pct_above_200dma"] = (closes > sma200).sum(axis=1) / valid200.replace(0, np.nan) * 100
    out["advances"] = (chg > 0).sum(axis=1)
    out["declines"] = (chg < 0).sum(axis=1)
    out["new_52w_highs"] = (closes >= hi52).sum(axis=1)
    out["new_52w_lows"] = (closes <= lo52).sum(axis=1)
    out["ad_line"] = (out["advances"] - out["declines"]).cumsum()
    out["stocks"] = closes.notna().sum(axis=1)
    out = out[valid200 > 50]  # need a meaningful sample
    out.index.name = "Date"
    return out.round(2)


# ---------------------------------------------------------------------------
# Backtest of the BUY rule
# ---------------------------------------------------------------------------
def backtest_universe(history: dict[str, pd.DataFrame], bench_close: pd.Series) -> pd.DataFrame:
    """RSI<40 entries with 5/20/60-session forward returns.

    Fixes vs the old version:
      * one entry per dip: only the day RSI crosses below 40, then a
        ENTRY_COOLDOWN-session lock-out per stock (no overlapping duplicates)
      * returns are net of ROUND_TRIP_COST_PCT
    Known limitation: the universe is today's index members (survivorship bias).
    """
    bench_close = bench_close.dropna()
    rows = []
    for symbol, raw in history.items():
        if len(raw) < 320:
            continue
        df = add_indicators(raw)
        close, rsi = df["Close"], df["RSI14"]
        last_entry = -10_000
        for i in range(260, len(df) - 60):
            r, prev = rsi.iloc[i], rsi.iloc[i - 1]
            if pd.isna(r) or pd.isna(prev) or not (r < 40 <= prev):
                continue
            if i - last_entry < ENTRY_COOLDOWN:
                continue
            entry = float(close.iloc[i])
            if entry <= 0:
                continue
            date = df.index[i]
            bidx = bench_close.index.searchsorted(date)
            if bidx >= len(bench_close) - 60:
                continue
            last_entry = i
            bentry = float(bench_close.iloc[bidx])
            rec = {"Symbol": symbol, "Date": str(pd.Timestamp(date).date()),
                   "Signal": classify_row(df.iloc[i])}
            for h in (5, 20, 60):
                gross = (float(close.iloc[i + h]) / entry - 1) * 100
                rec[f"ret_{h}d"] = gross - ROUND_TRIP_COST_PCT
                bret = (float(bench_close.iloc[bidx + h]) / bentry - 1) * 100
                rec[f"bench_{h}d"] = bret
                rec[f"edge_{h}d"] = rec[f"ret_{h}d"] - bret
            rows.append(rec)
    return pd.DataFrame(rows)


def summarize_backtest(bt: pd.DataFrame, signal: str | None = None) -> pd.DataFrame:
    if signal and not bt.empty:
        bt = bt[bt["Signal"] == signal]
    out = []
    for h in (5, 20, 60):
        col, edge = f"ret_{h}d", f"edge_{h}d"
        vals = bt[col].dropna() if (not bt.empty and col in bt) else pd.Series(dtype=float)
        wins, losses = vals[vals > 0], vals[vals < 0]
        avg_win = wins.mean() if len(wins) else np.nan
        avg_loss = abs(losses.mean()) if len(losses) else np.nan
        out.append({
            "horizon": f"{h}D",
            "observations": int(len(vals)),
            "hit_rate_pct": float((vals > 0).mean() * 100) if len(vals) else np.nan,
            "avg_return_pct": float(vals.mean()) if len(vals) else np.nan,
            "median_return_pct": float(vals.median()) if len(vals) else np.nan,
            "avg_win_pct": avg_win,
            "avg_loss_pct": avg_loss,
            "payoff_ratio": avg_win / avg_loss if pd.notna(avg_win) and pd.notna(avg_loss) and avg_loss else np.nan,
            "benchmark_edge_pp": float(bt[edge].mean()) if len(vals) else np.nan,
        })
    return pd.DataFrame(out)


def telegram_quality_gate(summary: pd.DataFrame) -> tuple[bool, str]:
    """Require >=100 independent 20D entries and >0.5pp net edge over Nifty."""
    if summary is None or summary.empty:
        return False, "Backtest summary unavailable"
    row = summary.loc[summary["horizon"] == "20D"]
    if row.empty:
        return False, "20-day backtest unavailable"
    obs = int(row.iloc[0]["observations"])
    edge = row.iloc[0]["benchmark_edge_pp"]
    if obs < 100:
        return False, f"Only {obs} 20D entries; minimum required is 100"
    if pd.isna(edge) or edge <= 0.5:
        return False, f"20D net edge is {edge:.2f}pp; must be above 0.50pp"
    return True, f"Passed: {obs} entries, {edge:.2f}pp net 20D edge vs Nifty"
