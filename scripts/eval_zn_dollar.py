#!/usr/bin/env python3
"""Long ZN after the dollar index falls. Sign frozen before the result.

A weaker broad dollar eases US financial conditions. One ZN is long the next
open-to-close when the prior DTWEXBGS print fell, otherwise flat. The same-day
print is not used. This position is not the VIX rule and not the real-yield
rule. 1.6bp one-way on a position change. Flat overnight. Do not flip the sign.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_zn_vix import EQUITY, MULT, COST, ROOM, ZN, align, prior_change, summarize, trips_of

ROOT = Path(__file__).resolve().parents[1]
DOLLAR = Path.home() / "trading_data/alt/DTWEXBGS.csv"
VIX = Path.home() / "trading_data/alt/VIXCLS.csv"
YIELD = Path.home() / "trading_data/alt/DFII10.csv"
OUT = ROOT / "models/zn_dollar.json"


def _check_sign():
    dollar = pd.Series([100.0, 99.0])
    if not (dollar.diff().iloc[1] < 0):
        raise RuntimeError("a lower dollar index was not a down move")
    earn = 1.0 * (101.0 - 100.0)
    if not (earn > 0):
        raise RuntimeError("the long did not profit when the next session rose")


def main():
    _check_sign()
    dollar = pd.read_csv(DOLLAR, na_values=["."])
    dollar["day"] = pd.to_datetime(dollar["observation_date"], utc=True)
    dollar["DTWEXBGS"] = pd.to_numeric(dollar["DTWEXBGS"], errors="coerce")
    vix = pd.read_csv(VIX, na_values=["."])
    vix["day"] = pd.to_datetime(vix["observation_date"], utc=True)
    vix["VIXCLS"] = pd.to_numeric(vix["VIXCLS"], errors="coerce")
    yld = pd.read_csv(YIELD, na_values=["."])
    yld["day"] = pd.to_datetime(yld["observation_date"], utc=True)
    yld["DFII10"] = pd.to_numeric(yld["DFII10"], errors="coerce")
    zn = pd.read_csv(ZN, usecols=["time", "open", "close"])
    zn["open"] = pd.to_numeric(zn["open"], errors="coerce")
    zn["close"] = pd.to_numeric(zn["close"], errors="coerce")
    zn["ts"] = pd.to_datetime(zn["time"], utc=True)
    zn = zn.dropna(subset=["ts", "open", "close"])
    zn = zn[(zn["open"] > 0) & (zn["close"] > 0)].drop_duplicates("ts").sort_values("ts")
    zn = zn.set_index("ts")
    session = pd.to_datetime(pd.Series(zn.index.tz_convert(None).normalize(), index=zn.index), utc=True)
    d_dy = align(session, prior_change(dollar, "DTWEXBGS"))
    v_dy = align(session, prior_change(vix, "VIXCLS"))
    y_dy = align(session, prior_change(yld, "DFII10"))
    held = (d_dy < 0).astype(float)
    others = pd.concat(
        [(v_dy > 0).astype(float).rename("vix"), (y_dy < 0).astype(float).rename("real"), held.rename("dollar")],
        axis=1,
    ).dropna()
    corr_vix = float(others["dollar"].corr(others["vix"]))
    corr_real = float(others["dollar"].corr(others["real"]))
    oc = zn["close"] - zn["open"]
    bad = (oc.abs() / zn["open"]) > 0.15
    held = held.mask(bad, 0.0)
    turn = held.diff().abs()
    if len(turn):
        turn.iloc[0] = abs(held.iloc[0])
    gross_dollar = held * MULT * oc
    cost_dollar = turn * zn["open"] * MULT * COST
    net_dollar = (gross_dollar - cost_dollar).dropna()
    ret = net_dollar / EQUITY
    buy = (MULT * oc / EQUITY).reindex(ret.index)
    cov = ret.rolling(252, min_periods=126).cov(buy).shift(1)
    var = buy.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan)
    excess = (ret - beta * buy).dropna()
    worst_252 = float((MULT * oc).dropna().tail(252).min())
    trip = trips_of(net_dollar, held)
    up = trip[trip > 0]
    down = trip[trip < 0]
    stats = summarize(ret)
    mid = ret.index[len(ret) // 2]
    months = max(1, ret.resample("ME").sum().shape[0])
    result = {
        "rule": "One ZN. Long the next open-to-close when the prior DTWEXBGS print fell, else flat. Same-day dollar is not used. Flat overnight. 1.6bp one-way on a position change.",
        "sign": "long_after_dollar_fall",
        "scored": True,
        "corr_with_vix_position": corr_vix,
        "corr_with_real_yield_position": corr_real,
        "independent": bool(abs(corr_vix) < 0.8 and abs(corr_real) < 0.8),
        "room_usd": ROOM,
        "worst_last_252_open_to_close_usd": worst_252,
        "fits_drawdown_room": bool(abs(worst_252) < ROOM),
        **stats,
        "in_market": float((held.reindex(ret.index) > 0).mean()),
        "mean_usd_per_month": float(net_dollar.sum() / months),
        "p1_usd_per_month": EQUITY * 0.015,
        "trips": int(len(trip)),
        "trip_win": float((trip > 0).mean()) if len(trip) else 0.0,
        "trip_payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
        "buyhold_open_to_close": summarize(buy.dropna()),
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
        "independent": result["independent"],
    }
    result["p1"]["joint"] = all(result["p1"].values())
    result["note"] = "Dollar, VIX and real-yield positions are different days. Do not flip this sign."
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
        "corr_vix": corr_vix,
        "corr_real": corr_real,
        "trips": result["trips"],
        "trip_win": result["trip_win"],
        "trip_payoff": result["trip_payoff"],
        "buyhold_month": result["buyhold_open_to_close"].get("geo_month_pct"),
        "excess_month": ex.get("geo_month_pct"),
        "excess_sharpe": ex.get("sharpe"),
        "first_half_sharpe": result["first_half"].get("sharpe"),
        "second_half_sharpe": result["second_half"].get("sharpe"),
        "p1": result["p1"],
        "joint": g["joint"],
    }, indent=2))


if __name__ == "__main__":
    main()
