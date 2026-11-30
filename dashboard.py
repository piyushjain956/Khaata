"""Khaata — India market dashboard (macro + micro).

All heavy lifting happens in pipeline.py, which writes CSVs into data/.
This app only reads those files, so it opens instantly and does not depend on
NSE accepting requests from Streamlit Cloud. A few on-demand charts (single
stock candles, portfolio risk check) fetch from Yahoo and are cached.
"""
from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import requests
import streamlit as st
import yfinance as yf
from plotly.subplots import make_subplots

import scanner_core as sc
from market_config import BROAD_INDICES, GLOBAL_MARKETS, SECTOR_INDICES
from themes import THEME_LABELS, THEME_REGISTRY

st.set_page_config(page_title="Khaata Market Dashboard", layout="wide", page_icon="📈")
DATA = Path(__file__).resolve().parent / "data"
RET_COLS = ["1W %", "1M %", "3M %", "6M %", "1Y %", "3Y %", "5Y %"]


# ==========================================================================
# Data loading (cache invalidates when the file changes)
# ==========================================================================
def _mtime(name: str) -> float:
    p = DATA / name
    return p.stat().st_mtime if p.exists() else 0.0


@st.cache_data(show_spinner=False)
def _read_csv(name: str, mtime: float, **kw) -> pd.DataFrame:
    p = DATA / name
    if not p.exists():
        return pd.DataFrame()
    return pd.read_csv(p, **kw)


def load(name: str, **kw) -> pd.DataFrame:
    return _read_csv(name, _mtime(name), **kw)


def load_ts(name: str) -> pd.DataFrame:
    df = load(name)
    if df.empty:
        return df
    df = df.copy()
    df["Date"] = pd.to_datetime(df["Date"])
    return df.set_index("Date").sort_index()


@st.cache_data(ttl=3600, show_spinner=False)
def fetch_ohlc(ticker: str, period: str = "2y") -> pd.DataFrame:
    d = yf.download(ticker, period=period, interval="1d", progress=False, auto_adjust=True, threads=False)
    if isinstance(d.columns, pd.MultiIndex):
        d.columns = d.columns.get_level_values(0)
    return d.dropna(subset=["Close"])


def load_meta() -> dict:
    p = DATA / "meta.json"
    return json.loads(p.read_text()) if p.exists() else {}


def fmt(v, d=1, suffix="", sign=False):
    try:
        if v is None or pd.isna(v):
            return "—"
        return f"{float(v):{'+' if sign else ''},.{d}f}{suffix}"
    except (TypeError, ValueError):
        return "—"


def last_valid(s: pd.Series):
    s = s.dropna()
    return (s.iloc[-1], s.index[-1]) if len(s) else (np.nan, None)


def pct_change_n(s: pd.Series, n: int) -> float:
    s = s.dropna()
    if len(s) <= n or s.iloc[-(n + 1)] == 0:
        return np.nan
    return (s.iloc[-1] / s.iloc[-(n + 1)] - 1) * 100


def stale_note(date, max_days: int) -> str:
    if date is None:
        return "no data"
    age = (pd.Timestamp.now().normalize() - pd.Timestamp(date)).days
    label = pd.Timestamp(date).strftime("%d %b %Y")
    return f"as of {label}" + (f" ⚠️ {age}d old" if age > max_days else "")


# ==========================================================================
# Telegram (owner only)
# ==========================================================================
def send_telegram(message: str) -> tuple[bool, str]:
    token, chat = _secret("TG_TOKEN"), _secret("TG_CHAT_ID")
    if not token or not chat:
        return False, "Add TG_TOKEN and TG_CHAT_ID in Streamlit secrets."
    chunks, cur = [], ""
    for line in message.split("\n"):
        if len(cur) + len(line) + 1 > 3900:
            chunks.append(cur)
            cur = ""
        cur += line + "\n"
    if cur.strip():
        chunks.append(cur)
    try:
        for c in chunks:
            r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                              json={"chat_id": chat, "text": c, "parse_mode": "HTML"}, timeout=15).json()
            if not r.get("ok"):
                return False, r.get("description", "Telegram error")
        return True, "Sent."
    except Exception as e:  # noqa: BLE001
        return False, str(e)


def _secret(key: str) -> str:
    try:
        return st.secrets.get(key, "")
    except Exception:  # noqa: BLE001  (no secrets file locally)
        return ""


st.sidebar.header("🔐 Owner controls")
admin_pw = _secret("ADMIN_PASSWORD")
entered = st.sidebar.text_input("Owner password", type="password",
                                help="Set ADMIN_PASSWORD in Streamlit secrets. Telegram buttons only work after unlocking.")
IS_OWNER = bool(admin_pw) and entered == admin_pw
if not admin_pw:
    st.sidebar.caption("Telegram sending is disabled until ADMIN_PASSWORD is set in secrets.")
elif IS_OWNER:
    st.sidebar.success("Unlocked")


def telegram_button(label: str, message_fn, key: str):
    if st.button(label, key=key, disabled=not IS_OWNER,
                 help=None if IS_OWNER else "Unlock with the owner password in the sidebar"):
        ok, msg = send_telegram(message_fn())
        (st.success if ok else st.error)(msg)


# ==========================================================================
# Header
# ==========================================================================
st.title("📈 Khaata — India Market Dashboard")
meta = load_meta()
scan = load("scan.csv")
idx = load_ts("indices.csv")

if scan.empty or idx.empty:
    st.error("No data yet. Run `python pipeline.py` (or the GitHub Action) to build data/.")
    st.stop()

hdr = st.columns([2, 1, 1, 1, 1])
hdr[0].markdown(f"**Data updated:** {meta.get('last_run', '—')}  \n**Last NSE session:** {meta.get('last_session', '—')}")
if meta.get("last_session"):
    age = (pd.Timestamp.now().normalize() - pd.Timestamp(meta["last_session"])).days
    if age > 4:
        hdr[0].warning(f"Data is {age} days old — check the GitHub Action.")
n500 = scan[scan["In Nifty 500"]]
hdr[1].metric("Stocks scanned", f"{len(n500)} / 500")
hdr[2].metric("Above 200DMA", f"{(n500['Above 200DMA'] == True).mean() * 100:.0f}%")  # noqa: E712
hdr[3].metric("Above 50DMA", f"{n500['Above 50DMA'].mean() * 100:.0f}%")
hdr[4].metric("Volume spikes (≥2x)", int((n500["Volume Ratio"] >= 2).sum()))

with st.expander("Data source status"):
    st.json(meta.get("status", {}))

changelog = Path(__file__).resolve().parent / "CHANGELOG.md"
if changelog.exists():
    with st.expander("🆕 What's in Khaata (changelog)"):
        st.markdown(changelog.read_text(encoding="utf-8"))

(tab_my, tab_macro, tab_pulse, tab_sec, tab_scan, tab_sig, tab_res, tab_stock, tab_pf, tab_theme, tab_cmd,
 tab_ev) = st.tabs(["⭐ My Stocks", "🌏 Macro", "📊 Market Pulse", "🔄 Sectors", "🔎 Scanner", "📈 Signals",
                    "📑 Results", "🔍 Stock", "🧮 Portfolio Builder", "🔥 Themes", "🥇 Commodities",
                    "📅 Events & Deals"])
tabs = [tab_macro, tab_pulse, tab_sec, tab_scan, tab_sig, tab_stock, tab_pf, tab_theme, tab_cmd, tab_ev]
results_df = load("results.csv")


# ==========================================================================
# MY STOCKS (holdings + watchlist, private)
# ==========================================================================
@st.cache_data(ttl=3600, show_spinner=False)
def _scan_missing_cached(symbols: tuple, bench_key: str) -> pd.DataFrame:
    from portfolio_io import _scan_missing
    bench = idx["Nifty 50"].dropna() if "Nifty 50" in idx else None
    return _scan_missing(list(symbols), bench)


