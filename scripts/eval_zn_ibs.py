#!/usr/bin/env python3
"""One ZN, fade of its own close location. Same sign as the 15-name IBS book.

IBS = (close - low) / (high - low). Above one half, the next close-to-close
is short. Below one half, it is long. A zero range is flat. No 0.2/0.8 cut:
the panel used no threshold. Do not flip the sign.
"""
import numpy as np
import pandas as pd

from zn_one_lot import ROOT, bars, score


def next_position(high, low, close):
    span = high - low
    ibs = ((close - low) / span).where(span > 0)
    sig = (-np.sign(ibs - 0.5)).where(ibs.notna() & (ibs != 0.5), 0.0)
    return sig.shift(1)


def _check_sign():
    idx = pd.date_range("2020-01-06", periods=3, freq="B", tz="UTC")
    held = next_position(pd.Series(10.0, idx), pd.Series(0.0, idx), pd.Series([9.0, 1.0, 5.0], idx))
    if not (held.iloc[1] == -1.0 and held.iloc[2] == 1.0):
        raise RuntimeError("IBS fade did not short a close near the high")


if __name__ == "__main__":
    _check_sign()
    b = bars("ZN")
    score(next_position(b["high"], b["low"], b["close"]), b["close"], ROOT / "models/zn_ibs.json", {
        "rule": "One ZN. IBS = (close-low)/(high-low). Short the next close-to-close when IBS is above one half, long when it is below. Same fade as the 15-name book. No extra threshold. Roll gaps removed. 1.6bp one-way on a position change. One lot.",
        "sign": "fade_ibs",
        "same_sign_as": "models/ibs_fade.json",
    })
