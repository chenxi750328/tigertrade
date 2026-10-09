#!/usr/bin/env python3
"""Does a pre-close filter lift Tencent/SMIC overnight above a 26 bp round trip?

Rules are fixed before looking at 2022+. The volatility cutoff is the 2013-2021 median
and is not refit. A day is taken only when the condition is known at that close.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

DIR = Path.home() / "trading_data" / "hk" / "1d"
COST = 0.0026
SPLIT = "2022-01-01"
SYMS = ("00700", "00981")


def series(sym):
    df = pd.read_csv(DIR / f"{sym}.csv", parse_dates=["time"]).sort_values("time")
    df["time"] = pd.to_datetime(df["time"], utc=True)
    df["prev_close"] = df["close"].shift(1)
    df["prev_time"] = df["time"].shift(1)
    gap = (df["time"] - df["prev_time"]).dt.total_seconds() / 86400.0
    df["overnight"] = df["open"] / df["prev_close"] - 1.0
    df["intraday"] = df["close"] / df["open"] - 1.0
    df["gap_days"] = gap
    ok = gap.between(0.4, 12) & df["overnight"].between(-0.12, 0.12) & (df["open"] > 0)
    df = df.loc[ok].copy()
    df["prior_intraday"] = df["intraday"].shift(1)
    df["prior_overnight"] = df["overnight"].shift(1)
    df["ret5"] = df["close"].pct_change(5)
    df["vol20"] = df["close"].pct_change().rolling(20).std()
    df["weekend"] = df["gap_days"] >= 2.5
    return df.dropna(subset=["prior_intraday", "ret5", "vol20"])


def stats(ret, cost):
    net = ret - cost
    if len(net) < 5:
        return {"n": int(len(net))}
    eq = (1.0 + net).cumprod()
    dd = float((eq / eq.cummax() - 1.0).min())
    up, down = net[net > 0], net[net < 0]
    sharpe = float(net.mean() / net.std() * np.sqrt(252)) if net.std() > 0 else 0.0
    months = max(1, net.resample("ME").count().shape[0] if hasattr(net, "resample") else 1)
    # ret may be a Series with time index
    return {
        "n": int(len(net)),
        "gross_bps": float(ret.mean() * 1e4),
        "net_bps": float(net.mean() * 1e4),
        "sharpe": sharpe,
        "max_dd": dd,
        "day_win": float((net > 0).mean()),
        "payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
        "total_return_pct": float(eq.iloc[-1] - 1.0) * 100.0,
    }


def main():
    out = {}
    for sym in SYMS:
        df = series(sym).set_index("time")
        train, test = df[df.index < SPLIT], df[df.index >= SPLIT]
        vol_cut = float(train["vol20"].median())
        rules = {
            "always": lambda d: pd.Series(True, index=d.index),
            "weekend": lambda d: d["weekend"],
            "prior_intraday_down": lambda d: d["prior_intraday"] < 0,
            "prior_overnight_up": lambda d: d["prior_overnight"] > 0,
            "ret5_down": lambda d: d["ret5"] < 0,
            "vol_above_train_median": lambda d: d["vol20"] >= vol_cut,
        }
        out[sym] = {"vol_cut": vol_cut, "rules": {}}
        for name, fn in rules.items():
            out[sym]["rules"][name] = {
                "train_gross_bps": float(train.loc[fn(train), "overnight"].mean() * 1e4),
                "test": stats(test.loc[fn(test), "overnight"], COST),
                "test_gross": stats(test.loc[fn(test), "overnight"], 0.0),
            }
    text = json.dumps(out, indent=2)
    print(text, flush=True)
    dest = Path("/home/cx/tigertrade/models/hk_overnight_conditional.json")
    dest.write_text(text, encoding="utf-8")
    print("saved", dest, flush=True)


if __name__ == "__main__":
    main()
