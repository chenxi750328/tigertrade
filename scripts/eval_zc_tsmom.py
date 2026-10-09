#!/usr/bin/env python3
"""Time-series 12-minus-1 on one corn contract. Same sign as the ZN run.

Corn is the other book whose margin fits the room. Long when the return from
252 sessions ago to 21 sessions ago is positive, short when it is negative.
Month-end signal earns the next month. Roll gaps are removed the same way.
6.7bp one-way on a position change. One lot. Do not change the window and do
not flip the sign.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_zn_tsmom import EQUITY, ROOM, momentum, summarize  # noqa: E402
from ml_panel_walkforward import load_rolls  # noqa: E402
from tf_edge_scaling import load_ohlc  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DATA = Path.home() / "trading_data/kline/1d"
OUT = ROOT / "models/zc_tsmom.json"
MULT = 5000.0
COST = 6.7e-4
MARGIN = 1732.5


def main():
    if not (MARGIN < ROOM):
        raise RuntimeError("one corn margin no longer fits the room")
    close = load_ohlc(str(DATA / "ZCmain.csv"), load_rolls(str(DATA / "rolls"), "ZCmain"))["close"]
    score = momentum(close)
    month = score.index.tz_convert(None).to_period("M")
    signal = np.sign(score.groupby(month).last()).shift(1)
    held = signal.reindex(month).set_axis(score.index).fillna(0.0)
    cc = close.diff()
    held = held.mask((cc.abs() / close.shift(1)) > 0.15, 0.0)
    turn = held.diff().abs()
    if len(turn):
        turn.iloc[0] = abs(held.iloc[0])
    gross_dollar = held * MULT * cc
    cost_dollar = turn * close.shift(1) * MULT * COST
    net_dollar = (gross_dollar - cost_dollar).dropna()
    ret = (net_dollar / EQUITY).replace([np.inf, -np.inf], np.nan).dropna()
    buy = (MULT * cc / EQUITY).reindex(ret.index)
    cov = ret.rolling(252, min_periods=126).cov(buy).shift(1)
    var = buy.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan)
    excess = (ret - beta * buy).dropna()
    worst_252 = float((MULT * cc).dropna().tail(252).min())
    block = held.reindex(net_dollar.index).fillna(0.0)
    trip_id = block.ne(block.shift(1).fillna(0.0)).cumsum().where(block != 0)
    trip_pnl = net_dollar.groupby(trip_id).sum().dropna()
    up, down = trip_pnl[trip_pnl > 0], trip_pnl[trip_pnl < 0]
    stats = summarize(ret)
    mid = ret.index[len(ret) // 2]
    months = max(1, ret.resample("ME").sum().shape[0])
    result = {
        "rule": "One ZC. Sign of the return from 252 sessions ago to 21 sessions ago, sampled at month-end, earns the next month. Same sign as the ZN 12-1 book. Roll gaps removed. 6.7bp one-way on a position change. One lot.",
        "sign": "follow_12_1",
        "same_sign_as": "models/zn_tsmom.json",
        "scored": True,
        "lots": 1,
        "margin_usd": MARGIN,
        "two_lot_margin_usd": MARGIN * 2,
        "two_lots_margin_inside_room": bool(MARGIN * 2 < ROOM),
        "zn_plus_zc_margin_usd": MARGIN + 2165.625,
        "zn_plus_zc_margin_inside_room": bool(MARGIN + 2165.625 < ROOM),
        "room_usd": ROOM,
        "worst_last_252_usd": worst_252,
        "fits_drawdown_room": bool(abs(worst_252) < ROOM and MARGIN < ROOM),
        **stats,
        "in_market": float((held.reindex(ret.index).abs() > 0).mean()),
        "frac_short": float((held.reindex(ret.index) < 0).mean()),
        "mean_usd_per_month": float(net_dollar.sum() / months),
        "p1_usd_per_month": EQUITY * 0.015,
        "trips": int(len(trip_pnl)),
        "trip_win": float((trip_pnl > 0).mean()) if len(trip_pnl) else 0.0,
        "trip_payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
        "buyhold": summarize(buy.replace(0.0, np.nan).dropna()),
        "excess_vs_lagged_beta": summarize(excess),
        "first_half": summarize(ret.loc[:mid]),
        "second_half": summarize(ret.loc[mid:]),
        "gates": {},
    }
    g = result["gates"]
    g["month_gt_5"] = stats.get("geo_month_pct", 0) > 5
    g["sharpe_gt_2"] = stats.get("sharpe", 0) > 2
    g["dd_lt_10"] = stats.get("max_dd", -1) > -0.10
    g["win_gt_60"] = result["trip_win"] > 0.60
    g["payoff_gt_2"] = result["trip_payoff"] > 2
    g["joint"] = all(g.values())
    ex = result["excess_vs_lagged_beta"]
    result["p1"] = {
        "month_gt_1_5": stats.get("geo_month_pct", 0) > 1.5,
        "sharpe_gt_1": stats.get("sharpe", 0) > 1.0,
        "dd_lt_12": stats.get("max_dd", -1) > -0.12,
        "win_gt_52": result["trip_win"] > 0.52,
        "excess_month_positive": ex.get("geo_month_pct", 0) > 0,
        "fits_room": result["fits_drawdown_room"],
    }
    result["p1"]["joint"] = all(result["p1"].values())
    result["note"] = "One ZN plus one ZC needs about 3898 dollars of margin, above the 2753 dollar room. Do not flip the sign."
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({
        "days": result["days"],
        "start": result["start"],
        "end": result["end"],
        "geo_month_pct": result["geo_month_pct"],
        "sharpe": result["sharpe"],
        "max_dd": result["max_dd"],
        "in_market": result["in_market"],
        "frac_short": result["frac_short"],
        "mean_usd_per_month": result["mean_usd_per_month"],
        "trips": result["trips"],
        "trip_win": result["trip_win"],
        "trip_payoff": result["trip_payoff"],
        "fits_drawdown_room": result["fits_drawdown_room"],
        "zn_plus_zc_margin_inside_room": result["zn_plus_zc_margin_inside_room"],
        "buyhold_month": result["buyhold"].get("geo_month_pct"),
        "excess_month": ex.get("geo_month_pct"),
        "excess_sharpe": ex.get("sharpe"),
        "first_half_sharpe": result["first_half"].get("sharpe"),
        "second_half_sharpe": result["second_half"].get("sharpe"),
        "p1": result["p1"],
        "joint": g["joint"],
    }, indent=2))


if __name__ == "__main__":
    main()
