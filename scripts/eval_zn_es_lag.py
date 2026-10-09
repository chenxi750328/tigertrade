#!/usr/bin/env python3
"""One ZN, signed by yesterday's ES close-to-close. Flight to quality.

Long ZN when the prior ES close-to-close fell, short when it rose. ZN only:
the ES-ZN spread hedge does not fit the room. Same-day ES is not used.
Do not flip the sign.
"""
import numpy as np
import pandas as pd

from zn_one_lot import ROOT, bars, score


def next_position(es_close):
    es_cc = es_close.diff()
    return (-np.sign(es_cc)).where(es_cc.ne(0), 0.0).shift(1)


def _check_sign():
    idx = pd.date_range("2020-01-06", periods=4, freq="B", tz="UTC")
    held = next_position(pd.Series([100.0, 90.0, 100.0, 100.0], idx))
    if not (held.iloc[0] != held.iloc[0] and held.iloc[2] == 1.0 and held.iloc[3] == -1.0):
        raise RuntimeError("flight-to-quality did not go long ZN after an ES drop")


if __name__ == "__main__":
    _check_sign()
    both = bars("ZN")["close"].to_frame("zn").join(bars("ES")["close"].rename("es"), how="inner").dropna()
    if len(both) < 252:
        raise RuntimeError("ZN and ES overlap is shorter than 252 sessions")
    held = next_position(both["es"])
    es_ret = both["es"].pct_change()
    score(held, both["zn"], ROOT / "models/zn_es_lag.json", {
        "rule": "One ZN. Long the next close-to-close when the prior ES close-to-close fell, short when it rose. ZN only; the spread hedge is not held. Same-day ES is not used. Roll gaps removed. 1.6bp one-way on a position change. One lot.",
        "sign": "long_zn_after_es_drop",
        "not_the_spread": "models/es_zn_ratio.json",
        "overlap_days": int(len(both)),
        "pos_corr_with_same_day_es": float(held.fillna(0.0).corr(es_ret)),
    })
