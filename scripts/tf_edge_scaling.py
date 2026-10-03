#!/usr/bin/env python3
"""Does a longer horizon fix the cost problem?

The intraday scan found the per-trade edge (~1 tick) is smaller than the round-trip
cost. This script re-runs a small rule family on 60-minute and daily bars across the
15 main-continuous instruments and reports the quantity that actually matters:

    edge_ratio = mean gross move per trade (bps of notional) / round-trip cost (bps)

Execution is honest: a close-based signal is entered at the NEXT bar's open (taker).
Maker fills on mean-reversion entries are modelled by requiring the limit price to be
traded back through within --fill-bars, otherwise the trade is skipped.
"""
import argparse
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ml_panel_walkforward import COST_BPS, load_rolls  # noqa: E402

SIGNALS = ("breakout", "momentum", "revert")


def load_ohlc(path, rolls):
    df = pd.read_csv(path, usecols=["time", "open", "high", "low", "close", "volume"])
    df["time"] = pd.to_datetime(df["time"], utc=True)
    df = df.drop_duplicates("time").set_index("time").sort_index()
    df = df[df["close"] > 0]
    bad = df.index.normalize().isin(list(rolls))
    df = df[~bad]
    lr = np.log(df["close"]).diff()
    df = df.assign(roll_gap=lr.abs() > 0.10)
    return df[~df["roll_gap"].fillna(False)].drop(columns=["roll_gap"])


def atr(df, n=14):
    pc = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(span=n, min_periods=n).mean()


def signal(df, kind, lookback, q):
    c = df["close"].to_numpy()
    if kind == "breakout":
        hi = df["high"].rolling(lookback).max().shift(1).to_numpy()
        lo = df["low"].rolling(lookback).min().shift(1).to_numpy()
        direction = np.where(c > hi, 1.0, np.where(c < lo, -1.0, 0.0))
    elif kind == "momentum":
        r = pd.Series(c).pct_change(lookback).to_numpy()
        thr = np.nanquantile(np.abs(r), 1 - q)
        direction = np.where(np.abs(r) > thr, np.sign(r), 0.0)
    else:
        r = pd.Series(c).pct_change(lookback).to_numpy()
        thr = np.nanquantile(np.abs(r), 1 - q)
        direction = np.where(np.abs(r) > thr, -np.sign(r), 0.0)
    on = (direction != 0) & (direction != np.roll(direction, 1))
    on[:lookback + 2] = False
    return np.where(on)[0], direction[on]


def run_trades(df, idx, side, tp, sl, hold, cost_bps, fill_bars, maker):
    op, hi, lo, cl = (df[k].to_numpy() for k in ("open", "high", "low", "close"))
    av = atr(df).to_numpy()
    px = cl[idx]
    cost_ret = 2 * cost_bps * 1e-4
    out = []
    for k, (i, s) in enumerate(zip(idx, side)):
        if i + 1 + fill_bars >= len(df) or not np.isfinite(av[i]):
            continue
        if maker:
            lim = cl[i]
            seg = slice(i + 1, min(len(df), i + 1 + fill_bars))
            seg_lo, seg_hi = lo[seg], hi[seg]
            touched = (seg_lo <= lim) if s > 0 else (seg_hi >= lim)
            if not touched.any():
                continue
            e = i + 1 + int(np.argmax(touched))
            entry = lim
        else:
            e = i + 1
            entry = op[e] + s * 0.5 * (av[i] * 0.02)
        tpp = entry + s * tp * av[i]
        slp = entry - s * sl * av[i]
        end = min(len(df) - 1, e + hold)
        pnl = None
        for j in range(e, end + 1):
            hit_sl = (lo[j] <= slp) if s > 0 else (hi[j] >= slp)
            hit_tp = (hi[j] >= tpp) if s > 0 else (lo[j] <= tpp)
            if hit_sl:
                pnl = s * (slp - entry)
                break
            if hit_tp:
                pnl = s * (tpp - entry)
                break
        if pnl is None:
            pnl = s * (cl[end] - entry)
        gross_bps = pnl / px[k] * 1e4
        out.append((df.index[e], gross_bps, gross_bps - 2 * cost_bps, s, av[i] / px[k]))
    if not out:
        return None
    t = pd.DataFrame(out, columns=["time", "gross_bps", "net_bps", "side", "atr_rel"])
    rt = cost_ret
    t["ret"] = t["net_bps"] * 1e-4
    return t