with tab_my:
    from portfolio_io import enrich, holding_alerts, load_portfolio, parse_portfolio

    port, source = load_portfolio(_secret("PORTFOLIO_CSV"))
    up = st.file_uploader("Upload portfolio CSV (used for this session only, never saved)", type="csv",
                          help="Columns: Symbol, Qty, Buy Price, Buy Date, Stop, Note. Leave Qty blank for watchlist rows.")
    if up is not None:
        port, source = parse_portfolio(up.getvalue().decode("utf-8")), "uploaded file (this session only)"
    if port.empty:
        st.info("No holdings configured yet. Add them in **one** of these private places (the GitHub repo is "
                "public, so never commit them):\n\n"
                "- **On your PC:** `private/portfolio.csv` (git-ignored)\n"
                "- **Hosted app:** Streamlit secret `PORTFOLIO_CSV` (paste the CSV text)\n"
                "- **Telegram alerts:** GitHub secret `PORTFOLIO_CSV`\n"
                "- Or upload a CSV above.\n\nSee `portfolio.example.csv` for the format.")
    else:
        hidden = source.startswith("Streamlit") and not IS_OWNER
        if hidden:
            st.warning("Holdings are hidden until you unlock with the owner password (sidebar).")
            port = port.iloc[0:0]
        st.caption(f"Source: {source}")
    if not port.empty:
        bench = idx["Nifty 50"].dropna() if "Nifty 50" in idx else None
        with st.spinner("Matching your stocks…"):
            my = enrich(port, scan, results_df, bench, load("deals.csv"), load("board_meetings.csv"),
                        scan_missing_fn=lambda syms, b: _scan_missing_cached(tuple(syms), str(len(idx))))
        held = my[my["Holding"]]
        if not held.empty:
            cost, value = held["Cost"].sum(), held["Value"].sum()
            day = held["Day P&L"].sum()
            k = st.columns(5)
            k[0].metric("Portfolio value", f"₹{value:,.0f}")
            k[1].metric("Invested", f"₹{cost:,.0f}")
            k[2].metric("Total P&L", f"₹{value - cost:,.0f}", f"{(value / cost - 1) * 100:+.1f}%" if cost else None)
            k[3].metric("Today", f"₹{day:,.0f}", f"{day / (value - day) * 100:+.2f}%" if value else None)
            n1d = idx["Nifty 50"].pct_change().iloc[-1] * 100 if "Nifty 50" in idx else np.nan
            k[4].metric("Nifty 50 today", fmt(n1d, 2, "%", sign=True))

        alerts_df = holding_alerts(my)
        st.markdown("### 🔔 Alerts today")
        if alerts_df.empty:
            st.success("Nothing unusual on your stocks today.")
        else:
            st.dataframe(alerts_df, hide_index=True, width="stretch")

        if not held.empty:
            st.markdown("### Holdings")
            hc = ["Symbol", "Industry", "Qty", "Buy Price", "Price", "1D %", "Value", "Weight %", "P&L", "P&L %",
                  "Nifty Since Buy %", "vs Nifty pp", "Stop Used", "Signal", "RSI", "Above 200DMA",
                  "Next Result", "EPS YoY %", "Last Surprise %", "Note"]
            st.dataframe(held[[c for c in hc if c in held]].sort_values("Value", ascending=False).round(2),
                         hide_index=True, width="stretch")
            c1, c2 = st.columns(2)
            c1.plotly_chart(px.pie(held, values="Value", names="Symbol", hole=0.45, title="By stock", height=360),
                            width="stretch")
            sec = held.groupby("Industry", as_index=False)["Value"].sum()
            c2.plotly_chart(px.pie(sec, values="Value", names="Industry", hole=0.45, title="By industry", height=360),
                            width="stretch")
            big = sec[sec["Value"] / sec["Value"].sum() > 0.35]
            if not big.empty:
                st.warning("Concentration: " + ", ".join(f"{r.Industry} is {r.Value / sec['Value'].sum():.0%}"
                                                         for r in big.itertuples()) + " of your portfolio.")

            st.markdown("### Your portfolio vs Nifty 50 (current holdings, held since their buy dates)")
            if held["Buy Date"].notna().any() and bench is not None:
                start = held["Buy Date"].min()
                closes = pd.DataFrame({s_: fetch_ohlc(sc.yahoo_symbol(s_), "5y")["Close"] for s_ in held["Symbol"]})
                closes.index = pd.to_datetime(closes.index).tz_localize(None).normalize()
                closes = closes[closes.index >= start].ffill()
                val = pd.Series(0.0, index=closes.index)
                for _, r_ in held.iterrows():
                    if r_["Symbol"] in closes:
                        bd = r_["Buy Date"] if pd.notna(r_["Buy Date"]) else start
                        # Before the buy date the money counts at cost (flat).
                        val += closes[r_["Symbol"]].where(closes.index >= bd, r_["Buy Price"]) * r_["Qty"]
                n = bench[bench.index >= start]
                comp = pd.DataFrame({"My stocks": val / val.iloc[0] * 100, "Nifty 50": n / n.iloc[0] * 100}).dropna()
                st.plotly_chart(px.line(comp, height=360), width="stretch")
                st.caption("Rebased to 100 at your earliest buy date. Stocks bought later count at cost until their buy date. "
                           "Sold positions are not included.")
            else:
                st.caption("Add a Buy Date to your holdings to compare against Nifty over time.")

        wl = my[~my["Holding"]]
        if not wl.empty:
            st.markdown("### 👀 Watchlist")
            wc = ["Symbol", "Industry", "Price", "1D %", "1M %", "1Y %", "From 52W High %", "Signal", "RSI",
                  "Above 200DMA", "PE", "Next Result", "EPS YoY %", "Note"]
            st.dataframe(wl[[c for c in wc if c in wl]].round(2), hide_index=True, width="stretch")

        def my_msg():
            lines = ["<b>⭐ My stocks</b>"]
            if not held.empty:
                lines.append(f"Value ₹{held['Value'].sum():,.0f} · P&L ₹{held['P&L'].sum():,.0f} · today ₹{held['Day P&L'].sum():,.0f}")
            lines += [f"{a.Priority} {a.Symbol}: {a.Alert}" for a in alerts_df.itertuples()] or ["No alerts."]
            return "\n".join(lines)
        telegram_button("📤 Send my alerts to Telegram", my_msg, "tg_my")


