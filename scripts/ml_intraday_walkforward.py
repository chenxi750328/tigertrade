#!/usr/bin/env python3
"""Intraday (5-minute) LightGBM walk-forward on 1-minute OHLCV files.

Each CSV in --dir (columns time,open,high,low,close,volume) is resampled to --bar
minutes. Features are stationary (vol-normalised returns, session clock, return since
UTC-day open, volume surprise, range position, other instruments' recent returns for
lead-lag). Target: vol-normalised forward return over --horizon bars. Retrained every
--retrain-months on an expanding window; backtest reuses ml_panel_walkforward.
"""
import argparse
import json
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ml_panel_walkforward import backtest, stats, walk_forward  # noqa: E402

LBS = (1, 3, 6, 12, 24, 48, 96, 288)


def load_bars(path, bar):
    df = pd.read_csv(path, usecols=["time", "open", "high", "low", "close", "volume"])
    df["time"] = pd.to_datetime(df["time"], utc=True)
    df = df.drop_duplicates("time").set_index("time").sort_index()
    df = df[df["close"] > 0]
    r = f"{bar}min"
    o = df.resample(r, label="right", closed="right").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}).dropna()
    return o


def features(o, bars_per_day):
    lr = np.log(o["close"]).diff()
    gap = o.index.to_series().diff() > pd.Timedelta(hours=2)
    lr[gap | (lr.abs() > 0.08)] = 0.0
    lr = lr.fillna(0.0)
    sig = lr.ewm(span=bars_per_day * 2, min_periods=bars_per_day).std()
    cum = lr.cumsum()
    f = pd.DataFrame(index=o.index)
    for k in LBS:
        f[f"r{k}"] = (cum - cum.shift(k)) / (sig * np.sqrt(k))
    f["volratio"] = lr.ewm(span=12).std() / sig
    f["vol_lvl"] = sig / sig.rolling(bars_per_day * 60, min_periods=bars_per_day * 10).mean()
    lv = np.log1p(o["volume"])
    f["vol_z"] = (lv - lv.rolling(bars_per_day).mean()) / lv.rolling(bars_per_day).std()
    f["vol_z_tod"] = lv - lv.groupby([o.index.hour, o.index.minute]).transform(
        lambda x: x.rolling(20, min_periods=5).mean().shift(1))
    for n in (12, 48, 288):
        hi, lo = o["high"].rolling(n).max(), o["low"].rolling(n).min()
        f[f"pos{n}"] = (o["close"] - lo) / (hi - lo).replace(0, np.nan)
    f["bar_range"] = np.log(o["high"] / o["low"]) / sig
    f["bar_body"] = np.log(o["close"] / o["open"]) / sig
    day = o.index.normalize()
    day_open = cum.groupby(day).transform("first")
    f["r_day"] = (cum - day_open) / sig
    f["tod"] = o.index.hour * 60 + o.index.minute
    f["dow"] = o.index.dayofweek
    return f, lr, sig, cum


def build(data_dir, bar, horizon, symbols, skip=1):
    bpd = 24 * 60 // bar
    files = sorted(x for x in os.listdir(data_dir) if x.endswith(".csv"))
    syms = [x[:-4] for x in files if not symbols or x[:-4] in symbols]
    per = {}
    for s in syms:
        o = load_bars(os.path.join(data_dir, s + ".csv"), bar)
        per[s] = features(o, bpd)
        print(f"  {s}: {len(o):,} bars {o.index[0]} ~ {o.index[-1]}", flush=True)
    idx = pd.DatetimeIndex(sorted(set().union(*[set(v[0].index) for v in per.values()])))
    cross = pd.DataFrame(index=idx)
    for s, (f, *_rest) in per.items():
        for k in (1, 3, 12):
            cross[f"{s[:-4]}_r{k}"] = f[f"r{k}"].reindex(idx)
    rows = []
    for i, s in enumerate(syms):
        f, lr, sig, cum = per[s]
        f = f.join(cross, how="left")
        fwd = cum.shift(-(horizon + skip)) - cum.shift(-skip)
        f["fwd_ret"] = fwd
        f["y"] = (fwd / (sig * np.sqrt(horizon))).clip(-5, 5)
        f["sig"] = sig
        f["lr_next"] = lr.shift(-(1 + skip))
        f["asset"] = i
        f["sym"] = s
        rows.append(f)
    panel = pd.concat(rows).reset_index().rename(columns={"index": "time"})
    return panel.dropna(subset=["r288", "y", "vol_lvl"]), bpd


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=os.path.expanduser("~/trading_data/kline/1m"))
    ap.add_argument("--symbols", default=None)
    ap.add_argument("--bar", type=int, default=5)
    ap.add_argument("--horizon", type=int, default=12)
    ap.add_argument("--start", default="2022-01-01")
    ap.add_argument("--retrain-months", type=int, default=3)
    ap.add_argument("--rounds", type=int, default=300)
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--cost-bps", type=float, default=-1.0)
    ap.add_argument("--target-vol", type=float, default=0.10)
    ap.add_argument("--pred-scale", type=float, default=0.1)
    ap.add_argument("--smooth", type=int, default=6)
    ap.add_argument("--band", type=float, default=0.0)
    ap.add_argument("--deadzone", type=float, default=0.0)
    ap.add_argument("--skip", type=int, default=1, help="bars between signal and entry")
    ap.add_argument("--out", default=None)
    ap.add_argument("--load-preds", default=None)
    a = ap.parse_args()
    bpd = 24 * 60 // a.bar
    if a.load_preds:
        preds = pd.read_pickle(a.load_preds)
    else:
        syms = set(a.symbols.split(",")) if a.symbols else None
        panel, bpd = build(a.dir, a.bar, a.horizon, syms, a.skip)
        print(f"panel rows={len(panel):,}", flush=True)
        drop = {"time", "sym", "y", "fwd_ret", "sig", "lr_next"}
        cols = [c for c in panel.columns if c not in drop]
        params = dict(objective="huber", alpha=1.5, learning_rate=0.03, num_leaves=31,
                      min_data_in_leaf=5000, feature_fraction=0.7, bagging_fraction=0.3,
                      bagging_freq=1, lambda_l2=10.0, verbose=-1, num_threads=a.threads)
        preds = walk_forward(panel, cols, a.start, a.retrain_months, a.horizon, params, a.rounds)
        if a.out:
            preds.to_pickle(a.out)
    ic = preds.groupby([preds["sym"], preds["time"].dt.year]).apply(
        lambda g: round(float(np.corrcoef(g["pred"], g["y"])[0, 1]), 4))
    print("IC sym/year:", ic.unstack().to_string())
    for c in (0.0, a.cost_bps):
        daily, per = backtest(preds, a.target_vol, c, a.horizon, a.pred_scale, a.smooth,
                              a.deadzone, a.band, 0, bpd)
        print(f"cost={c}: per-asset sharpe {per}")
        print(f"cost={c}: PORTFOLIO", json.dumps(stats(daily)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