def summarize(t, bars_per_year):
    if t is None or len(t) < 40:
        return None
    t = t.sort_values("time").set_index("time")
    days = t["ret"].groupby(t.index.normalize()).sum()
    bd = pd.bdate_range(days.index.min(), days.index.max(), tz="UTC")
    days = days.reindex(bd, fill_value=0.0)
    w, l = t["net_bps"][t["net_bps"] > 0], t["net_bps"][t["net_bps"] <= 0]
    ann = np.sqrt(252)
    return dict(n=len(t), win=round(float(len(w) / len(t)), 3),
                payoff=round(float(w.mean() / -l.mean()), 2) if len(w) and len(l) else None,
                gross_bps=round(float(t["gross_bps"].mean()), 1),
                net_bps=round(float(t["net_bps"].mean()), 1),
                sharpe=round(float(days.mean() / days.std() * ann), 2) if days.std() > 0 else 0.0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=os.path.expanduser("~/trading_data/kline/60m"))
    ap.add_argument("--bpy", type=int, default=24 * 252, help="bars per year (for context)")
    ap.add_argument("--split", default="2022-01-01")
    ap.add_argument("--hold-mult", type=float, default=3.0, help="hold bars = round(hold_mult*lookback)")
    a = ap.parse_args()
    rolls_dir = os.path.join(a.dir, "rolls")
    files = sorted(x for x in os.listdir(a.dir) if x.endswith(".csv"))
    split = pd.Timestamp(a.split, tz="UTC")
    rows = []
    for f in files:
        sym = f[:-4]
        df = load_ohlc(os.path.join(a.dir, f), load_rolls(rolls_dir, sym))
        if len(df) < 2000:
            continue
        cb = COST_BPS.get(sym, 3.0)
        for kind, lb, q in (("breakout", 200, 0), ("momentum", 120, 0.05), ("revert", 120, 0.05),
                            ("breakout", 60, 0), ("momentum", 24, 0.05), ("revert", 24, 0.05)):
            idx, side = signal(df, kind, lb, q)
            if len(idx) < 50:
                continue
            hold = int(max(2, a.hold_mult * lb))
            for tp, sl in ((3, 1), (2, 1)):
                for maker in (False, True):
                    t = run_trades(df, idx, side, tp, sl, hold, cb, 3, maker)
                    if t is None:
                        continue
                    ins = summarize(t[t["time"] < split], a.bpy)
                    oos = summarize(t[t["time"] >= split], a.bpy)
                    if not oos:
                        continue
                    row = dict(sym=sym, sig=kind, lb=lb, tp=tp, sl=sl,
                                     fill="maker" if maker else "taker", cost_bps=cb,
                                     is_n=ins and ins["n"], is_net=ins and ins["net_bps"],
                                     oos_n=oos["n"], oos_win=oos["win"], oos_payoff=oos["payoff"],
                                     oos_gross=oos["gross_bps"], oos_net=oos["net_bps"],
                                     oos_sharpe=oos["sharpe"],
                                     edge_ratio=round(oos["gross_bps"] / (2 * cb), 2))
                    for y in sorted(set(t["time"].dt.year)):
                        ty = t[t["time"].dt.year == y]
                        row[f"n_{y}"] = len(ty)
                        row[f"net_{y}"] = round(float(ty["net_bps"].mean()), 1) if len(ty) >= 15 else None
                    rows.append(row)
    d = pd.DataFrame(rows)
    out = os.path.expanduser("~/trading_data/research/tf_edge_scaling.csv")
    d.to_csv(out, index=False)
    print(f"configs={len(d)} -> {out}")
    print("\n=== edge_ratio (gross bps per trade / round-trip cost) by timeframe family ===")
    piv = d.groupby(["sig", "fill"])[["edge_ratio", "oos_net", "oos_sharpe"]].median().round(2)
    print(piv.to_string())
    print("\n=== in BOTH windows net-positive, sorted by OOS net bps ===")
    good = d[(d["is_net"] > 0) & (d["oos_net"] > 0)].sort_values("oos_net", ascending=False)
    print(f"count={len(good)}")
    print(good.head(25).to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