# ==========================================================================
# RESULTS
# ==========================================================================
with tab_res:
    st.subheader("📑 Quarterly results")
    if results_df.empty:
        st.info("No results data yet — the pipeline builds it weekly (and daily for companies that just reported).")
    else:
        r = results_df.merge(scan[["Symbol", "Company", "Industry", "Price", "1D %", "1M %", "In Nifty 500"]],
                             on="Symbol", how="left")
        r = r[r["In Nifty 500"] == True]  # noqa: E712
        today = pd.Timestamp.now().normalize()
        board = load("board_meetings.csv")
        if not board.empty:
            b = board[board["Purpose"].str.contains("Result", case=False, na=False)]
            b = b[b["Date"] >= str(today.date())].sort_values("Date").drop_duplicates("Symbol").set_index("Symbol")["Date"]
            r["Next Result"] = r["Symbol"].map(b).fillna(r["Next Result"])
        r["Next dt"] = pd.to_datetime(r["Next Result"], errors="coerce")
        r["Last dt"] = pd.to_datetime(r["Last Result"], errors="coerce")

        if "P&L Stale" in r:
            stale = r["P&L Stale"] == True  # noqa: E712
            r.loc[stale, ["Revenue YoY %", "Revenue QoQ %", "Profit YoY %", "Profit QoQ %", "Op Margin Chg pp"]] = np.nan
        season = r[(r["Last dt"] >= today - pd.Timedelta(days=60))]
        k = st.columns(6)
        k[0].metric("Reported in last 60 days", len(season))
        k[1].metric("EPS beat estimates", f"{(season['Last Surprise %'] > 0).mean() * 100:.0f}%" if len(season) else "—")
        k[2].metric("Median profit growth YoY", fmt(season["Profit YoY %"].median(), 1, "%"))
        k[3].metric("Median revenue growth YoY", fmt(season["Revenue YoY %"].median(), 1, "%"))
        k[4].metric("Median EPS growth YoY", fmt(season["EPS YoY %"].median(), 1, "%") if "EPS YoY %" in season else "—")
        k[5].metric("Reporting next 14 days", int(((r["Next dt"] >= today) & (r["Next dt"] <= today + pd.Timedelta(days=14))).sum()))
        st.caption("Yahoo Finance consolidated figures. Revenue/profit YoY is blank when Yahoo lacks the same quarter "
                   "last year or its P&L for a company is out of date (common for banks); EPS YoY uses reported EPS and "
                   "covers almost every stock. "
                   "Next-result dates come from NSE board-meeting notices when available, otherwise Yahoo's estimate.")

        st.markdown("### 📅 Upcoming results")
        days = st.slider("Next N days", 7, 90, 30, key="res_days")
        upc = r[(r["Next dt"] >= today) & (r["Next dt"] <= today + pd.Timedelta(days=days))].sort_values("Next dt")
        st.dataframe(upc[["Next Result", "Symbol", "Company", "Industry", "Next EPS Est", "Beats (last 4)",
                          "Avg Surprise % (last 4)", "Price", "1M %"]].round(2), hide_index=True, width="stretch")

        st.markdown("### Latest results")
        c1, c2 = st.columns(2)
        sort_by = c1.selectbox("Sort by", ["Last Result", "EPS YoY %", "Profit YoY %", "Revenue YoY %", "Last Surprise %",
                                            "Op Margin Chg pp"], key="res_sort")
        only_recent = c2.checkbox("Only reported in last 30 days", value=False, key="res_recent")
        lr = r.dropna(subset=["Last Result"])
        if only_recent:
            lr = lr[lr["Last dt"] >= today - pd.Timedelta(days=30)]
        st.dataframe(lr.sort_values(sort_by, ascending=False)[[
            "Last Result", "Symbol", "Company", "Industry", "Latest Quarter", "Revenue Cr", "Revenue YoY %",
            "Revenue QoQ %", "Profit Cr", "Profit YoY %", "Profit QoQ %", "Op Margin %", "Op Margin Chg pp",
            "Last EPS", "EPS YoY %", "Last EPS Est", "Last Surprise %", "Beats (last 4)", "1D %"]].round(2),
            hide_index=True, width="stretch", height=480)

        st.markdown("### Results by industry (latest quarter)")
        ind = lr.groupby("Industry").agg(Stocks=("Symbol", "count"),
                                         **{"Median EPS YoY %": ("EPS YoY %", "median"),
                                            "Median profit YoY %": ("Profit YoY %", "median"),
                                            "Median revenue YoY %": ("Revenue YoY %", "median"),
                                            "Beat rate %": ("Last Surprise %", lambda s: (s.dropna() > 0).mean() * 100)}
                                         ).round(1).reset_index().sort_values("Median EPS YoY %", ascending=False)
        st.plotly_chart(px.bar(ind, x="Industry", y=["Median revenue YoY %", "Median EPS YoY %"], barmode="group",
                               height=420), width="stretch")
        st.dataframe(ind, hide_index=True, width="stretch")

        filings = load("recent_filings.csv")
        if not filings.empty:
            with st.expander(f"Result filings on NSE in the last 5 days ({filings['Symbol'].nunique()} companies)"):
                st.dataframe(filings, hide_index=True, width="stretch")


# ==========================================================================
# 1. MACRO
# ==========================================================================
with tabs[0]:
    fred = load("macro_fred.csv")
    mospi = load("macro_mospi.csv")
    flows = load("flows.csv")

    def fred_series(sid: str) -> pd.Series:
        if fred.empty:
            return pd.Series(dtype=float)
        d = fred[fred["Series"] == sid]
        return pd.Series(d["Value"].values, index=pd.to_datetime(d["Date"])).sort_index()

    def mospi_series(label: str) -> pd.Series:
        if mospi.empty:
            return pd.Series(dtype=float)
        d = mospi[mospi["Series"] == label]
        return pd.Series(d["Value"].values, index=pd.to_datetime(d["Date"])).sort_index()

    in10, us10, call = fred_series("INDIRLTLT01STM"), fred_series("DGS10"), fred_series("IRSTCI01INM156N")
    cli, fedfunds = fred_series("INDLOLITOAASTSAM"), fred_series("FEDFUNDS")
    cpi, iip = mospi_series("CPI inflation % (YoY, combined)"), mospi_series("IIP growth % (YoY, general)")
    inr = idx.get("USD/INR", pd.Series(dtype=float))
    gold_inr = (idx["Gold (USD/oz)"] * inr / 31.1035 * 10).dropna() if "Gold (USD/oz)" in idx else pd.Series(dtype=float)
    brent_inr = (idx["Brent Crude"] * inr).dropna() if "Brent Crude" in idx else pd.Series(dtype=float)

    st.subheader("India macro dashboard")
    tiles = [
        ("USD/INR", inr, 2, 7, True),
        ("India VIX", idx.get("India VIX", pd.Series(dtype=float)), 2, 7, True),
        ("Brent ($/bbl)", idx.get("Brent Crude", pd.Series(dtype=float)), 1, 7, True),
        ("Gold (₹/10g)", gold_inr, 0, 7, True),
        ("Dollar Index", idx.get("Dollar Index", pd.Series(dtype=float)), 2, 7, True),
    ]
    cols = st.columns(len(tiles))
    for c, (name, s, d, mx, daily) in zip(cols, tiles):
        v, dt = last_valid(s)
        c.metric(name, fmt(v, d), fmt(pct_change_n(s, 21), 1, "% 1M", sign=True), delta_color="off")
        c.caption(stale_note(dt, mx))

    tiles2 = [
        ("India 10Y G-sec", in10, "%", 60), ("US 10Y", us10, "%", 10),
        ("Call money rate", call, "%", 60), ("CPI inflation YoY", cpi, "%", 75),
        ("IIP growth YoY", iip, "%", 90), ("OECD CLI India", cli, "", 90),
    ]
    cols = st.columns(len(tiles2))
    for c, (name, s, suf, mx) in zip(cols, tiles2):
        v, dt = last_valid(s)
        prev = s.dropna().iloc[-2] if len(s.dropna()) > 1 else np.nan
        c.metric(name, fmt(v, 2, suf), fmt(v - prev, 2, " vs prev", sign=True) if pd.notna(prev) else None,
                 delta_color="off")
        c.caption(stale_note(dt, mx))
    st.caption("Sources: Yahoo Finance (markets), FRED/OECD (yields, call money, leading indicator), "
               "MOSPI (CPI, IIP). ⚠️ marks a series that has not updated recently — MOSPI is moving CPI to a "
               "new 2024 base, so the old series may stop updating.")

    # --- Auto-generated market drivers (replaces the old static list) ---
    st.markdown("### 🚨 What is driving the market now")
    drivers = []
    if not flows.empty:
        f = flows.copy()
        f["Date"] = pd.to_datetime(f["Date"])
        fii = f[f["Category"] == "FII"].sort_values("Date").tail(5)
        dii = f[f["Category"] == "DII"].sort_values("Date").tail(5)
        fsum, dsum = fii["Net Cr"].sum(), dii["Net Cr"].sum()
        drivers.append(("FII flows", f"Net ₹{fsum:,.0f} Cr over last {len(fii)} recorded sessions; DII ₹{dsum:,.0f} Cr",
                        "🟢 Supportive" if fsum > 0 else "🔴 Selling pressure"))
    v, _ = last_valid(idx.get("India VIX", pd.Series(dtype=float)))
    if pd.notna(v):
        drivers.append(("Volatility (India VIX)", f"{v:.1f}",
                        "🟢 Calm" if v < 14 else "⚪ Normal" if v < 20 else "🔴 Fearful"))
    ch = pct_change_n(inr, 21)
    if pd.notna(ch):
        drivers.append(("Rupee", f"USD/INR {ch:+.1f}% in 1M",
                        "🔴 Rupee weakening" if ch > 1 else "🟢 Rupee firming" if ch < -1 else "⚪ Stable"))
    ch = pct_change_n(idx.get("Brent Crude", pd.Series(dtype=float)), 21)
    if pd.notna(ch):
        drivers.append(("Crude oil", f"Brent {ch:+.1f}% in 1M",
                        "🔴 Import-bill risk" if ch > 8 else "🟢 Tailwind" if ch < -8 else "⚪ Neutral"))
    v10, _ = last_valid(in10)
    vus, _ = last_valid(us10)
    if pd.notna(v10) and pd.notna(vus):
        spread = v10 - vus
        drivers.append(("India–US yield gap", f"{spread:.2f} pp",
                        "🔴 Thin — FPI debt outflow risk" if spread < 2.5 else "🟢 Comfortable"))
    val = load("valuation.csv")
    if not val.empty:
        n50 = val[val["Index"] == "NIFTY 50"].sort_values("Date")
        if len(n50):
            pe = n50["PE"].iloc[-1]
            ey = 100 / pe if pe else np.nan
            gap = ey - v10 if pd.notna(v10) else np.nan
            drivers.append(("Valuation", f"Nifty P/E {pe:.1f}, earnings yield {ey:.2f}% vs 10Y {fmt(v10, 2)}%",
                            "🔴 Expensive vs bonds" if pd.notna(gap) and gap < -2.5 else "⚪ Fair"))
    b = load_ts("breadth.csv")
    if not b.empty:
        p200 = b["pct_above_200dma"].iloc[-1]
        drivers.append(("Breadth", f"{p200:.0f}% of Nifty 500 above 200DMA",
                        "🟢 Broad uptrend" if p200 > 60 else "🔴 Narrow / weak" if p200 < 40 else "⚪ Mixed"))
    st.dataframe(pd.DataFrame(drivers, columns=["Driver", "Reading", "Signal"]),
                 hide_index=True, width="stretch")

    c1, c2 = st.columns(2)
    with c1:
        fig = go.Figure()
        for s, name in ((in10, "India 10Y"), (us10, "US 10Y"), (call, "India call money"), (fedfunds, "US Fed funds")):
            if len(s):
                fig.add_trace(go.Scatter(x=s.index, y=s.values, name=name, mode="lines"))
        fig.update_layout(title="Interest rates (%)", height=360, legend=dict(orientation="h"))
        st.plotly_chart(fig, width="stretch")
    with c2:
        fig = go.Figure()
        for s, name in ((cpi, "CPI inflation YoY %"), (iip, "IIP growth YoY %")):
            if len(s):
                fig.add_trace(go.Scatter(x=s.index, y=s.values, name=name, mode="lines+markers"))
        fig.update_layout(title="Inflation & industrial growth", height=360, legend=dict(orientation="h"))
        st.plotly_chart(fig, width="stretch")

    c1, c2 = st.columns(2)
    with c1:
        fig = make_subplots(specs=[[{"secondary_y": True}]])
        if len(inr):
            fig.add_trace(go.Scatter(x=inr.index, y=inr, name="USD/INR"), secondary_y=False)
        if "Dollar Index" in idx:
            fig.add_trace(go.Scatter(x=idx.index, y=idx["Dollar Index"], name="Dollar Index"), secondary_y=True)
        fig.update_layout(title="Rupee vs dollar strength", height=360, legend=dict(orientation="h"))
        st.plotly_chart(fig, width="stretch")
    with c2:
        fig = make_subplots(specs=[[{"secondary_y": True}]])
        if len(brent_inr):
            fig.add_trace(go.Scatter(x=brent_inr.index, y=brent_inr, name="Brent in ₹/bbl"), secondary_y=False)
        if len(cli):
            fig.add_trace(go.Scatter(x=cli.index, y=cli, name="OECD CLI India"), secondary_y=True)
        fig.update_layout(title="Crude in rupees & growth momentum", height=360, legend=dict(orientation="h"))
        st.plotly_chart(fig, width="stretch")

    st.markdown("### Global markets")
    g = []
    for name in list(GLOBAL_MARKETS) + ["Nifty 50"]:
        if name in idx:
            s = idx[name]
            v, dt = last_valid(s)
            g.append({"Market": name, "Last": round(v, 2), "1W %": pct_change_n(s, 5), "1M %": pct_change_n(s, 21),
                      "3M %": pct_change_n(s, 63), "1Y %": pct_change_n(s, 252), "As of": dt.date() if dt is not None else None})
    st.dataframe(pd.DataFrame(g).round(1), hide_index=True, width="stretch")


