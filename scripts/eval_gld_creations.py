"""Fade yesterday's GLD ounce change on the next day's GLD-minus-GC return.

Sign is frozen before the result: a creation means the shares were rich enough
for an authorized participant to add gold, so the next session is short that
richness. No z-score and no size threshold. Cost is 5bp per unit position change.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

HOLD = Path.home() / "trading_data/alt/gld_holdings.csv"
GC = Path.home() / "trading_data/kline/1d/GCmain.csv"
OUT = Path(__file__).resolve().parents[1] / "models/gld_creations.json"
COST = 0.0005


def summarize(net):
    net = net.dropna()
    eq = (1.0 + net).cumprod()
    peak = eq.cummax()
    months = net.resample("ME").sum()
    n_months = max(1, len(months))
    up, down = net[net > 0], net[net < 0]
    return {
        "days": int(len(net)),
        "start": str(net.index.min().date()),
        "end": str(net.index.max().date()),
        "net_bps": float(net.mean() * 1e4),
        "geo_month_pct": float(eq.iloc[-1] ** (1.0 / n_months) - 1.0) * 100.0,
        "sharpe": float(net.mean() / net.std() * np.sqrt(252)) if net.std() > 0 else 0.0,
        "max_dd": float((eq / peak - 1.0).min()),
        "win": float((net > 0).mean()),
        "payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
    }


def main():
    h = pd.read_csv(HOLD, parse_dates=["date"]).set_index("date").sort_index()
    gc = pd.read_csv(GC, usecols=["time", "close"])
    gc["date"] = pd.to_datetime(gc["time"], utc=True).dt.tz_convert("America/New_York").dt.normalize().dt.tz_localize(None)
    gc = gc.groupby("date")["close"].last().sort_index()
    px = h[["close", "ounces"]].join(gc.rename("gc"), how="inner").dropna()
    px = px[~px.index.duplicated(keep="last")]
    gld_ret = px["close"].pct_change()
    gc_ret = px["gc"].pct_change()
    spread = gld_ret - gc_ret
    creation = np.sign(px["ounces"].diff())
    # Yesterday's creation is known; fade it today. Unchanged ounces stay flat.
    pos = -creation.shift(1)
    turn = pos.diff().abs()
    turn.iloc[0] = abs(pos.iloc[0]) if pd.notna(pos.iloc[0]) else 0.0
    pnl = pos * spread - COST * turn
    bad = (gld_ret.abs() > 0.15) | (gc_ret.abs() > 0.15)
    pnl = pnl.mask(bad).dropna()
    pos = pos.reindex(pnl.index)
    gc_ret = gc_ret.reindex(pnl.index)
    spread = spread.reindex(pnl.index)
    active = pnl[pos != 0]
    stats = summarize(pnl)
    active_stats = summarize(active) if len(active) else {}
    bh = summarize(gc_ret.dropna())
    mid = pnl.index[len(pnl) // 2]
    result = {
        "rule": "position = -sign(yesterday ounce change); earn GLD return minus GC return; flat if ounces unchanged; 5bp per unit position change; drop a day if either leg moves more than 15%.",
        "sign": "fade_creation",
        "executable_live": False,
        "executable_note": "US ETF and futures quotes are permission denied, so this cannot be priced or traded on this account.",
        **stats,
        "in_market": float((pos != 0).mean()),
        "active_days": int((pos != 0).sum()),
        "active_win": active_stats.get("win"),
        "active_payoff": active_stats.get("payoff"),
        "active_month_pct": active_stats.get("geo_month_pct"),
        "corr_with_gc": float(pnl.corr(gc_ret)),
        "gc_buyhold_month_pct": bh["geo_month_pct"],
        "gc_buyhold_sharpe": bh["sharpe"],
        "gc_buyhold_max_dd": bh["max_dd"],
        "first_half": summarize(pnl.loc[:mid]),
        "second_half": summarize(pnl.loc[mid:]),
        "gates": {},
    }
    g = result["gates"]
    g["month_gt_5"] = result["geo_month_pct"] > 5
    g["month_gt_1_5"] = result["geo_month_pct"] > 1.5
    g["sharpe_gt_2"] = result["sharpe"] > 2
    g["dd_lt_10"] = result["max_dd"] > -0.10
    g["win_gt_60_all_days"] = result["win"] > 0.60
    g["payoff_gt_2"] = result["payoff"] > 2
    g["joint"] = all([
        g["month_gt_5"], g["sharpe_gt_2"], g["dd_lt_10"],
        g["win_gt_60_all_days"], g["payoff_gt_2"],
    ])
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: result[k] for k in (
        "days", "start", "end", "geo_month_pct", "sharpe", "max_dd", "win",
        "payoff", "in_market", "active_win", "active_payoff", "corr_with_gc",
        "gates")}, indent=2))


if __name__ == "__main__":
    main()
