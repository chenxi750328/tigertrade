#!/usr/bin/env python3
"""Soybean oil's share of product value. Sign frozen before the result.

Oil value per bushel is the oil price times 11. Meal value per bushel is the
meal price times 0.022. The share is oil over the sum of the two. Above one
half, oil is the expensive output: short one oil contract and long one meal
contract the next session, open to close. Below one half, the opposite. This
is not the crush z-score, and the one-half line is not moved after the sample.
2.9bp per leg, paid when that leg's position changes. One contract each.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
WIDE = Path.home() / "trading_data/kline/1d_wide"
OUT = ROOT / "models/oilshare.json"
EQUITY = 50884.01
ROOM = 2753.0
ONE_WAY = 2.9e-4
OIL_LB = 60000.0
MEAL_TON = 100.0
OIL_PER_BU = 11.0
MEAL_PER_BU = 0.022


def load(sym):
    frame = pd.read_csv(WIDE / f"{sym}main.csv", usecols=["time", "open", "close"])
    frame["open"] = pd.to_numeric(frame["open"], errors="coerce")
    frame["close"] = pd.to_numeric(frame["close"], errors="coerce")
    frame["day"] = pd.to_datetime(frame["time"], utc=True).dt.strftime("%Y-%m-%d")
    frame = frame.drop(columns=["time"])
    return frame.drop_duplicates("day", keep="last").set_index("day").sort_index()


def summarize(dollar):
    dollar = dollar.dropna()
    if len(dollar) < 2:
        return {"days": int(len(dollar))}
    ret = dollar / EQUITY
    eq = (1.0 + ret).cumprod()
    peak = eq.cummax()
    months = ret.resample("ME").sum()
    up = dollar[dollar > 0]
    down = dollar[dollar < 0]
    return {
        "days": int(len(dollar)),
        "start": str(pd.Timestamp(dollar.index.min()).date()),
        "end": str(pd.Timestamp(dollar.index.max()).date()),
        "geo_month_pct": float(eq.iloc[-1] ** (1.0 / max(1, len(months))) - 1.0) * 100.0,
        "sharpe": float(ret.mean() / ret.std() * np.sqrt(252)) if ret.std() > 0 else 0.0,
        "max_dd": float((eq / peak - 1.0).min()),
        "mean_usd": float(dollar.mean()),
        "win": float((dollar > 0).mean()),
        "payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
    }


def _check_sign():
    share = (0.80 * OIL_PER_BU) / (0.80 * OIL_PER_BU + 300.0 * MEAL_PER_BU)
    if not (share > 0.5):
        raise RuntimeError("synthetic oil share was not above one half")
    # Short oil, long meal. Oil falls a cent per pound, meal unchanged.
    gross = (-1.0) * (-0.01) * OIL_LB + (1.0) * 0.0 * MEAL_TON
    if not (gross > 0):
        raise RuntimeError("shorting the expensive oil was not a profit")


def main():
    _check_sign()
    oil = load("ZL").add_suffix("_zl")
    meal = load("ZM").add_suffix("_zm")
    both = oil.join(meal, how="inner")
    both = both[(both > 0).all(axis=1)]
    med = both.median()
    if not (0.2 < med["close_zl"] < 2.0 and 150 < med["close_zm"] < 800):
        result = {
            "sign": "short_oil_when_share_above_half",
            "scored": False,
            "reason": "price units are not $/lb oil and $/ton meal",
            "median_zl": float(med["close_zl"]),
            "median_zm": float(med["close_zm"]),
        }
        OUT.write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result, indent=2))
        return
    both.index = pd.to_datetime(both.index)
    oil_value = both["close_zl"] * OIL_PER_BU
    meal_value = both["close_zm"] * MEAL_PER_BU
    share = oil_value / (oil_value + meal_value)
    rich_oil = np.sign(share - 0.5)
    pos_oil = (-rich_oil).shift(1).fillna(0.0)
    pos_meal = -pos_oil
    d_oil = both["close_zl"] - both["open_zl"]
    d_meal = both["close_zm"] - both["open_zm"]
    bad = (d_oil.abs() / both["open_zl"] > 0.15) | (d_meal.abs() / both["open_zm"] > 0.15)
    pos_oil = pos_oil.where(~bad, 0.0)
    pos_meal = pos_meal.where(~bad, 0.0)
    gross = pos_oil * d_oil * OIL_LB + pos_meal * d_meal * MEAL_TON
    turn_oil = pos_oil.diff().abs().fillna(pos_oil.abs())
    turn_meal = pos_meal.diff().abs().fillna(pos_meal.abs())
    cost = (
        turn_oil * both["open_zl"] * OIL_LB
        + turn_meal * both["open_zm"] * MEAL_TON
    ) * ONE_WAY
    net = (gross - cost).dropna()
    gross = gross.reindex(net.index)
    package = d_oil * OIL_LB - d_meal * MEAL_TON
    sigma2 = float(package.std() * 2.0)
    static = (-package).reindex(net.index).fillna(0.0)
    ret = net / EQUITY
    sret = static / EQUITY
    cov = ret.rolling(252, min_periods=126).cov(sret).shift(1)
    var = sret.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan)
    excess = ((ret - beta * sret) * EQUITY).dropna()
    stats = summarize(net)
    held = pos_oil.reindex(net.index)
    result = {
        "rule": "Short one soybean-oil contract and long one meal contract when yesterday's oil share of product value is above one half; the opposite when it is below. Open to close. 2.9bp per leg on a position change. The one-half line stays.",
        "sign": "short_oil_when_share_above_half",
        "scored": True,
        "frac_above_half": float((share > 0.5).mean()),
        "frac_below_half": float((share < 0.5).mean()),
        "median_share": float(share.median()),
        "package_2sigma_usd": sigma2,
        "fits_drawdown_room": bool(sigma2 < ROOM),
        "room_usd": ROOM,
        **stats,
        "gross_before_turnover_cost": summarize(gross),
        "in_market": float((held.abs() > 0).mean()),
        "frac_short_oil": float((held < 0).mean()),
        "static_short_oil": summarize(static),
        "excess_vs_static_short_oil": summarize(excess),
        "gates": {},
    }
    g = result["gates"]
    g["month_gt_5"] = stats.get("geo_month_pct", 0) > 5
    g["sharpe_gt_2"] = stats.get("sharpe", 0) > 2
    g["dd_lt_10"] = stats.get("max_dd", -1) > -0.10
    g["win_gt_60"] = stats.get("win", 0) > 0.60
    g["payoff_gt_2"] = stats.get("payoff", 0) > 2
    g["joint"] = all(g.values())
    ex = result["excess_vs_static_short_oil"]
    result["p1"] = {
        "month_gt_1_5": stats.get("geo_month_pct", 0) > 1.5,
        "sharpe_gt_1": stats.get("sharpe", 0) > 1.0,
        "dd_lt_12": stats.get("max_dd", -1) > -0.12,
        "win_gt_52": stats.get("win", 0) > 0.52,
        "excess_month_positive": ex.get("geo_month_pct", 0) > 0,
        "fits_room": result["fits_drawdown_room"],
    }
    result["p1"]["joint"] = all(result["p1"].values())
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({
        "days": result["days"],
        "frac_above_half": result["frac_above_half"],
        "frac_below_half": result["frac_below_half"],
        "median_share": result["median_share"],
        "geo_month_pct": result["geo_month_pct"],
        "sharpe": result["sharpe"],
        "max_dd": result["max_dd"],
        "mean_usd": result["mean_usd"],
        "win": result["win"],
        "payoff": result["payoff"],
        "in_market": result["in_market"],
        "frac_short_oil": result["frac_short_oil"],
        "package_2sigma_usd": result["package_2sigma_usd"],
        "fits_drawdown_room": result["fits_drawdown_room"],
        "gross_month": result["gross_before_turnover_cost"].get("geo_month_pct"),
        "static_month": result["static_short_oil"].get("geo_month_pct"),
        "excess_month": ex.get("geo_month_pct"),
        "p1": result["p1"],
        "joint": g["joint"],
    }, indent=2))


if __name__ == "__main__":
    main()