# ==========================================================================
# 2. MARKET PULSE
# ==========================================================================
with tabs[1]:
    st.subheader("Indices")
    rows = []
    for name in BROAD_INDICES:
        if name in idx:
            s = idx[name]
            v, _ = last_valid(s)
            rows.append({"Index": name, "Last": round(v, 1), "1D %": pct_change_n(s, 1), "1W %": pct_change_n(s, 5),
                         "1M %": pct_change_n(s, 21), "3M %": pct_change_n(s, 63), "1Y %": pct_change_n(s, 252),
                         "3Y %": pct_change_n(s, 756),
                         "From high %": (v / s.dropna().tail(252).max() - 1) * 100})
    st.dataframe(pd.DataFrame(rows).round(1), hide_index=True, width="stretch")

    period = st.select_slider("Chart window", ["3M", "6M", "1Y", "3Y", "5Y"], value="1Y", key="pulse_win")
    ndays = {"3M": 63, "6M": 126, "1Y": 252, "3Y": 756, "5Y": 1260}[period]
    w = idx[[c for c in BROAD_INDICES if c in idx]].dropna(how="all").tail(ndays)
    reb = w / w.bfill().iloc[0] * 100
    st.plotly_chart(px.line(reb, title=f"Large vs mid vs small caps (rebased to 100, {period})", height=380),
                    width="stretch")

    b = load_ts("breadth.csv")
    if not b.empty:
        st.markdown("### Breadth — is the rally broad or narrow?")
        bw = b.tail(ndays)
        c1, c2 = st.columns(2)
        with c1:
            fig = go.Figure()
            fig.add_trace(go.Scatter(x=bw.index, y=bw["pct_above_50dma"], name="% above 50DMA"))
            fig.add_trace(go.Scatter(x=bw.index, y=bw["pct_above_200dma"], name="% above 200DMA"))
            fig.add_hline(y=50, line_dash="dot")
            fig.update_layout(title="Nifty 500: % of stocks above moving averages", height=360,
                              yaxis_range=[0, 100], legend=dict(orientation="h"))
            st.plotly_chart(fig, width="stretch")
        with c2:
            fig = go.Figure()
            fig.add_trace(go.Bar(x=bw.index, y=bw["new_52w_highs"], name="New 52W highs"))
            fig.add_trace(go.Bar(x=bw.index, y=-bw["new_52w_lows"], name="New 52W lows"))
            fig.update_layout(title="New highs vs new lows", height=360, barmode="relative",
                              legend=dict(orientation="h"))
            st.plotly_chart(fig, width="stretch")
        fig = make_subplots(specs=[[{"secondary_y": True}]])
        fig.add_trace(go.Scatter(x=bw.index, y=bw["ad_line"], name="Advance-decline line"), secondary_y=False)
        if "Nifty 500" in idx:
            fig.add_trace(go.Scatter(x=bw.index, y=idx["Nifty 500"].reindex(bw.index), name="Nifty 500"),
                          secondary_y=True)
        fig.update_layout(title="A/D line vs Nifty 500 (divergence = warning)", height=340, legend=dict(orientation="h"))
        st.plotly_chart(fig, width="stretch")
        st.caption("Built from today's Nifty 500 members, so older history has some survivorship bias.")

    c1, c2 = st.columns(2)
    with c1:
        st.markdown("### FII / DII cash flows")
        flows = load("flows.csv")
        if flows.empty:
            st.info("No flow data yet.")
        else:
            f = flows.copy()
            f["Date"] = pd.to_datetime(f["Date"])
            piv = f.pivot_table(index="Date", columns="Category", values="Net Cr").sort_index()
            fig = go.Figure([go.Bar(x=piv.index, y=piv[c], name=c) for c in piv.columns])
            fig.update_layout(title="Net buying (₹ Cr) — history builds from first pipeline run", height=340,
                              barmode="group", legend=dict(orientation="h"))
            st.plotly_chart(fig, width="stretch")
            st.dataframe(piv.tail(10).sort_index(ascending=False), width="stretch")
    with c2:
        st.markdown("### Valuation (NSE)")
        val = load("valuation.csv")
        if val.empty:
            st.info("No valuation data yet.")
        else:
            latest = val.sort_values("Date").groupby("Index").tail(1)
            latest["Earnings yield %"] = (100 / latest["PE"]).round(2)
            st.dataframe(latest[["Index", "Date", "PE", "PB", "DivYield", "Earnings yield %"]],
                         hide_index=True, width="stretch")
            n50 = val[val["Index"] == "NIFTY 50"].copy()
            if len(n50) > 1:
                n50["Date"] = pd.to_datetime(n50["Date"])
                st.plotly_chart(px.line(n50, x="Date", y="PE", title="Nifty 50 P/E (tracked since first run)",
                                        height=260), width="stretch")

    c1, c2 = st.columns(2)
    with c1:
        if "India VIX" in idx:
            v = idx["India VIX"].dropna().tail(ndays)
            fig = px.line(v, title="India VIX (fear gauge)", height=300)
            fig.add_hrect(y0=20, y1=max(40, v.max()), opacity=0.1, fillcolor="red", line_width=0)
            fig.update_layout(showlegend=False)
            st.plotly_chart(fig, width="stretch")
    with c2:
        pcr = load("pcr.csv")
        if not pcr.empty:
            last = pcr.iloc[-1]
            st.metric("Nifty put/call ratio (OI, nearest expiry)", fmt(last["PCR"], 2),
                      help=">1.3 often = heavy hedging/oversold; <0.7 often = complacent/overbought")
            st.caption(f"as of {last['Date']} · expiry {last['Expiry']}")
            if len(pcr) > 1:
                st.plotly_chart(px.line(pcr, x="Date", y="PCR", height=220), width="stretch")
        ad = load("market_ad.csv")
        if not ad.empty:
            a = ad.iloc[-1]
            st.metric("All NSE stocks: advances / declines", f"{int(a['Advances'])} / {int(a['Declines'])}")


