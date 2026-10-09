"""Shared scoring for one-lot rules inside the drawdown room.

A rule script only builds `held` (+1/-1/0 per bar, already lagged so that
bar t earns close[t]-close[t-1]) and calls `score`. Costs, lagged beta,
trips, halves, the five target gates and the P1 gates live here so every
rule is scored the same way.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ml_panel_walkforward import load_rolls  # noqa: E402
from tf_edge_scaling import load_ohlc  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DATA = Path.home() / "trading_data/kline/1d"
EQUITY = 50884.01
ROOM = 2753.0
SPECS = {
    "ZN": {"mult": 1000.0, "cost": 1.6e-4, "margin": 2165.625},
    "ZC": {"mult": 5000.0, "cost": 6.7e-4, "margin": 1732.5},
}


def bars(root):
    sym = f"{root}main"
    return load_ohlc(str(DATA / f"{sym}.csv"), load_rolls(str(DATA / "rolls"), sym))


def summarize(ret):
    ret = ret.dropna()
    if len(ret) < 2:
        return {"days": int(len(ret))}
    eq = (1.0 + ret).cumprod()
    peak = eq.cummax()
    months = ret.resample("ME").sum()
    up, down = ret[ret > 0], ret[ret < 0]
    return {
        "days": int(len(ret)),
        "start": str(pd.Timestamp(ret.index.min()).date()),
        "end": str(pd.Timestamp(ret.index.max()).date()),
        "geo_month_pct": float(eq.iloc[-1] ** (1.0 / max(1, len(months))) - 1.0) * 100.0,
        "sharpe": float(ret.mean() / ret.std() * np.sqrt(252)) if ret.std() > 0 else 0.0,
        "max_dd": float((eq / peak - 1.0).min()),
        "win": float((ret > 0).mean()),
        "payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
    }


def score(held, close, out, meta, root="ZN"):
    spec = SPECS[root]
    if not (spec["margin"] < ROOM):
        raise RuntimeError(f"one {root} margin no longer fits the room")
    held = held.reindex(close.index).fillna(0.0)
    cc = close.diff()
    held = held.mask((cc.abs() / close.shift(1)) > 0.15, 0.0)
    turn = held.diff().abs()
    if len(turn):
        turn.iloc[0] = abs(held.iloc[0])
    gross_dollar = held * spec["mult"] * cc
    cost_dollar = turn * close.shift(1) * spec["mult"] * spec["cost"]
    net_dollar = (gross_dollar - cost_dollar).dropna()
    ret = (net_dollar / EQUITY).replace([np.inf, -np.inf], np.nan).dropna()
    buy = (spec["mult"] * cc / EQUITY).reindex(ret.index)
    cov = ret.rolling(252, min_periods=126).cov(buy).shift(1)
    var = buy.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan)
    excess = (ret - beta * buy).dropna()
    daily = (spec["mult"] * cc).dropna()
    worst_252 = float(daily.tail(252).min()) if len(daily) else 0.0
    block = held.reindex(net_dollar.index).fillna(0.0)
    change = block.ne(block.shift(1).fillna(0.0))
    trip_id = change.cumsum().where(block != 0)
    trip_pnl = net_dollar.groupby(trip_id).sum().dropna()
    up, down = trip_pnl[trip_pnl > 0], trip_pnl[trip_pnl < 0]
    stats = summarize(ret)
    mid = ret.index[len(ret) // 2]
    months = max(1, ret.resample("ME").sum().shape[0])
    result = {
        **meta,
        "scored": True,
        "lots": 1,
        "margin_usd": spec["margin"],
        "room_usd": ROOM,
        "worst_last_252_usd": worst_252,
        "fits_drawdown_room": bool(abs(worst_252) < ROOM and spec["margin"] < ROOM),
        "in_market": float((block != 0).mean()),
        "frac_long": float((block > 0).mean()),
        "dollar_per_month": float(net_dollar.sum() / months),
        "trip_count": int(len(trip_pnl)),
        "trip_win": float((trip_pnl > 0).mean()) if len(trip_pnl) else 0.0,
        "trip_payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
        "mean_trip_usd": float(trip_pnl.mean()) if len(trip_pnl) else 0.0,
        **stats,
        "excess_vs_lagged_beta": summarize(excess),
        "halves": {"first": summarize(ret.loc[:mid]), "second": summarize(ret.loc[mid:])},
    }
    month = stats.get("geo_month_pct", 0)
    ex = result["excess_vs_lagged_beta"]
    g = {
        "month_gt_1_5": month > 1.5,
        "month_gt_5": month > 5,
        "sharpe_gt_2": stats.get("sharpe", 0) > 2,
        "dd_lt_10": stats.get("max_dd", -1) > -0.10,
        "win_gt_60": result["trip_win"] > 0.60,
        "payoff_gt_2": result["trip_payoff"] > 2,
    }
    g["joint"] = all(g.values())
    p1 = {
        "month_gt_1_5": month > 1.5,
        "sharpe_gt_1": stats.get("sharpe", 0) > 1,
        "dd_lt_12": stats.get("max_dd", -1) > -0.12,
        "win_gt_52": result["trip_win"] > 0.52,
        "excess_month_gt_0": ex.get("geo_month_pct", 0) > 0,
        "fits_room": result["fits_drawdown_room"],
    }
    p1["joint"] = all(p1.values())
    result["gates"], result["p1"] = g, p1
    Path(out).write_text(json.dumps(result, indent=2) + "\n")
    brief = {k: result[k] for k in (
        "geo_month_pct", "sharpe", "max_dd", "dollar_per_month", "in_market",
        "trip_count", "trip_win", "trip_payoff", "fits_drawdown_room",
    )}
    brief["excess_month"] = ex.get("geo_month_pct")
    brief["half_sharpes"] = [result["halves"][h].get("sharpe") for h in ("first", "second")]
    brief["p1_joint"] = p1["joint"]
    print(json.dumps(brief))
    return result
