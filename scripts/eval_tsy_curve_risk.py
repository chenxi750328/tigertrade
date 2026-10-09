#!/usr/bin/env python3
"""Dollar risk of two treasury curve spreads. Not a position.

One ultra 10-year against one 10-year, and one ultra bond against one bond.
Each point is $1,000. A static hold earns the mean of that daily change.
The mean is not a signal, and a kinder recent window is not a trade.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "models/tsy_curve_risk.json"
DAILY = Path.home() / "trading_data/kline/1d"
WIDE = Path.home() / "trading_data/kline/1d_wide"
EQUITY = 50884.01
ROOM = 2753.0
MULT = 1000.0


def load(sym):
    path = DAILY / f"{sym}main.csv"
    if not path.exists():
        path = WIDE / f"{sym}main.csv"
    frame = pd.read_csv(path, usecols=["time", "close"])
    frame["close"] = pd.to_numeric(frame["close"], errors="coerce")
    frame["day"] = pd.to_datetime(frame["time"], utc=True)
    frame = frame.dropna().drop_duplicates("day", keep="last").set_index("day").sort_index()
    return frame["close"].astype(float)


def describe(series):
    series = series.dropna()
    std = float(series.std())
    mean = float(series.mean())
    ret = series / EQUITY
    eq = (1.0 + ret).cumprod()
    months = ret.resample("ME").sum()
    n_m = max(1, len(months))
    geo = float(eq.iloc[-1] ** (1.0 / n_m) - 1.0) * 100.0
    return {
        "days": int(len(series)),
        "mean_usd": mean,
        "std_usd": std,
        "two_sigma_usd": 2.0 * std,
        "fits_drawdown_room": bool(2.0 * std < ROOM),
        "frac_abs_gt_room": float((series.abs() > ROOM).mean()),
        "t_of_mean": float(mean / (std / np.sqrt(len(series)))) if std > 0 else None,
        "geo_month_pct": geo,
        "max_dd": float((eq / eq.cummax() - 1.0).min()),
    }


def main():
    zn, tn = load("ZN"), load("TN")
    zb, ub = load("ZB"), load("UB")
    if any(not (80.0 < float(s.median()) < 180.0) for s in (zn, tn, zb, ub)):
        result = {"rule": "No position. Treasury prices are not a percent of par.", "scored": False}
        OUT.write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result, indent=2))
        return
    tn_zn = (MULT * (tn - zn).diff()).dropna()
    ub_zb = (MULT * (ub - zb).diff()).dropna()
    result = {
        "rule": "No position. One TN minus one ZN, and one UB minus one ZB, in dollars per day. The mean of a static hold is not a signal.",
        "scored": False,
        "room_usd": ROOM,
        "tn_minus_zn": {"full": describe(tn_zn), "last_252": describe(tn_zn.tail(252))},
        "ub_minus_zb": {"full": describe(ub_zb), "last_252": describe(ub_zb.tail(252))},
        "gates": {"joint": False},
    }
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