# ==========================================================================
# 3. SECTORS
# ==========================================================================
with tabs[2]:
    st.subheader("Sector indices")
    srows = []
    for name in SECTOR_INDICES:
        if name in idx:
            s = idx[name]
            srows.append({"Sector": name, **{p: pct_change_n(s, n) for p, n in
                                             (("1W", 5), ("1M", 21), ("3M", 63), ("6M", 126), ("1Y", 252), ("3Y", 756))}})
    sdf = pd.DataFrame(srows).set_index("Sector")
    if not sdf.empty:
        st.plotly_chart(px.imshow(sdf.round(1), text_auto=True, color_continuous_scale="RdYlGn",
                                  color_continuous_midpoint=0, aspect="auto",
                                  title="Sector index returns (%)", height=520), width="stretch")

    st.markdown("### Sector rotation (relative strength vs Nifty 50)")
    st.caption("Right = outperforming Nifty, up = improving. Leading (top-right) → Weakening (bottom-right) → "
               "Lagging (bottom-left) → Improving (top-left). Simplified RRG: 13-week RS ratio and its 4-week momentum.")
    if "Nifty 50" in idx:
        wk = idx.resample("W-FRI").last()
        pts = []
        for name in SECTOR_INDICES:
            if name not in wk:
                continue
            rs = (wk[name] / wk["Nifty 50"]).dropna()
            if len(rs) < 30:
                continue
            ratio = 100 * rs / rs.rolling(13).mean()
            mom = 100 * ratio / ratio.shift(4)
            for lag in range(4, -1, -1):  # short tail
                pts.append({"Sector": name, "RS-Ratio": ratio.iloc[-1 - lag], "RS-Momentum": mom.iloc[-1 - lag],
                            "Week": -lag, "size": 12 if lag == 0 else 5})
        rrg = pd.DataFrame(pts).dropna()
        if not rrg.empty:
            fig = px.line(rrg, x="RS-Ratio", y="RS-Momentum", color="Sector", markers=True, height=560)
            head = rrg[rrg["Week"] == 0]
            fig.add_trace(go.Scatter(x=head["RS-Ratio"], y=head["RS-Momentum"], text=head["Sector"],
                                     mode="text", textposition="top center", showlegend=False))
            fig.add_vline(x=100, line_dash="dot")
            fig.add_hline(y=100, line_dash="dot")
            st.plotly_chart(fig, width="stretch")

    st.markdown("### Nifty 500 industries (from member stocks)")
    sel_p = st.select_slider("Period", ["1W", "1M", "3M", "6M", "1Y", "3Y"], value="3M", key="ind_p")
    col = f"{sel_p} %"
    d = n500.dropna(subset=[col]).copy()
    d["w"] = d.get("Market Cap Cr", pd.Series(np.nan, index=d.index)).fillna(0)
    grp = d.groupby("Industry").apply(lambda g: pd.Series({
        "Stocks": len(g),
        "Median %": g[col].median(),
        "Mcap-weighted %": np.average(g[col], weights=g["w"]) if g["w"].sum() > 0 else np.nan,
        "% above 200DMA": (g["Above 200DMA"] == True).mean() * 100,  # noqa: E712
    }), include_groups=False).sort_values("Mcap-weighted %", ascending=False).round(1).reset_index()
    fig = px.bar(grp, x="Industry", y=["Median %", "Mcap-weighted %"], barmode="group", height=420,
                 title=f"Industry return, {sel_p} (median and market-cap weighted)")
    st.plotly_chart(fig, width="stretch")
    st.dataframe(grp, hide_index=True, width="stretch")
    pick = st.selectbox("Drill into industry", grp["Industry"], key="ind_drill")
    st.dataframe(n500[n500["Industry"] == pick][["Symbol", "Company", "Price", *RET_COLS, "Signal", "RSI",
                                                  "RS 3M pp", "PE", "Market Cap Cr"]]
                 .sort_values(col, ascending=False).round(2), hide_index=True, width="stretch")


# ==========================================================================
# 4. SCANNER
# ==========================================================================
with tabs[3]:
    st.subheader("Nifty 500 scanner (+ theme stocks)")
    f1, f2, f3, f4 = st.columns(4)
    inds = f1.multiselect("Industry", sorted(scan["Industry"].dropna().unique()))
    sigs = f2.multiselect("Signal", sc.SIGNAL_ORDER)
    cap = f3.selectbox("Size", ["All", "Large (>₹80k Cr)", "Mid (₹25k–80k Cr)", "Small (<₹25k Cr)"])
    trend = f4.selectbox("Trend", ["All", "Above 200DMA", "Below 200DMA"])
    g1, g2, g3, g4 = st.columns(4)
    pe_max = g1.number_input("Max P/E (0 = off)", 0, 500, 0)
    roe_min = g2.number_input("Min ROE % (0 = off)", 0, 100, 0)
    near_high = g3.checkbox("Within 5% of 52W high")
    high_deliv = g4.checkbox("Delivery % above 20D average")
    f = scan.copy()
    if inds:
        f = f[f["Industry"].isin(inds)]
    if sigs:
        f = f[f["Signal"].isin(sigs)]
    if "Market Cap Cr" in f and cap != "All":
        m = f["Market Cap Cr"]
        f = f[(m > 80000) if cap.startswith("Large") else ((m >= 25000) & (m <= 80000)) if cap.startswith("Mid") else (m < 25000)]
    if trend != "All":
        f = f[f["Above 200DMA"] == (trend == "Above 200DMA")]
    if pe_max and "PE" in f:
        f = f[(f["PE"] > 0) & (f["PE"] <= pe_max)]
    if roe_min and "ROE %" in f:
        f = f[f["ROE %"] >= roe_min]
    if near_high:
        f = f[f["From 52W High %"] >= -5]
    if high_deliv and "Deliv %" in f:
        f = f[f["Deliv %"] > f["Deliv % 20D avg"]]
    show = ["Symbol", "Company", "Industry", "Price", "Signal", *RET_COLS, "Vol Adj Mom", "Mom 12-1 %",
            "RS 3M pp", "RS 1Y pp", "RSI", "From 52W High %", "Volume Ratio", "Deliv %", "Deliv % 20D avg",
            "Market Cap Cr", "PE", "PB", "ROE %", "EPS Growth %", "Debt/Equity", "Promoter/Insider %"]
    show = [c for c in show if c in f]
    st.caption(f"{len(f)} stocks. 'Vol Adj Mom' = 6-1 and 12-1 month momentum divided by volatility. "
               "'RS pp' = return minus Nifty 50 return. Returns are blank (not shortened) when a stock lacks the history.")
    st.dataframe(f[show].sort_values("Vol Adj Mom", ascending=False).round(2),
                 hide_index=True, width="stretch", height=560)
    st.download_button("⬇️ Download CSV", f[show].to_csv(index=False), "khaata_scan.csv", "text/csv")

    st.markdown("### 🏆 Top 10 by volatility-adjusted momentum (Nifty 500)")
    top = n500.nlargest(10, "Vol Adj Mom")
    st.dataframe(top[["Symbol", "Industry", "Price", "1M %", "6M %", "1Y %", "Vol Adj Mom", "RS 1Y pp", "Signal"]].round(2),
                 hide_index=True, width="stretch")
    telegram_button("📤 Send Top 10 momentum to Telegram",
                    lambda: "<b>🚨 Top 10 momentum (vol-adjusted)</b>\n\n" + "\n".join(
                        f"• {r.Symbol} ₹{r.Price:,.2f} | 1Y {fmt(r['1Y %'])}% | score {r['Vol Adj Mom']:.2f}"
                        for _, r in top.iterrows()), "tg_top10")


