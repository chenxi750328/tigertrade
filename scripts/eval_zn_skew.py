#!/usr/bin/env python3
"""One ZN, signed by yesterday's CBOE SKEW change. Flight to quality.

Long the next close-to-close when SKEW rose, short when it fell. SKEW is
above 100 on every day in the file, so the level is not a signal; the change
is. Same-day SKEW is not used. Do not flip the sign.
"""
from pathlib import Path

import numpy as np
import pandas as pd

from zn_one_lot import ROOT, bars, score

ALT = Path.home() / "trading_data/alt"


def next_position(skew):
    chg = skew.diff()
    return np.sign(chg).where(chg.ne(0), 0.0).shift(1)


def _check_sign():
    idx = pd.date_range("2020-01-06", periods=4, freq="B", tz="UTC")
    held = next_position(pd.Series([100.0, 110.0, 90.0, 90.0], idx))
    if not (held.iloc[0] != held.iloc[0] and held.iloc[2] == 1.0 and held.iloc[3] == -1.0):
        raise RuntimeError("SKEW rise was not a long ZN the next session")


def daily(path, date_col, value_col, na=None):
    df = pd.read_csv(path, na_values=na)
    df["day"] = pd.to_datetime(df[date_col], utc=True).dt.normalize()
    return df.dropna(subset=[value_col]).drop_duplicates("day").set_index("day")[value_col].astype(float).sort_index()


if __name__ == "__main__":
    _check_sign()
    skew = daily(ALT / "SKEW_History.csv", "DATE", "SKEW")
    zn = bars("ZN")["close"]
    zn.index = zn.index.tz_convert("UTC").normalize()
    both = zn.to_frame("zn").join(skew.rename("skew"), how="inner").dropna()
    both = both[~both.index.duplicated(keep="last")]
    if len(both) < 252:
        raise RuntimeError("ZN and SKEW overlap is shorter than 252 sessions")
    if not (both["skew"] > 100).all():
        raise RuntimeError("SKEW fell to 100 or below; the change rule assumed the level is not a split")
    held = next_position(both["skew"])
    vix = daily(ALT / "VIXCLS.csv", "observation_date", "VIXCLS", ["."])
    es = bars("ES")["close"]
    es.index = es.index.tz_convert("UTC").normalize()
    aligned = pd.concat([
        held.fillna(0.0).rename("skew"),
        np.sign(vix.diff()).clip(lower=0).shift(1).rename("vix"),
        (-np.sign(es.pct_change())).shift(1).rename("es"),
    ], axis=1).dropna()
    score(held, both["zn"], ROOT / "models/zn_skew.json", {
        "rule": "One ZN. Long the next close-to-close when yesterday's CBOE SKEW rose, short when it fell. The level versus 100 is not used, because SKEW is above 100 throughout the file. Same-day SKEW is not used. Roll gaps removed. 1.6bp one-way on a position change. One lot.",
        "sign": "long_zn_after_skew_rise",
        "pos_corr_with_vix_long_only": float(aligned["skew"].corr(aligned["vix"])),
        "pos_corr_with_es_lag": float(aligned["skew"].corr(aligned["es"])),
        "overlap_days": int(len(both)),
    })
