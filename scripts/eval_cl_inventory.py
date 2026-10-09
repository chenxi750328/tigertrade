"""Fade the weekly US crude-stock change on the next CL sessions.

The EIA week ends Friday and is released the following Wednesday at 10:30 ET.
The position is set at that Wednesday close, so it earns later sessions only.
A stock build is short crude. No z-score and no seasonal adjustment.
Cost is 1.9bp per unit position change. Days with a CL move above 15% are dropped.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

STOCKS = Path.home() / "trading_data/alt/WCESTUS1.csv"
CL = Path.home() / "trading_data/kline/1d/CLmain.csv"
OUT = Path(__file__).resolve().parents[1] / "models/cl_inventory.json"
COST = 1.9e-4


def summarize(net):
    net = net.dropna()
    eq = (1.0 + net).cumprod()
    peak = eq.cummax()
    months = net.resample("ME").sum()
    up, down = net[net > 0], net[net < 0]
    return {
        "days": int(len(net)),
        "start": str(net.index.min().date()),
        "end": str(net.index.max().date()),
        "net_bps": float(net.mean() * 1e4),
        "geo_month_pct": float(eq.iloc[-1] ** (1.0 / max(1, len(months))) - 1.0) * 100.0,
        "sharpe": float(net.mean() / net.std() * np.sqrt(252)) if net.std() > 0 else 0.0,
        "max_dd": float((eq / peak - 1.0).min()),
        "win": float((net > 0).mean()),
        "payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
    }


def main():
    stocks = pd.read_csv(STOCKS, parse_dates=["week_end"]).sort_values("week_end")
    stocks["release"] = stocks["week_end"] + pd.offsets.Week(weekday=2)
    stocks = stocks[stocks["release"] > stocks["week_end"]]
    change = np.sign(stocks["stocks"].diff())
    signal = pd.Series(-change.to_numpy(), index=pd.to_datetime(stocks["release"])).groupby(level=0).last()
    cl = pd.read_csv(CL, usecols=["time", "close"])
    cl["date"] = pd.to_datetime(cl["time"], utc=True).dt.tz_convert("America/New_York").dt.normalize().dt.tz_localize(None)
    px = cl.groupby("date")["close"].last().sort_index()
    ret = px.pct_change(fill_method=None)
    ret = ret.where(ret.abs() <= 0.15)
    pos = signal.reindex(ret.index).ffill().shift(1)
    turn = pos.diff().abs()
    turn.iloc[0] = abs(pos.iloc[0]) if pd.notna(pos.iloc[0]) else 0.0
    net = (pos * ret - COST * turn).dropna()
    bh = ret.reindex(net.index).dropna()
    stats = summarize(net)
    result = {
        "rule": "EIA crude stocks excluding SPR, week ending Friday, released the next Wednesday. Position = -sign(weekly stock change), set at that Wednesday close. 1.9bp per unit position change. Drop a day if CL moves more than 15%.",
        "sign": "fade_stock_build",
        **stats,
        "in_market": float((pos.reindex(net.index).fillna(0) != 0).mean()),
        "corr_with_cl": float(net.corr(bh)),
        "cl_buyhold": summarize(bh),
        "gates": {},
    }
    g = result["gates"]
    g["month_gt_5"] = stats["geo_month_pct"] > 5
    g["month_gt_1_5"] = stats["geo_month_pct"] > 1.5
    g["sharpe_gt_2"] = stats["sharpe"] > 2
    g["dd_lt_10"] = stats["max_dd"] > -0.10
    g["win_gt_60"] = stats["win"] > 0.60
    g["payoff_gt_2"] = stats["payoff"] > 2
    g["joint"] = all(g[k] for k in ("month_gt_5", "sharpe_gt_2", "dd_lt_10", "win_gt_60", "payoff_gt_2"))
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: result[k] for k in (
        "days", "start", "end", "geo_month_pct", "sharpe", "max_dd", "win",
        "payoff", "in_market", "corr_with_cl", "gates")}, indent=2))


if __name__ == "__main__":
    main()