# ==========================================================================
# 5. SIGNALS
# ==========================================================================
with tabs[4]:
    st.subheader("Buy / sell signals")
    st.markdown("""**One rule set — the same one the Telegram scanner uses:**
- 🟢 **STRONG BUY**: RSI < 40 and Chaikin money flow > 0 (oversold, money still coming in)
- 🟩 **WEAK BUY**: RSI < 40
- 🔴 **STRONG SELL**: below 50DMA **and** MACD below signal
- 🟠 **WEAK SELL**: below 50DMA **or** MACD below signal
- ⚪ **HOLD**: none of the above""")
    summary = load("backtest_summary.csv")
    gate_ok, gate_msg = sc.telegram_quality_gate(summary[summary["group"] == "ALL RSI<40 ENTRIES"]) \
        if not summary.empty else (False, "No backtest yet")
    (st.success if gate_ok else st.warning)(f"Quality gate: {gate_msg}")
    counts = n500["Signal"].value_counts()
    cc = st.columns(5)
    for c, k in zip(cc, sc.SIGNAL_ORDER):
        c.metric(f"{sc.SIGNAL_EMOJI[k]} {k}", int(counts.get(k, 0)))
    only = st.radio("Show", sc.SIGNAL_ORDER[:4], horizontal=True, key="sig_show")
    sel = scan[scan["Signal"] == only].copy()
    sel = sel.sort_values("Vol Adj Mom", ascending=only.endswith("SELL"))
    st.dataframe(sel[["Symbol", "Industry", "Price", "RSI", "CMF", "Above 200DMA", "Vol Adj Mom", "1M %", "3M %",
                      "Stop (2ATR)", "Target 2R", "Target 3R", "Volume Ratio", "Deliv %"]].round(2),
                 hide_index=True, width="stretch")
    st.caption("BUYs in stocks still above their 200DMA (pullbacks in an uptrend) have historically been more reliable "
               "than BUYs in downtrends — use the 'Above 200DMA' column.")

    if not summary.empty:
        st.markdown("### Backtest of the BUY rule (Nifty 500, last 5 years)")
        st.caption("One entry per dip (first day RSI crosses below 40, then 20-session lock-out), returns net of "
                   f"{sc.ROUND_TRIP_COST_PCT}% round-trip cost, compared with Nifty 50 over the same window. "
                   "Uses today's index members, so results are somewhat flattered by survivorship.")
        st.dataframe(summary.round(2), hide_index=True, width="stretch")
        trades = load("backtest_recent_trades.csv")
        if not trades.empty:
            with st.expander("Most recent backtest entries"):
                st.dataframe(trades.sort_values("Date", ascending=False), hide_index=True, width="stretch")

    def signal_msg():
        lines = [f"<b>🚨 Khaata signals</b> ({meta.get('last_session')})", f"Gate: {gate_msg}"]
        for k in ["STRONG BUY", "STRONG SELL"]:
            g = scan[scan["Signal"] == k].sort_values("Vol Adj Mom", ascending=k.endswith("SELL")).head(15)
            lines.append(f"\n<b>{sc.SIGNAL_EMOJI[k]} {k}</b> ({int((scan['Signal'] == k).sum())})")
            lines += [f"• {r.Symbol} ₹{r.Price:,.2f} | RSI {r.RSI:.0f} | SL ₹{r['Stop (2ATR)']:,.0f}" for _, r in g.iterrows()]
        return "\n".join(lines)
    telegram_button("📤 Send signals to Telegram", signal_msg, "tg_signals")


# ==========================================================================
# 6. STOCK DETAIL
# ==========================================================================
with tabs[5]:
    st.subheader("Single stock")
    syms = scan.sort_values("Symbol")["Symbol"].tolist()
    default = syms.index("RELIANCE") if "RELIANCE" in syms else 0
    s = st.selectbox("Stock", syms, index=default, key="stock_pick")
    r = scan[scan["Symbol"] == s].iloc[0]
    st.markdown(f"**{r.get('Company') or s}** · {r['Industry']} · Signal: {sc.SIGNAL_EMOJI.get(r['Signal'], '')} {r['Signal']}")
    k = st.columns(6)
    k[0].metric("Price", fmt(r["Price"], 2))
    k[1].metric("1Y", fmt(r["1Y %"], 1, "%"))
    k[2].metric("vs Nifty 1Y", fmt(r.get("RS 1Y pp"), 1, " pp", sign=True))
    k[3].metric("RSI", fmt(r["RSI"], 0))
    k[4].metric("From 52W high", fmt(r["From 52W High %"], 1, "%"))
    k[5].metric("Max DD 3Y", fmt(r["Max DD 3Y %"], 0, "%"))
    k = st.columns(6)
    for c, (lab, key, d_, suf) in zip(k, [("Market cap", "Market Cap Cr", 0, " Cr"), ("P/E", "PE", 1, ""),
                                         ("P/B", "PB", 1, ""), ("ROE", "ROE %", 1, "%"),
                                         ("EPS growth", "EPS Growth %", 1, "%"), ("Promoter/insider", "Promoter/Insider %", 1, "%")]):
        c.metric(lab, fmt(r.get(key), d_, suf))
    with st.spinner("Loading chart…"):
        h = fetch_ohlc(sc.yahoo_symbol(s))
    if not h.empty:
        ind = sc.add_indicators(h)
        fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.72, 0.28], vertical_spacing=0.03)
        fig.add_trace(go.Candlestick(x=h.index, open=h["Open"], high=h["High"], low=h["Low"], close=h["Close"], name=s), 1, 1)
        fig.add_trace(go.Scatter(x=ind.index, y=ind["SMA50"], name="50DMA", line=dict(width=1)), 1, 1)
        fig.add_trace(go.Scatter(x=ind.index, y=ind["SMA200"], name="200DMA", line=dict(width=1)), 1, 1)
        fig.add_trace(go.Scatter(x=ind.index, y=ind["RSI14"], name="RSI", line=dict(width=1)), 2, 1)
        fig.add_hline(y=40, line_dash="dot", row=2, col=1)
        fig.add_hline(y=70, line_dash="dot", row=2, col=1)
        fig.update_layout(height=620, xaxis_rangeslider_visible=False, legend=dict(orientation="h"))
        st.plotly_chart(fig, width="stretch")
    dl = load("delivery.csv")
    if not dl.empty:
        ds = dl[dl["Symbol"] == s]
        if len(ds):
            st.plotly_chart(px.bar(ds, x="Date", y="Deliv %", title="Delivery % (share of traded volume actually taken delivery)",
                                   height=260), width="stretch")
    rq = load("results_quarters.csv")
    rs_ = results_df[results_df["Symbol"] == s] if not results_df.empty else pd.DataFrame()
    if not rs_.empty:
        x = rs_.iloc[0]
        st.markdown(f"**Results** · next: {x.get('Next Result') or '—'} · last: {x.get('Last Result') or '—'} · "
                    f"EPS surprise last: {fmt(x.get('Last Surprise %'), 1, '%', sign=True)} · "
                    f"beats in last 4: {fmt(x.get('Beats (last 4)'), 0)}")
    if not rq.empty and (rq["Symbol"] == s).any():
        q = rq[rq["Symbol"] == s]
        fig = make_subplots(specs=[[{"secondary_y": True}]])
        fig.add_trace(go.Bar(x=q["Quarter"], y=q["Revenue Cr"], name="Revenue ₹Cr"), secondary_y=False)
        fig.add_trace(go.Bar(x=q["Quarter"], y=q["Net Profit Cr"], name="Net profit ₹Cr"), secondary_y=False)
        if "Operating Profit Cr" in q:
            fig.add_trace(go.Scatter(x=q["Quarter"], y=q["Operating Profit Cr"] / q["Revenue Cr"] * 100,
                                     name="Operating margin %", mode="lines+markers"), secondary_y=True)
        fig.update_layout(title="Quarterly results (consolidated)", height=320, barmode="group",
                          legend=dict(orientation="h"))
        st.plotly_chart(fig, width="stretch")
    deals_df = load("deals.csv")
    if not deals_df.empty and (deals_df["Symbol"] == s).any():
        st.markdown("**Recent bulk/block deals**")
        st.dataframe(deals_df[deals_df["Symbol"] == s], hide_index=True, width="stretch")


