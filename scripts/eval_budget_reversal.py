#!/usr/bin/env python3
"""One-day reversal on the contracts whose daily risk fits the room.

Yesterday's close-to-close sign is faded. The next session is open to close.
The universe is fixed from the drawdown room: ZN, ZB, and the three grains.
No name is dropped after the result, and the sign is not reversed.
Per-contract one-way bps, paid on the position change. Equal weight, gross 1.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DAILY = Path.home() / "trading_data/kline/1d"
OUT = ROOT / "models/budget_reversal.json"
ROOM = 2753.0
# One-way bps, the same table as the 15-name panel.
COST = {"ZN": 1.6e-4, "ZB": 3.0e-4, "ZC": 6.7e-4, "ZS": 2.9e-4, "ZW": 5.5e-4}
# Dollar multiplier for one contract, used only for the room check.
MULT = {"ZN": 1000.0, "ZB": 1000.0, "ZC": 5000.0, "ZS": 5000.0, "ZW": 5000.0}
NAMES = list(COST)


def load(sym):
    frame = pd.read_csv(DAILY / f"{sym}main.csv", usecols=["time", "open", "close"])
    frame["open"] = pd.to_numeric(frame["open"], errors="coerce")
    frame["close"] = pd.to_numeric(frame["close"], errors="coerce")
    frame["day"] = pd.to_datetime(frame["time"], utc=True).dt.strftime("%Y-%m-%d")
    frame = frame.drop(columns=["time"])
    return frame.drop_duplicates("day", keep="last").set_index("day").sort_index()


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
    # Up yesterday, so short today. The future falls from the open to the close.
    if not ((110.0 / 100.0 - 1.0) > 0):
        raise RuntimeError("synthetic up day was not positive")
    gross = -1.0 * (100.0 / 110.0 - 1.0)
    if not (gross > 0):
        raise RuntimeError("fading yesterday's gain was not a profit")


def main():
    _check_sign()
    opens, closes = {}, {}
    for sym in NAMES:
        frame = load(sym)
        opens[sym] = frame["open"]
        closes[sym] = frame["close"]
    op = pd.DataFrame(opens).sort_index()
    cl = pd.DataFrame(closes).sort_index()
    op.index = pd.to_datetime(op.index)
    cl.index = pd.to_datetime(cl.index)
    cc = cl.pct_change(fill_method=None)
    oc = cl / op - 1.0
    pos = -np.sign(cc).shift(1)
    bad = oc.abs() > 0.15
    pos = pos.mask(bad)
    gross = pos * oc
    turn = pos.diff().abs()
    turn.iloc[0] = pos.iloc[0].abs()
    cost = turn * pd.Series(COST)
    net = gross - cost
    # Equal weight of the names that have a position that day.
    active = pos.notna() & (pos != 0)
    n_active = active.sum(axis=1).replace(0, np.nan)
    port = net.sum(axis=1) / n_active
    basket = oc.mean(axis=1)
    port = port.dropna()
    basket = basket.reindex(port.index).fillna(0.0)
    cov = port.rolling(252, min_periods=126).cov(basket).shift(1)
    var = basket.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan)
    excess = (port - beta * basket).dropna()
    # One lot of every name at once, unsigned moves. Signs are not chosen from this number.
    one_lot = ((cl - op) * pd.Series(MULT)).dropna(how="any")
    sigma2 = float(one_lot.sum(axis=1).std() * 2.0)
    stats = summarize(port)
    result = {
        "rule": "Fade yesterday's close-to-close on ZN, ZB, ZC, ZS, and ZW. Next session open to close. Equal weight. Panel one-way bps on the position change. The list is the contracts that fit the room, and it is not edited after the result.",
        "sign": "fade_yesterdays_close_to_close",
        "names": NAMES,
        "scored": True,
        "package_2sigma_usd": sigma2,
        "fits_drawdown_room": bool(sigma2 < ROOM),
        "room_usd": ROOM,
        **stats,
        "in_market": float((n_active.reindex(port.index) > 0).mean()),
        "buyhold": summarize(basket),
        "excess_vs_buyhold": summarize(excess),
        "gates": {},
    }
    g = result["gates"]
    g["month_gt_5"] = stats.get("geo_month_pct", 0) > 5
    g["sharpe_gt_2"] = stats.get("sharpe", 0) > 2
    g["dd_lt_10"] = stats.get("max_dd", -1) > -0.10
    g["win_gt_60"] = stats.get("win", 0) > 0.60
    g["payoff_gt_2"] = stats.get("payoff", 0) > 2
    g["joint"] = all(g.values())
    ex = result["excess_vs_buyhold"]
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
        "geo_month_pct": result["geo_month_pct"],
        "sharpe": result["sharpe"],
        "max_dd": result["max_dd"],
        "win": result["win"],
        "payoff": result["payoff"],
        "in_market": result["in_market"],
        "package_2sigma_usd": result["package_2sigma_usd"],
        "fits_drawdown_room": result["fits_drawdown_room"],
        "buyhold_month": result["buyhold"].get("geo_month_pct"),
        "excess_month": ex.get("geo_month_pct"),
        "excess_sharpe": ex.get("sharpe"),
        "p1": result["p1"],
        "joint": g["joint"],
    }, indent=2))


if __name__ == "__main__":
    main()
