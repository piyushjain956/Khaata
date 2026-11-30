"""Telegram report. Runs after pipeline.py and only reads data/ (no downloads)."""
import json
import os
from datetime import datetime

import pandas as pd
import requests

import scanner_core as sc

TOKEN = os.getenv("TG_TOKEN")
CHAT_ID = os.getenv("TG_CHAT_ID")
ALERT_EVERY_N_DAYS = int(os.getenv("ALERT_EVERY_N_DAYS", "3"))
MAX_PER_GROUP = 15


def send_telegram(text: str) -> None:
    if not TOKEN or not CHAT_ID:
        print(f"Telegram skipped: TG_TOKEN / TG_CHAT_ID missing ({len(text)} chars not sent).")
        # Never print the report in CI: Action logs of a public repo are public and
        # the report may contain your holdings. Locally, set PRINT_REPORT=1 to see it.
        if os.getenv("PRINT_REPORT") == "1" and not os.getenv("GITHUB_ACTIONS"):
            print(text)
        return
    chunks = []
    while len(text) > 3900:
        cut = text.rfind("\n", 0, 3900)
        cut = cut if cut > 0 else 3900
        chunks.append(text[:cut])
        text = text[cut:].lstrip()
    chunks.append(text)
    for chunk in chunks:
        r = requests.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                          data={"chat_id": CHAT_ID, "text": chunk}, timeout=25)
        r.raise_for_status()


def is_alert_day(now: datetime) -> bool:
    # Uses the day count since year 1, so the gap is always exactly N days
    # (the old day-of-month rule fired on both the 31st and the 1st).
    return now.date().toordinal() % ALERT_EVERY_N_DAYS == 0


def fmt(v, d=2, suffix=""):
    try:
        return "n/a" if pd.isna(v) else f"{float(v):,.{d}f}{suffix}"
    except (TypeError, ValueError):
        return "n/a"


def line(r) -> str:
    trend = "↑200DMA" if r.get("Above 200DMA") is True or r.get("Above 200DMA") == "True" else "↓200DMA"
    return (f"{r['Symbol']} ₹{fmt(r['Price'])} | RSI {fmt(r['RSI'], 0)} | 1M {fmt(r['1M %'], 1, '%')} | {trend}\n"
            f"   SL ₹{fmt(r['Stop (2ATR)'])} | 2R ₹{fmt(r['Target 2R'])} | 3R ₹{fmt(r['Target 3R'])}")


def macro_block() -> list[str]:
    out = []
    idx_path = sc.DATA / "indices.csv"
    if idx_path.exists():
        idx = pd.read_csv(idx_path, index_col=0, parse_dates=True)
        for name in ["Nifty 50", "Nifty Midcap 150", "Nifty Smallcap 250", "India VIX", "USD/INR", "Brent Crude"]:
            if name in idx:
                s = idx[name].dropna()
                ch = (s.iloc[-1] / s.iloc[-6] - 1) * 100 if len(s) > 6 else float("nan")
                out.append(f"{name}: {fmt(s.iloc[-1])} ({fmt(ch, 1, '%')} 1W)")
    fl = sc.DATA / "flows.csv"
    if fl.exists():
        f = pd.read_csv(fl).sort_values("Date")
        for cat in ("FII", "DII"):
            last = f[f["Category"] == cat].tail(1)
            if len(last):
                out.append(f"{cat} net {last['Date'].iloc[0]}: ₹{fmt(last['Net Cr'].iloc[0], 0)} Cr")
    br = sc.DATA / "breadth.csv"
    if br.exists():
        b = pd.read_csv(br).iloc[-1]
        out.append(f"Breadth: {b['pct_above_200dma']:.0f}% of Nifty 500 above 200DMA, "
                   f"{int(b['new_52w_highs'])} new highs / {int(b['new_52w_lows'])} new lows")
    return out


def read_data(name: str) -> pd.DataFrame:
    p = sc.DATA / name
    return pd.read_csv(p) if p.exists() else pd.DataFrame()