# ==========================================================================
# 7. PORTFOLIO BUILDER
# ==========================================================================
def interpolate(risk, v1, v5, v10):
    return v1 + (v5 - v1) * (risk - 1) / 4 if risk <= 5 else v5 + (v10 - v5) * (risk - 5) / 5


def cap_weights(weights, max_w):
    w = np.array(weights, dtype=float)
    for _ in range(100):
        excess = np.sum(np.clip(w - max_w, 0, None))
        if excess < 1e-9:
            break
        w = np.clip(w, None, max_w)
        free = w < max_w
        if not free.any():
            break
        w[free] += excess * w[free] / w[free].sum()
    return w / w.sum()


with tabs[6]:
    st.subheader("💼 Portfolio builder")
    st.caption("A quantitative screening model, not financial advice and not a return forecast.")
    c1, c2, c3 = st.columns(3)
    amount = c1.number_input("Investment amount (₹)", min_value=1000, value=40000, step=1000)
    horizon = c2.select_slider("Horizon", ["Under 6 months", "6-24 months", "3+ years"], value="6-24 months")
    risk = c3.slider("Risk tolerance (1-10)", 1, 10, 5)
    c3.write(f"Profile: **{'Conservative' if risk <= 3 else 'Balanced' if risk <= 7 else 'Aggressive'}**")

    if st.button("Build portfolio"):
        num_pos = int(round(interpolate(risk, 18, 13, 10)))
        num_pos = min(num_pos, max(3, int(amount // 3000)))
        max_w = interpolate(risk, 0.07, 0.10, 0.15)
        max_sec = interpolate(risk, 0.20, 0.25, 0.35)
        vol_cap = interpolate(risk, 0.30, 0.45, 0.80)
        liq_floor = interpolate(risk, 50, 20, 10)
        stop_mult = interpolate(risk, 3.0, 2.5, 2.0)
        st.write(f"Holdings: **{num_pos}** · max stock weight **{max_w:.0%}** · max sector **{max_sec:.0%}** · "
                 f"max volatility **{vol_cap:.0%}** · min daily turnover **₹{liq_floor:.0f} Cr**")

        e = n500[(n500["History"] >= 252) & (n500["Above 200DMA"] == True) & (n500["3M %"] > 0)  # noqa: E712
                 & (n500["Volatility 1Y"] <= vol_cap) & (n500["Turnover Cr (20D)"] >= liq_floor)].copy()
        if e.empty:
            st.error("No stocks pass the filters at this risk level.")
            st.stop()
        rank = lambda s: s.rank(pct=True)  # noqa: E731
        if horizon == "Under 6 months":
            pull = e["RSI"].between(30, 50).astype(float)
            e["Score"] = 0.4 * pull + 0.3 * rank(e["3M %"]) + 0.3 * e["Above 50DMA"].astype(float)
        elif horizon == "6-24 months":
            e["Score"] = 0.5 * rank(e["Vol Adj Mom"]) + 0.25 * rank(e["6M %"]) + 0.25 * e["Above 50DMA"].astype(float)
        else:
            consistency = (e[["1Y %", "3Y %", "5Y %"]] > 0).sum(axis=1) / 3
            quality = rank(e["ROE %"]) if "ROE %" in e else 0.5
            e["Score"] = 0.3 * consistency + 0.3 * rank(-e["Max DD 3Y %"].abs()) + 0.2 * rank(-e["Volatility 1Y"]) \
                + 0.2 * (quality.fillna(0.5) if hasattr(quality, "fillna") else quality)
        lowvol_w = (10 - risk) / 10 * 0.4
        e["Score"] = e["Score"] * (1 - lowvol_w) + rank(-e["Volatility 1Y"]) * lowvol_w
        e = e.sort_values("Score", ascending=False)

        limit = max(1, math.ceil(max_sec * num_pos))
        picked, per_sec = [], {}
        for _, c in e.iterrows():
            if per_sec.get(c["Industry"], 0) < limit:
                picked.append(c)
                per_sec[c["Industry"]] = per_sec.get(c["Industry"], 0) + 1
            if len(picked) >= num_pos:
                break
        p = pd.DataFrame(picked).reset_index(drop=True)
        inv = 1 / p["Volatility 1Y"].clip(lower=0.05)
        p["Weight"] = cap_weights((inv / inv.sum()).tolist(), max(max_w, 1 / len(p)))
        p["Target"] = p["Weight"] * amount
        p["Shares"] = np.floor(p["Target"] / p["Price"]).astype(int)
        p["Invested"] = p["Shares"] * p["Price"]
        left = amount - p["Invested"].sum()
        while True:
            gap = (p["Target"] - p["Invested"]).where(p["Price"] <= left)
            if gap.dropna().empty:
                break
            i = gap.idxmax()
            p.loc[i, "Shares"] += 1
            p.loc[i, "Invested"] += p.loc[i, "Price"]
            left -= p.loc[i, "Price"]
        p["Stop"] = p["Price"] - stop_mult * p["ATR"]
        invested = p["Invested"].sum()
        m = st.columns(4)
        m[0].metric("Budget", f"₹{amount:,.0f}")
        m[1].metric("Invested", f"₹{invested:,.0f}")
        m[2].metric("Left over", f"₹{amount - invested:,.0f}")
        m[3].metric("Deployed", f"{invested / amount:.1%}")
        st.plotly_chart(px.pie(p[p["Invested"] > 0], values="Invested", names="Symbol", hole=0.45,
                               title="Allocation"), width="stretch")
        p["Weight %"] = (p["Invested"] / amount * 100).round(2)
        out = p[["Symbol", "Industry", "Price", "Weight %", "Shares", "Invested", "Stop", "Vol Adj Mom", "3M %", "RSI",
                 "Volatility 1Y", "Score"]].round(2)
        st.dataframe(out, hide_index=True, width="stretch")
        st.download_button("⬇️ Download portfolio CSV", out.to_csv(index=False), "khaata_portfolio.csv", "text/csv")

        st.markdown("### Historical risk check (these stocks, these weights)")
        with st.spinner("Downloading history…"):
            closes = pd.DataFrame({s_: fetch_ohlc(sc.yahoo_symbol(s_), "5y")["Close"] for s_ in p["Symbol"]}).dropna()
        if "Nifty 50" in idx and len(closes) > 63:
            w_ = p.set_index("Symbol")["Invested"] / invested
            pr = closes.pct_change().mul(w_, axis=1).sum(axis=1).dropna()
            nr = idx["Nifty 50"].pct_change()
            both = pd.concat([pr.rename("P"), nr.rename("N")], axis=1, join="inner").dropna()
            cum = (1 + both["P"]).cumprod()
            r_ = st.columns(5)
            r_[0].metric("Worst 1M", f"{(cum / cum.shift(21) - 1).min():.1%}")
            r_[1].metric("Worst 3M", f"{(cum / cum.shift(63) - 1).min():.1%}")
            r_[2].metric("Max drawdown", f"{(cum / cum.cummax() - 1).min():.1%}")
            r_[3].metric("Volatility", f"{both['P'].std() * np.sqrt(252):.1%}")
            r_[4].metric("Beta vs Nifty", f"{np.cov(both['P'], both['N'])[0, 1] / both['N'].var():.2f}")
            st.caption(f"Over {len(both)} sessions where all holdings traded. Not a forecast.")
        st.session_state["portfolio_msg"] = (
            f"<b>💼 Khaata portfolio</b>\nBudget ₹{amount:,.0f} · invested ₹{invested:,.0f} · risk {risk}/10 · {horizon}\n\n"
            + "\n".join(f"• <b>{x.Symbol}</b>: {x.Shares} @ ₹{x.Price:,.2f} (stop ₹{x.Stop:,.2f})"
                        for x in p.itertuples() if x.Shares > 0))
    if "portfolio_msg" in st.session_state:
        telegram_button("📤 Send portfolio to Telegram", lambda: st.session_state["portfolio_msg"], "tg_pf")


# ==========================================================================
# 8. THEMES
# ==========================================================================
with tabs[7]:
    st.subheader("🔥 Hot themes")
    st.caption("Company lists, policy figures and global market caps are hand-entered estimates (not verified). "
               "Prices, momentum and fundamentals below are live from the pipeline.")
    label_to_key = {v: k for k, v in THEME_LABELS.items()}
    choice = label_to_key[st.radio("Theme", list(THEME_LABELS.values()), horizontal=True)]
    t = THEME_REGISTRY[choice]
    direct = [x["ticker"].replace(".NS", "") for x in t["india_direct"]]
    indirect = [x["ticker"].replace(".NS", "") for x in t["india_indirect"]]
    syms_t = list(dict.fromkeys(direct + indirect))
    td = scan[scan["Symbol"].isin(syms_t)].copy()
    td["Exposure"] = np.where(td["Symbol"].isin(direct), "Direct", "Indirect")
    k = st.columns(5)
    k[0].metric("Median 1M", fmt(td["1M %"].median(), 1, "%"))
    k[1].metric("Median 1Y", fmt(td["1Y %"].median(), 1, "%"))
    k[2].metric("Median vs Nifty 1Y", fmt(td["RS 1Y pp"].median(), 1, " pp", sign=True))
    k[3].metric("Breadth >200DMA", fmt((td["Above 200DMA"] == True).mean() * 100, 0, "%"))  # noqa: E712
    k[4].metric("Stocks with data", f"{len(td)}/{len(syms_t)}")
    missing = sorted(set(syms_t) - set(td["Symbol"]))
    if missing:
        st.caption("No Yahoo data for: " + ", ".join(missing) + " (ticker may have changed or been delisted).")
    if not td.empty:
        st.plotly_chart(px.bar(td.sort_values("1Y %", ascending=False), x="Symbol", y=["1M %", "3M %", "1Y %"],
                               barmode="group", title="Theme stock returns", height=380), width="stretch")
        st.dataframe(td[["Symbol", "Exposure", "Price", "Signal", "1M %", "6M %", "1Y %", "RS 1Y pp", "RSI",
                         "Vol Adj Mom", "Market Cap Cr", "PE", "ROE %", "EPS Growth %"]
                        if "PE" in td else ["Symbol", "Exposure", "Price", "Signal", "1M %", "1Y %"]].round(2),
                     hide_index=True, width="stretch")
        corr_syms = td["Symbol"].tolist()[:12]
        if len(corr_syms) >= 2 and st.checkbox("Show return correlation (downloads data)", key="theme_corr"):
            rets = pd.DataFrame({s_: fetch_ohlc(sc.yahoo_symbol(s_), "1y")["Close"].pct_change() for s_ in corr_syms}).dropna()
            st.plotly_chart(px.imshow(rets.corr().round(2), text_auto=True, color_continuous_scale="RdBu",
                                      zmin=-1, zmax=1, height=500), width="stretch")
    c1, c2 = st.columns(2)
    c1.markdown("**Direct plays**")
    c1.dataframe(pd.DataFrame(t["india_direct"]), hide_index=True, width="stretch")
    c2.markdown("**Indirect / value chain**")
    c2.dataframe(pd.DataFrame(t["india_indirect"]), hide_index=True, width="stretch")
    st.markdown("**Global leaders (market caps are rough estimates)**")
    st.dataframe(pd.DataFrame(t["global_universe"]), hide_index=True, width="stretch")
    st.markdown("**Policy KPIs (verify)**")
    kc = st.columns(len(t["policy_kpis"]))
    for c, item in zip(kc, t["policy_kpis"]):
        c.metric(item["label"], item["value"])
        c.caption(item["as_of"])
    st.dataframe(pd.DataFrame(t["policy_timeline"]), hide_index=True, width="stretch")
    rk = pd.DataFrame(t["risks"])
    st.plotly_chart(px.scatter(rk, x="likelihood", y="impact", color="category", text="risk", height=420,
                               title="Risk map (1–5)").update_traces(textposition="top center")
                    .update_layout(xaxis_range=[0.5, 5.5], yaxis_range=[0.5, 5.5]), width="stretch")
    st.dataframe(pd.DataFrame(t["watchlist"]), hide_index=True, width="stretch")
    for u in t["source_urls"]:
        st.markdown(f"- {u}")


# ==========================================================================
# 9. COMMODITIES
# ==========================================================================
with tabs[8]:
    st.subheader("🥇 Commodities (USD and ₹)")
    inr = idx.get("USD/INR")
    rows = []
    conv = {"Gold (USD/oz)": ("₹/10g", 10 / 31.1035), "Silver (USD/oz)": ("₹/kg", 1000 / 31.1035),
            "Copper (USD/lb)": ("₹/kg", 2.20462), "Platinum (USD/oz)": ("₹/10g", 10 / 31.1035),
            "Palladium (USD/oz)": ("₹/10g", 10 / 31.1035), "Brent Crude": ("₹/bbl", 1)}
    for name, (unit, k_) in conv.items():
        if name not in idx:
            continue
        s = idx[name].dropna()
        s_inr = (s * inr * k_).dropna() if inr is not None else pd.Series(dtype=float)
        rsi = sc.add_indicators(pd.DataFrame({"Close": s, "High": s, "Low": s, "Volume": 1.0}))["RSI14"].iloc[-1]
        rows.append({"Commodity": name, "USD price": s.iloc[-1], f"₹ price": s_inr.iloc[-1] if len(s_inr) else np.nan,
                     "₹ unit": unit, "1M % (USD)": pct_change_n(s, 21), "1M % (₹)": pct_change_n(s_inr, 21),
                     "1Y % (USD)": pct_change_n(s, 252), "1Y % (₹)": pct_change_n(s_inr, 252), "RSI": rsi,
                     "State": "🔴 Overbought" if rsi > 70 else "🟢 Oversold" if rsi < 30 else "⚪ Neutral"})
    st.dataframe(pd.DataFrame(rows).round(2), hide_index=True, width="stretch")
    st.caption("₹ prices are international prices converted at USD/INR — they exclude import duty and GST, so "
               "MCX/retail prices are higher.")
    per = st.select_slider("Window", ["3M", "6M", "1Y", "3Y", "5Y"], value="1Y", key="cmd_win")
    n = {"3M": 63, "6M": 126, "1Y": 252, "3Y": 756, "5Y": 1260}[per]
    cm = idx[[c for c in conv if c in idx]].dropna(how="all").tail(n)
    st.plotly_chart(px.line(cm / cm.bfill().iloc[0] * 100, title=f"Rebased to 100 ({per}, USD)", height=400),
                    width="stretch")


# ==========================================================================
# 10. EVENTS & DEALS
# ==========================================================================
with tabs[9]:
    c1, c2 = st.columns([1, 2])
    with c1:
        st.subheader("📅 Upcoming")
        ev = load("events.csv")
        ex = load("expiries.csv")
        items = []
        if not ev.empty:
            items += ev.to_dict("records")
        if not ex.empty:
            items += [{"Date": d, "Event": "Nifty F&O expiry", "Category": "Derivatives", "Notes": ""} for d in ex["Expiry"].head(6)]
        ev_df = pd.DataFrame(items)
        if not ev_df.empty:
            ev_df["Date"] = pd.to_datetime(ev_df["Date"])
            ev_df = ev_df[ev_df["Date"] >= pd.Timestamp.now().normalize()].sort_values("Date")
            ev_df["Date"] = ev_df["Date"].dt.date
            st.dataframe(ev_df, hide_index=True, width="stretch")
        st.caption("Add RBI policy dates, results dates, Fed meetings etc. to data/events.csv.")
    with c2:
        st.subheader("🐋 Bulk & block deals (last 60 days)")
        deals_df = load("deals.csv")
        if deals_df.empty:
            st.info("No deal data yet.")
        else:
            only500 = st.checkbox("Only Nifty 500 / theme stocks", value=True)
            d = deals_df[deals_df["Symbol"].isin(scan["Symbol"])] if only500 else deals_df
            st.dataframe(d.sort_values(["Date", "Value Cr"], ascending=False), hide_index=True,
                         width="stretch", height=520)
