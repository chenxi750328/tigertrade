#!/usr/bin/env python3
"""Equal-weight HK overnight return on liquid names, full daily history.

Pre-specified: each day, names whose 20-day average turnover is at least 50 million HKD,
drop moves larger than 12% (splits / bad prints) and gaps longer than 12 days.
Overnight is open / previous close - 1. A round trip every session costs 26 bp
(stamp about 10 bp per side plus commission). Weekend holds pay that cost once per gap.
No parameter is chosen on the 2024+ window; that window is only reported separately.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

DIR = Path.home() / "trading_data" / "hk" / "1d"
MIN_AMOUNT = 50_000_000.0
COST = 0.0026
HOLDOUT = "2024-01-01"


def load_symbol(path):
    df = pd.read_csv(path, parse_dates=["time"])
    if len(df) < 40 or "open" not in df.columns:
        return None
    df = df.sort_values("time")
    df["time"] = pd.to_datetime(df["time"], utc=True)
    df["prev_close"] = df["close"].shift(1)
    df["prev_time"] = df["time"].shift(1)
    gap_days = (df["time"] - df["prev_time"]).dt.total_seconds() / 86400.0
    overnight = df["open"] / df["prev_close"] - 1.0
    ok = gap_days.between(0.4, 12) & overnight.between(-0.12, 0.12) & (df["open"] > 0)
    liq = df["amount"].rolling(20, min_periods=10).mean()
    out = pd.DataFrame({
        "time": df["time"],
        "overnight": overnight.where(ok),
        "weekend": gap_days >= 2.5,
        "liquid": liq >= MIN_AMOUNT,
    })
    return out.dropna(subset=["overnight"])


def basket(panel, mask):
    sub = panel.loc[mask]
    daily = sub.groupby("time")["overnight"].mean().sort_index()
    return daily.dropna()


def summarize(daily, cost, label):
    if len(daily) < 5:
        return {"label": label, "n": int(len(daily))}
    net = daily - cost
    eq = (1.0 + net).cumprod()
    peak = eq.cummax()
    dd = float((eq / peak - 1.0).min())
    months = net.resample("ME").sum()
    # Geometric average month from the compounded path.
    n_months = max(1, len(months))
    geo_month = float(eq.iloc[-1] ** (1.0 / n_months) - 1.0)
    up, down = net[net > 0], net[net < 0]
    sharpe = float(net.mean() / net.std() * np.sqrt(252)) if net.std() > 0 else 0.0
    return {
        "label": label,
        "days": int(len(net)),
        "start": str(net.index.min().date()),
        "end": str(net.index.max().date()),
        "gross_bps": float(daily.mean() * 1e4),
        "net_bps": float(net.mean() * 1e4),
        "geo_month_pct": geo_month * 100.0,
        "sharpe": sharpe,
        "max_dd": dd,
        "day_win": float((net > 0).mean()),
        "payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
        "total_return_pct": float(eq.iloc[-1] - 1.0) * 100.0,
    }


def main():
    frames = []
    for p in sorted(DIR.glob("*.csv")):
        one = load_symbol(p)
        if one is None or one.empty:
            continue
        one["symbol"] = p.stem
        frames.append(one)
    panel = pd.concat(frames, ignore_index=True)
    panel = panel[panel["liquid"]]
    panel["time"] = pd.to_datetime(panel["time"], utc=True)
    panel = panel.set_index("time").sort_index()
    all_days = basket(panel, panel["overnight"].notna())
    weekend = basket(panel, panel["weekend"])
    weekday = basket(panel, ~panel["weekend"])
    hold = all_days[all_days.index >= HOLDOUT]
    hold_we = weekend[weekend.index >= HOLDOUT]
    rows = [
        summarize(all_days, COST, "every_session_full"),
        summarize(hold, COST, "every_session_2024plus"),
        summarize(weekend, COST, "weekend_full"),
        summarize(hold_we, COST, "weekend_2024plus"),
        summarize(weekday, COST, "weekday_full"),
        summarize(all_days, 0.0, "every_session_gross"),
        summarize(weekend, 0.0, "weekend_gross"),
    ]
    names = panel.groupby(level=0)["symbol"].nunique()
    out = {
        "min_amount_hkd": MIN_AMOUNT,
        "cost_round_trip": COST,
        "median_names": float(names.median()) if len(names) else 0.0,
        "results": rows,
    }
    text = json.dumps(out, indent=2)
    print(text, flush=True)
    dest = Path("/home/cx/tigertrade/models/hk_overnight_daily.json")
    dest.write_text(text, encoding="utf-8")
    print("saved", dest, flush=True)


if __name__ == "__main__":
    main()