def my_stocks_block() -> tuple[list[str], bool]:
    """Holdings/watchlist section. Returns (lines, has_high_priority_alert)."""
    from portfolio_io import enrich, holding_alerts, load_portfolio

    port, source = load_portfolio()
    if port.empty:
        return [], False
    idx = pd.read_csv(sc.DATA / "indices.csv", index_col=0, parse_dates=True)
    bench = idx["Nifty 50"].dropna() if "Nifty 50" in idx else None
    my = enrich(port, read_data("scan.csv"), read_data("results.csv"), bench,
                read_data("deals.csv"), read_data("board_meetings.csv"))
    alerts = holding_alerts(my)
    lines = ["— ⭐ MY STOCKS —"]
    held = my[my["Holding"]]
    if not held.empty:
        lines.append(f"Value ₹{fmt(held['Value'].sum(), 0)} | P&L ₹{fmt(held['P&L'].sum(), 0)} "
                     f"({fmt((held['Value'].sum() / held['Cost'].sum() - 1) * 100, 1, '%')}) | "
                     f"today ₹{fmt(held['Day P&L'].sum(), 0)}")
    lines += [f"{a.Priority} {a.Symbol}: {a.Alert}" for a in alerts.itertuples()] or ["No alerts on your stocks."]
    return lines, bool((alerts["Priority"] == "🔴 High").any())


def main():
    now = datetime.now(sc.IST)
    force = os.getenv("FORCE_ALERT") == "1"
    try:
        my_lines, urgent = my_stocks_block()
    except Exception as exc:  # noqa: BLE001
        my_lines, urgent = [f"My stocks section failed: {exc}"], False

    if not (force or is_alert_day(now)):
        if urgent:
            send_telegram("\n".join(["KHAATA — urgent alert on your stocks", ""] + my_lines))
            print("Urgent holdings alert sent.")
        else:
            print("Not an alert day and nothing urgent; skipping Telegram.")
        return

    scan = pd.read_csv(sc.DATA / "scan.csv")
    scan = scan[scan["In Nifty 500"]]
    summary_all = pd.read_csv(sc.DATA / "backtest_summary.csv")
    summary = summary_all[summary_all["group"] == "ALL RSI<40 ENTRIES"]
    gate_ok, gate_msg = sc.telegram_quality_gate(summary)
    meta = json.loads((sc.DATA / "meta.json").read_text())

    lines = ["KHAATA MARKET REPORT", f"Session: {meta.get('last_session')} · run {meta.get('last_run')}", ""]
    if my_lines:
        lines += [*my_lines, ""]
    lines += ["— MARKET —", *macro_block(), ""]
    lines += ["— BACKTEST (RSI<40 BUY, net of costs) —"]
    for _, r in summary.iterrows():
        lines.append(f"{r['horizon']}: hit {fmt(r['hit_rate_pct'], 1, '%')} | avg {fmt(r['avg_return_pct'], 2, '%')} | "
                     f"edge {fmt(r['benchmark_edge_pp'], 2, 'pp')} | n={int(r['observations'])}")
    lines += [f"Gate: {gate_msg}", ""]

    counts = scan["Signal"].value_counts()
    lines.append("Signal counts: " + " | ".join(f"{k} {int(counts.get(k, 0))}" for k in sc.SIGNAL_ORDER))
    if gate_ok:
        for k in ("STRONG BUY", "WEAK BUY", "STRONG SELL"):
            g = scan[scan["Signal"] == k].sort_values("Vol Adj Mom", ascending=k.endswith("SELL"))
            lines += ["", f"{sc.SIGNAL_EMOJI[k]} {k} ({len(g)}, top {min(len(g), MAX_PER_GROUP)})"]
            lines += [line(r) for _, r in g.head(MAX_PER_GROUP).iterrows()] or ["none"]
    else:
        lines += ["", "BUY/SELL lists withheld — backtest gate not passed."]

    res = read_data("results.csv")
    if not res.empty and "Next Result" in res:
        today = str(now.date())
        soon = res[(res["Next Result"] >= today) &
                   (res["Next Result"] <= str((now + pd.Timedelta(days=7)).date()))]
        soon = soon[soon["Symbol"].isin(scan["Symbol"])].sort_values("Next Result")
        if len(soon):
            lines += ["", f"📑 RESULTS NEXT 7 DAYS ({len(soon)})",
                      ", ".join(f"{r.Symbol} {r['Next Result'][5:]}" for _, r in soon.head(25).iterrows())]

    top = scan.nlargest(10, "Vol Adj Mom")
    lines += ["", "🏆 TOP 10 MOMENTUM (vol-adjusted)"]
    lines += [f"{i}. {r['Symbol']} ₹{fmt(r['Price'])} | 1Y {fmt(r['1Y %'], 1, '%')}" for i, (_, r) in enumerate(top.iterrows(), 1)]

    bad = {k: v for k, v in meta.get("status", {}).items() if str(v).startswith("error")}
    if bad:
        lines += ["", "⚠️ DATA ISSUES", *[f"{k}: {v[:120]}" for k, v in bad.items()]]
    send_telegram("\n".join(lines))
    print("Report sent.")


if __name__ == "__main__":
    main()
