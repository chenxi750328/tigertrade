#!/usr/bin/env python3
"""Short hogs after corn rises. Sign frozen before the result.

Yesterday's corn close-to-close is the feed move. The next hog session is
short if corn rose and long if corn fell, from the open to the close, one
contract. The earn window is inside one daily bar, so a roll gap between
settlements is not the profit. Cost is one tick in and one tick out, $10
each, because the tick is 0.00025 dollars per pound on 40,000 pounds.
Corn is not replaced with meal after the result.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "models/hog_corn.json"
WIDE = Path.home() / "trading_data/kline/1d_wide"
DAILY = Path.home() / "trading_data/kline/1d"
EQUITY = 50884.01
ROOM = 2753.0
LB = 40000.0
TICK_USD = 10.0
ROUND_TRIP = TICK_USD * 2.0


def load(path):
    frame = pd.read_csv(path, usecols=["time", "open", "close"])
    frame["open"] = pd.to_numeric(frame["open"], errors="coerce")
    frame["close"] = pd.to_numeric(frame["close"], errors="coerce")
    frame["day"] = pd.to_datetime(frame["time"], utc=True).dt.strftime("%Y-%m-%d")
    return frame.drop(columns=["time"]).dropna().drop_duplicates("day", keep="last").set_index("day").sort_index()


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
    std = float(ret.std())
    geo = float(eq.iloc[-1] ** (1.0 / max(1, len(months))) - 1.0) * 100.0
    return {
        "days": int(len(dollar)),
        "start": str(pd.Timestamp(dollar.index.min()).date()),
        "end": str(pd.Timestamp(dollar.index.max()).date()),
        "geo_month_pct": geo,
        "sharpe": float(ret.mean() / std * np.sqrt(252)) if std > 0 else 0.0,
        "max_dd": float((eq / peak - 1.0).min()),
        "mean_usd": float(dollar.mean()),
        "win": float((dollar > 0).mean()),
        "payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
    }


def _check_sign():
    # Corn rose, so the hog is short. It falls a cent. The short profits.
    pos = -np.sign(1.0)
    gross = pos * LB * (0.69 - 0.70)
    if not (gross > 0):
        raise RuntimeError("shorting hogs after corn rose was not a profit")
    if ROUND_TRIP != 20.0:
        raise RuntimeError("the round trip is not two ticks")


def main():
    _check_sign()
    hog = load(WIDE / "HEmain.csv")
    corn = load(DAILY / "ZCmain.csv")
    both = hog.add_suffix("_h").join(corn.add_suffix("_c"), how="inner")
    both = both[(both > 0).all(axis=1)]
    if not (0.2 < float(both["close_h"].median()) < 2.0 and 2.0 < float(both["close_c"].median()) < 10.0):
        result = {
            "sign": "short_hogs_after_corn_rises",
            "scored": False,
            "reason": "price units are not $/lb and $/bu",
        }
        OUT.write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result, indent=2))
        return
    both.index = pd.to_datetime(both.index)
    corn_cc = both["close_c"].pct_change()
    corn_cc = corn_cc.where(corn_cc.abs() <= 0.15)
    pos = (-np.sign(corn_cc)).shift(1)
    d_h = both["close_h"] - both["open_h"]
    bad = d_h.abs() / both["open_h"] > 0.15
    pos = pos.mask(bad)
    pos = pos.where(pos != 0, np.nan)
    gross = pos * LB * d_h
    cost = pos.abs() * ROUND_TRIP
    net = (gross - cost).dropna()
    gross_d = gross.reindex(net.index)
    buy = (LB * d_h).reindex(net.index)
    ret = net / EQUITY
    basket = buy / EQUITY
    cov = ret.rolling(252, min_periods=126).cov(basket).shift(1)
    var = basket.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan)
    excess = ((ret - beta * basket) * EQUITY).dropna()
    sigma2 = float(buy.std() * 2.0)
    stats = summarize(net)
    result = {
        "rule": "One lean hog. Short the next open-to-close when yesterday's corn close-to-close rose, else long. Flat if corn was unchanged. Two ticks, $20, because the position is closed the same day. Meal is not added after the result.",
        "sign": "short_hogs_after_corn_rises",
        "scored": True,
        "round_trip_usd": ROUND_TRIP,
        "package_2sigma_usd": sigma2,
        "fits_drawdown_room": bool(sigma2 < ROOM),
        "room_usd": ROOM,
        **stats,
        "in_market": float(pos.reindex(net.index).notna().mean()) if len(net) else 0.0,
        "frac_short": float((pos.reindex(net.index) < 0).mean()) if len(net) else 0.0,
        "gross_before_cost": summarize(gross_d),
        "buyhold_open_to_close": summarize(buy.dropna()),
        "excess_vs_buyhold": summarize(excess),
        "gates": {},
    }
    traded = result["in_market"] > 0
    g = result["gates"]
    g["month_gt_5"] = traded and stats.get("geo_month_pct", 0) > 5
    g["sharpe_gt_2"] = traded and stats.get("sharpe", 0) > 2
    g["dd_lt_10"] = traded and stats.get("max_dd", -1) > -0.10
    g["win_gt_60"] = traded and stats.get("win", 0) > 0.60
    g["payoff_gt_2"] = traded and stats.get("payoff", 0) > 2
    g["joint"] = all(g.values())
    ex = result["excess_vs_buyhold"]
    result["p1"] = {
        "month_gt_1_5": traded and stats.get("geo_month_pct", 0) > 1.5,
        "sharpe_gt_1": traded and stats.get("sharpe", 0) > 1.0,
        "dd_lt_12": traded and stats.get("max_dd", -1) > -0.12,
        "win_gt_52": traded and stats.get("win", 0) > 0.52,
        "excess_month_positive": ex.get("geo_month_pct", 0) > 0,
        "fits_room": result["fits_drawdown_room"],
    }
    result["p1"]["joint"] = all(result["p1"].values())
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({
        "days": result["days"],
        "start": result["start"],
        "end": result["end"],
        "frac_short": result["frac_short"],
        "geo_month_pct": result["geo_month_pct"],
        "sharpe": result["sharpe"],
        "max_dd": result["max_dd"],
        "mean_usd": result["mean_usd"],
        "win": result["win"],
        "payoff": result["payoff"],
        "in_market": result["in_market"],
        "gross_month": result["gross_before_cost"].get("geo_month_pct"),
        "gross_mean_usd": result["gross_before_cost"].get("mean_usd"),
        "buyhold_month": result["buyhold_open_to_close"].get("geo_month_pct"),
        "excess_month": ex.get("geo_month_pct"),
        "package_2sigma_usd": result["package_2sigma_usd"],
        "fits_drawdown_room": result["fits_drawdown_room"],
        "p1": result["p1"],
        "joint": g["joint"],
    }, indent=2))


if __name__ == "__main__":
    main()
