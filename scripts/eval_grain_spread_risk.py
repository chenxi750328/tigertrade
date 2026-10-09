#!/usr/bin/env python3
"""Dollar risk of two grain spreads. Not a position.

Corn minus wheat is one contract each, 5000 bushels. The soy crush change uses
the already published weights, meal*0.022 + oil*11 - beans, times 5000 bushels.
A static hold earns the mean of that change. This script does not turn a
positive window into a trade.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

WIDE = Path.home() / "trading_data/kline/1d_wide"
OUT = Path(__file__).resolve().parents[1] / "models" / "grain_spread_risk.json"
ROOM = 2753.0


def load(sym):
    frame = pd.read_csv(WIDE / f"{sym}main.csv", usecols=["time", "close"])
    frame["day"] = pd.to_datetime(frame["time"], utc=True).dt.strftime("%Y-%m-%d")
    return frame.drop_duplicates("day", keep="last").set_index("day")["close"].astype(float)


def risk(series):
    series = series.dropna()
    std = float(series.std())
    mean = float(series.mean())
    return {
        "days": int(len(series)),
        "mean_usd": mean,
        "std_usd": std,
        "two_sigma_usd": 2.0 * std,
        "frac_abs_gt_room": float((series.abs() > ROOM).mean()),
        "t_of_mean": float(mean / (std / np.sqrt(len(series)))) if std > 0 else None,
    }


def main():
    corn, wheat = load("ZC"), load("ZW")
    beans, meal, oil = load("ZS"), load("ZM"), load("ZL")
    corn_wheat = (5000.0 * (corn.diff() - wheat.diff())).dropna()
    crush = ((meal * 0.022 + oil * 11.0 - beans).diff() * 5000.0).dropna()
    result = {
        "rule": "No position. One-lot corn minus wheat, and the published soy crush, sized in dollars. The mean of a static hold is not a signal.",
        "scored": False,
        "room_usd": ROOM,
        "corn_minus_wheat": {"full": risk(corn_wheat), "last_252": risk(corn_wheat.tail(252))},
        "soy_crush_change": {"full": risk(crush), "last_252": risk(crush.tail(252))},
        "gates": {"joint": False},
    }
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
