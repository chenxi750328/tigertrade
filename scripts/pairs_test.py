#!/usr/bin/env python3
"""Metal pairs / cointegration mean-reversion test -- a different mechanism from ranking.

Trade the log spread between two related metals when it stretches: z = (spread - MA) / SD.
Enter at |z| >= z_in, exit at |z| <= z_out, dollar-neutral (one unit long, one short scaled by
the rolling hedge ratio). Walk-forward MA/SD, per-leg costs. Focused on silver because it is the
target instrument: GC/SIL (gold-silver ratio), PL/GC, HG/GC.
"""
import argparse
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ml_panel_walkforward import COST_BPS, stats  # noqa: E402

PAIRS = [("GCmain", "SILmain"), ("PLmain", "GCmain"), ("HGmain", "GCmain"),
         ("SILmain", "HGmain"), ("GCmain", "HGmain")]


def load(dirpath, syms):
    from tf_edge_scaling import load_ohlc
    from ml_panel_walkforward import load_rolls
    rolls_dir = os.path.join(dirpath, "rolls")
    px = {}
    for s in syms:
        p = os.path.join(dirpath, s + ".csv")
        if not os.path.exists(p):
            continue
        c = load_ohlc(p, load_rolls(rolls_dir, s))["close"]
        c.index = (c.index + pd.Timedelta(hours=8)).normalize()
        px[s] = c[~c.index.duplicated()]
    return pd.DataFrame(px).sort_index()


def run_pair(P, a, b, window=60, z_in=1.5, z_out=0.5, stop=4.0, target_vol=0.10, cost_scale=1.0):
    X = pd.concat([np.log(P[a]), np.log(P[b])], axis=1).dropna()
    X.columns = ["a", "b"]
    ra, rb = X["a"].to_numpy(), X["b"].to_numpy()
    n = len(X)
    pos = np.zeros(n)            # +1 long spread(a-b), -1 short
    z = np.zeros(n)
    ma = pd.Series(ra - rb).rolling(window).mean().to_numpy()
    sd = pd.Series(ra - rb).rolling(window).std().to_numpy()
    spread = ra - rb
    beta = pd.Series(ra).rolling(window).cov(pd.Series(rb)) / pd.Series(rb).rolling(window).var()
    beta = beta.to_numpy()
    cur = 0
    for t in range(window, n):
        z[t] = (spread[t] - ma[t]) / sd[t] if sd[t] > 0 else 0.0
        if cur == 0:
            if z[t] >= z_in:
                cur = -1
            elif z[t] <= -z_in:
                cur = 1
        else:
            if abs(z[t]) <= z_out or abs(z[t]) >= stop:
                cur = 0
        pos[t] = cur
    da = np.diff(ra, prepend=ra[0])
    db = np.diff(rb, prepend=rb[0])
    hb = np.nan_to_num(beta)
    hb = np.where(np.abs(hb) > 5, np.nan, hb)
    hb = pd.Series(hb).ffill().fillna(1.0).to_numpy()
    gross = pos * (da - hb * db) / (1 + np.abs(hb))
    turn = np.abs(np.diff(pos, prepend=pos[0]))
    cb = (COST_BPS.get(a, 3.0) + COST_BPS.get(b, 3.0)) * 0.5 * cost_scale * 1e-4
    pnl = pd.Series(gross - turn * cb, index=X.index)
    pnl = pnl.fillna(0.0)
    pnl = pnl * (target_vol / np.sqrt(252)) / (pnl.std() or 1)
    return pnl, pos


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=os.path.expanduser("~/trading_data/kline/1d"))
    ap.add_argument("--start", default="2011-01-01")
    ap.add_argument("--z-in", type=float, default=1.5)
    ap.add_argument("--z-out", type=float, default=0.5)
    ap.add_argument("--cost-scale", type=float, default=1.0)
    a = ap.parse_args()
    syms = sorted({s for p in PAIRS for s in p})
    P = load(a.dir, syms)
    P = P[P.index >= pd.Timestamp(a.start, tz="UTC")]
    print(f"panel {P.shape} {P.index[0].date()}..{P.index[-1].date()}", flush=True)
    for x, y in PAIRS:
        if x not in P or y not in P:
            continue
        pnl, pos = run_pair(P, x, y, z_in=a.z_in, z_out=a.z_out, cost_scale=a.cost_scale)
        st = stats(pnl)
        trades = int((np.abs(np.diff(pos)) > 0).sum())
        yr = pnl.groupby(pnl.index.year).apply(lambda d: round(float(d.sum()), 3))
        print(f"{x[:3]}/{y[:3]} sharpe={st['sharpe']:+.2f} ann={st['ann_ret']:+.3f} dd={st['max_dd']:+.3f} "
              f"mwin={st['month_win']:.2f} payoff={st['payoff']:.2f} trades={trades} | {yr.to_dict()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
