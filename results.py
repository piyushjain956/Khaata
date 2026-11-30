"""Quarterly results: history, next result date, EPS estimates and surprises.

Source: Yahoo Finance (consolidated figures, up to ~5 quarters of P&L and
several years of EPS estimate vs actual). Used by the pipeline for the
Nifty 500 and by the dashboard on demand for stocks outside it.
"""
from __future__ import annotations

from datetime import datetime

import numpy as np
import pandas as pd
import yfinance as yf

CR = 1e7  # rupees per crore

PNL_ROWS = {
    "Total Revenue": "Revenue Cr",
    "Operating Income": "Operating Profit Cr",
    "Net Income": "Net Profit Cr",
    "Diluted EPS": "EPS",
}


def _pct(new, old):
    if old is None or new is None or pd.isna(old) or pd.isna(new) or old == 0:
        return np.nan
    return (new / abs(old) - 1) * 100 if old > 0 else (new - old) / abs(old) * 100


def fetch_results(symbol: str, yahoo: str) -> tuple[dict, pd.DataFrame]:
    """Return (summary row, quarterly history) for one stock."""
    t = yf.Ticker(yahoo)
    summary: dict = {"Symbol": symbol}
    hist = pd.DataFrame()

    # --- Quarterly P&L ---
    try:
        q = t.quarterly_income_stmt
    except Exception:
        q = None
    if q is not None and not q.empty:
        rows = {label: q.loc[k] for k, label in PNL_ROWS.items() if k in q.index}
        hist = pd.DataFrame(rows)
        hist.index = pd.to_datetime(hist.index).normalize()
        hist = hist.sort_index().dropna(how="all")
        for c in ["Revenue Cr", "Operating Profit Cr", "Net Profit Cr"]:
            if c in hist:
                hist[c] = hist[c] / CR
        hist.index.name = "Quarter"
        hist = hist.reset_index()
        hist.insert(0, "Symbol", symbol)

    if not hist.empty:
        cur = hist.iloc[-1]
        prev = hist.iloc[-2] if len(hist) > 1 else None
        yago_q = cur["Quarter"] - pd.DateOffset(years=1)
        yago = hist[(hist["Quarter"] - yago_q).abs() <= pd.Timedelta(days=10)]
        yago = yago.iloc[0] if len(yago) else None
        summary["Latest Quarter"] = str(cur["Quarter"].date())
        # Yahoo sometimes stops updating a company's P&L (common for banks).
        summary["P&L Stale"] = bool(cur["Quarter"] < pd.Timestamp(datetime.now()) - pd.Timedelta(days=200))
        for col, short in (("Revenue Cr", "Revenue"), ("Net Profit Cr", "Profit")):
            v = cur.get(col)
            summary[f"{short} Cr"] = v
            summary[f"{short} QoQ %"] = _pct(v, prev.get(col)) if prev is not None else np.nan
            summary[f"{short} YoY %"] = _pct(v, yago.get(col)) if yago is not None else np.nan
        rev, op = cur.get("Revenue Cr"), cur.get("Operating Profit Cr")
        summary["Op Margin %"] = op / rev * 100 if rev and pd.notna(op) and rev > 0 else np.nan
        if prev is not None and prev.get("Revenue Cr") and pd.notna(prev.get("Operating Profit Cr")):
            pm = prev["Operating Profit Cr"] / prev["Revenue Cr"] * 100
            summary["Op Margin Chg pp"] = summary["Op Margin %"] - pm
        hist["Quarter"] = hist["Quarter"].dt.date.astype(str)

    # --- Earnings dates, estimates and surprises ---
    try:
        ed = t.earnings_dates
    except Exception:
        ed = None
    if ed is not None and not ed.empty:
        ed = ed.copy()
        ed.index = pd.to_datetime(ed.index, utc=True).tz_convert("Asia/Kolkata").tz_localize(None)
        ed = ed.sort_index()
        now = pd.Timestamp(datetime.now())
        future = ed[ed.index.normalize() >= now.normalize()]
        past = ed[ed["Reported EPS"].notna()]
        if len(future):
            summary["Next Result"] = str(future.index[0].date())
            summary["Next EPS Est"] = future["EPS Estimate"].iloc[0]
        if len(past):
            last = past.iloc[-1]
            summary["Last Result"] = str(past.index[-1].date())
            summary["Last EPS"] = last["Reported EPS"]
            summary["Last EPS Est"] = last["EPS Estimate"]
            summary["Last Surprise %"] = last["Surprise(%)"]
            # EPS growth vs the same quarter a year earlier (4 reports back).
            eps = past["Reported EPS"].dropna()
            if len(eps) >= 5:
                summary["EPS YoY %"] = _pct(eps.iloc[-1], eps.iloc[-5])
            last4 = past["Surprise(%)"].dropna().tail(4)
            summary["Beats (last 4)"] = int((last4 > 0).sum()) if len(last4) else np.nan
            summary["Avg Surprise % (last 4)"] = last4.mean() if len(last4) else np.nan
    if "Next Result" not in summary:
        try:
            cal = t.calendar or {}
            dates = cal.get("Earnings Date") or []
            if dates:
                summary["Next Result"] = str(pd.Timestamp(dates[0]).date())
                summary["Next EPS Est"] = cal.get("Earnings Average")
        except Exception:
            pass
    return summary, hist
