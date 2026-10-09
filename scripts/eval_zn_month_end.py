#!/usr/bin/env python3
"""Long ZN into calendar month-end. Sign frozen before the result.

Bond indexes and duration mandates buy into month-end. The position is long
one contract on the last two sessions of each calendar month, flat otherwise.
The calendar is known ahead of the close, so those two close-to-close moves
are the ones that count. This is not the equity turn-of-month rule, and it
does not hold the first sessions of the next month. 1.6bp one-way when the
position changes. Do not flip the sign after seeing the sample.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
ZN = Path.home() / "trading_data/kline/1d/ZNmain.csv"
OUT = ROOT / "models/zn_month_end.json"
EQUITY = 50884.01
MULT = 1000.0
COST = 1.6e-4
ROOM = 2753.0


def summarize(ret):
    ret = ret.dropna()
    if len(ret) < 2:
        return {"days": int(len(ret))}
    eq = (1.0 + ret).cumprod()
    peak = eq.cummax()
    months = ret.resample("ME").sum()
    up = ret[ret > 0]
    down = ret[ret < 0]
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


def _check_sign():
    # Last two closes rise. The long must profit. The first session stays flat.
    idx = pd.to_datetime(["2020-01-29", "2020-01-30", "2020-01-31"], utc=True)
    close = pd.Series([100.0, 101.0, 102.0], index=idx)
    month = close.index.tz_convert(None).to_period("M")
    rank = close.groupby(month).cumcount(ascending=False)
    pos = (rank < 2).astype(float)
    if not (pos.iloc[0] == 0.0 and pos.iloc[1] == 1.0 and pos.iloc[2] == 1.0):
        raise RuntimeError("the long was not confined to the last two sessions")
    # The calendar is known before those closes, so both close-to-close moves count.
    earn = float((pos * close.diff()).sum())
    if not (earn == 2.0):
        raise RuntimeError("a rising month-end did not pay both sessions")


def main():
    _check_sign()
    zn = pd.read_csv(ZN, usecols=["time", "open", "close"])
    zn["open"] = pd.to_numeric(zn["open"], errors="coerce")
    zn["close"] = pd.to_numeric(zn["close"], errors="coerce")
    zn["ts"] = pd.to_datetime(zn["time"], utc=True)
    zn = zn.dropna(subset=["ts", "open", "close"])
    zn = zn[(zn["open"] > 0) & (zn["close"] > 0)].drop_duplicates("ts").sort_values("ts")
    zn = zn.set_index("ts")
    month = pd.Series(zn.index.tz_convert(None).to_period("M"), index=zn.index)
    rank = pd.Series(np.arange(len(zn)), index=zn.index).groupby(month).cumcount(ascending=False)
    pos = (rank < 2).astype(float)
    cc = zn["close"].diff()
    bad = (cc.abs() / zn["close"].shift(1)) > 0.15
    pos = pos.mask(bad, 0.0)
    held = pos.fillna(0.0)
    turn = held.diff().abs()
    if len(turn):
        turn.iloc[0] = abs(held.iloc[0])
    gross_dollar = held * MULT * cc
    cost_dollar = turn * zn["close"].shift(1) * MULT * COST
    net_dollar = (gross_dollar - cost_dollar).dropna()
    ret = net_dollar / EQUITY
    gross_ret = (gross_dollar / EQUITY).reindex(ret.index)
    buy = (MULT * cc / EQUITY).reindex(ret.index).fillna(0.0)
    cov = ret.rolling(252, min_periods=126).cov(buy).shift(1)
    var = buy.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan)
    excess = (ret - beta * buy).dropna()
    daily_dollar = (MULT * cc).dropna()
    last252 = daily_dollar.tail(252)
    worst_252 = float(last252.min()) if len(last252) else 0.0
    trips = net_dollar.groupby(month[net_dollar.index]).sum()
    trips = trips[trips != 0]
    up = trips[trips > 0]
    down = trips[trips < 0]
    stats = summarize(ret)
    mid = ret.index[len(ret) // 2]
    result = {
        "rule": "One ZN. Long the last two sessions of each calendar month, flat otherwise. Close to close. 1.6bp one-way when the position changes. Not the equity turn-of-month, and not held into the next month.",
        "sign": "long_into_month_end",
        "scored": True,
        "room_usd": ROOM,
        "worst_last_252_usd": worst_252,
        "fits_drawdown_room": bool(abs(worst_252) < ROOM),
        **stats,
        "in_market": float((held.reindex(ret.index).abs() > 0).mean()),
        "trips": int(len(trips)),
        "trip_win": float((trips > 0).mean()) if len(trips) else 0.0,
        "trip_payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
        "trip_mean_usd": float(trips.mean()) if len(trips) else 0.0,
        "gross_before_cost": summarize(gross_ret.dropna()),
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
    result["note"] = "Win rate is completed month-end trips, matching 盈利次数/交易次数. Flat days are not trades. Do not flip the sign."
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({
        "days": result["days"],
        "start": result["start"],
        "end": result["end"],
        "geo_month_pct": result["geo_month_pct"],
        "sharpe": result["sharpe"],
        "max_dd": result["max_dd"],
        "day_win": result["win"],
        "trip_win": result["trip_win"],
        "trip_payoff": result["trip_payoff"],
        "trips": result["trips"],
        "trip_mean_usd": result["trip_mean_usd"],
        "in_market": result["in_market"],
        "fits_drawdown_room": result["fits_drawdown_room"],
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
