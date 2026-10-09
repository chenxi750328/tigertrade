#!/usr/bin/env python3
"""Short corn through the US harvest. Sign frozen before the result.

US corn is harvested in September, October and November. One ZC is short
those three calendar months and flat the rest of the year. The calendar is
known ahead of the close, so the close-to-close moves inside that window are
the ones that count. December is not included. Wheat is not used: its margin
is larger than the remaining room. Cost is 6.7bp one-way on a position
change, the corn rate already used on this panel. Do not flip the sign after
seeing the sample.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
ZC = Path.home() / "trading_data/kline/1d/ZCmain.csv"
OUT = ROOT / "models/zc_harvest.json"
EQUITY = 50884.01
MULT = 5000.0
COST = 6.7e-4
ROOM = 2753.0
MARGIN = 1732.5
HARVEST = {9, 10, 11}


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
    month = pd.Series([8, 9, 11, 12])
    held = np.where(month.isin(list(HARVEST)), -1.0, 0.0)
    if not (held[0] == 0.0 and held[1] == -1.0 and held[2] == -1.0 and held[3] == 0.0):
        raise RuntimeError("the short was not confined to September through November")
    earn = held[1] * (3.90 - 4.00)
    if not (earn > 0):
        raise RuntimeError("a falling harvest was not a profit for the short")


def main():
    _check_sign()
    if not (MARGIN < ROOM):
        raise RuntimeError("corn margin no longer fits the room")
    zn = pd.read_csv(ZC, usecols=["time", "open", "close"])
    zn["close"] = pd.to_numeric(zn["close"], errors="coerce")
    zn["ts"] = pd.to_datetime(zn["time"], utc=True)
    zn = zn.dropna(subset=["ts", "close"])
    zn = zn[zn["close"] > 0].drop_duplicates("ts").sort_values("ts").set_index("ts")
    stamp = zn.index.tz_convert(None)
    month_num = pd.Series(stamp.month, index=zn.index)
    held = np.where(month_num.isin(list(HARVEST)), -1.0, 0.0)
    held = pd.Series(held, index=zn.index)
    cc = zn["close"].diff()
    bad = (cc.abs() / zn["close"].shift(1)) > 0.15
    held = held.mask(bad, 0.0)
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
    worst_252 = float(daily_dollar.tail(252).min()) if len(daily_dollar) else 0.0
    year = pd.Series(stamp.year, index=zn.index)
    trips = net_dollar.groupby(year.reindex(net_dollar.index)).sum()
    trips = trips[trips != 0]
    up = trips[trips > 0]
    down = trips[trips < 0]
    stats = summarize(ret)
    mid = ret.index[len(ret) // 2]
    months = max(1, ret.resample("ME").sum().shape[0])
    result = {
        "rule": "One ZC. Short September, October and November, flat otherwise. Close to close. 6.7bp one-way when the position changes. December is outside the window. Wheat is excluded because its margin exceeds the room.",
        "sign": "short_us_corn_harvest",
        "scored": True,
        "margin_usd": MARGIN,
        "room_usd": ROOM,
        "worst_last_252_usd": worst_252,
        "fits_drawdown_room": bool(abs(worst_252) < ROOM and MARGIN < ROOM),
        **stats,
        "in_market": float((held.reindex(ret.index).abs() > 0).mean()),
        "mean_usd_per_month": float(net_dollar.sum() / months),
        "p1_usd_per_month": EQUITY * 0.015,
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
    result["note"] = "One trip is one harvest. Win rate is harvests, not flat days. Do not move the window and do not flip the sign."
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({
        "days": result["days"],
        "start": result["start"],
        "end": result["end"],
        "geo_month_pct": result["geo_month_pct"],
        "sharpe": result["sharpe"],
        "max_dd": result["max_dd"],
        "in_market": result["in_market"],
        "mean_usd_per_month": result["mean_usd_per_month"],
        "p1_usd_per_month": result["p1_usd_per_month"],
        "trips": result["trips"],
        "trip_win": result["trip_win"],
        "trip_payoff": result["trip_payoff"],
        "trip_mean_usd": result["trip_mean_usd"],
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
