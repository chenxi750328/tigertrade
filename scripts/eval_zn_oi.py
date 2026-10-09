#!/usr/bin/env python3
"""ZN-only open-interest confirmation. Same sign as the 15-name panel.

If open interest rose today, the next session holds the sign of today's
close-to-close return; otherwise flat. Do not flip the sign.
"""
from pathlib import Path

import numpy as np
import pandas as pd

from zn_one_lot import ROOT, bars, score

OI = Path.home() / "trading_data/kline/oi/ZNmain.csv"


def next_position(close, oi):
    cc = close.diff()
    sign = np.sign(cc).where((oi.diff() > 0) & cc.ne(0), 0.0)
    return sign.mask((cc / close.shift(1)).abs() > 0.15, 0.0).shift(1)


def _check_sign():
    idx = pd.date_range("2020-01-06", periods=4, freq="B", tz="UTC")
    close = pd.Series([100.0, 101.0, 100.0, 101.0], idx)
    held = next_position(close, pd.Series([10.0, 11.0, 12.0, 9.0], idx))
    if not (held.iloc[2] == 1.0 and held.iloc[3] == -1.0):
        raise RuntimeError("OI confirmation did not follow the day's sign")
    flat = next_position(close, pd.Series([10.0, 9.0, 8.0, 7.0], idx))
    if not (flat.iloc[2] == 0.0 and flat.iloc[3] == 0.0):
        raise RuntimeError("falling open interest was not kept flat")


if __name__ == "__main__":
    _check_sign()
    raw = pd.read_csv(OI)
    raw["time"] = pd.to_datetime(raw["time"], unit="ms", utc=True)
    oi = raw.set_index("time")["open_interest"].astype(float).sort_index()
    oi = oi[~oi.index.duplicated(keep="last")]
    both = bars("ZN")["close"].to_frame("close").join(oi.rename("oi"), how="inner").dropna()
    if len(both) < 252:
        raise RuntimeError("ZN price and open interest overlap is shorter than 252 sessions")
    score(next_position(both["close"], both["oi"]), both["close"], ROOT / "models/zn_oi.json", {
        "rule": "One ZN. If open interest rose today, the next session holds the sign of today's close-to-close return; otherwise flat. Same sign as the 15-name OI panel. Roll gaps removed. 1.6bp one-way on a position change. One lot.",
        "sign": "follow_when_oi_up",
        "same_sign_as": "models/oi_confirm.json",
        "overlap_days": int(len(both)),
    })
