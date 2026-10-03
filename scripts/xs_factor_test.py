#!/usr/bin/env python3
"""Direct cross-sectional commodity factor test -- no ML, no beta.

Rank the 15 futures every week by a handful of known signals and trade deciles long/short
(dollar- and beta-neutral by construction). If a classic factor (positioning / hedging
pressure, momentum, short-term reversal, vol) has real cross-sectional alpha, it shows up here;
if not, no model is going to conjure it out of the same inputs.

Signals:
  hp      : CFTC hedging pressure  = managed-money net / open interest (contrarian)
  hp_z    : 3-year z-score of the above (positioning extreme)
  hp_chg  : 4-week change in managed-money net (flow)
  mom     : 60-day return (cross-sectional momentum)
  rev     : 5-day return (short-term reversal)
  vol     : 60-day realized vol percentile (low-vol preference)
"""
import argparse
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ml_panel_walkforward import COST_BPS, stats  # noqa: E402

CODES = {"SIL": "SILmain", "GC": "GCmain", "HG": "HGmain", "PL": "PLmain", "CL": "CLmain",
         "NG": "NGmain", "ZC": "ZCmain", "ZS": "ZSmain", "ZW": "ZWmain", "ES": "ESmain",
         "NQ": "NQmain", "RTY": "RTYmain", "YM": "YMmain", "ZN": "ZNmain", "ZB": "ZBmain"}
SYMS = list(CODES.values())


def load_px(dirpath, start, auto=False, min_assets=6, min_amount=0):
    from tf_edge_scaling import load_ohlc
    from ml_panel_walkforward import load_rolls
    rolls_dir = os.path.join(dirpath, "rolls")
    syms = SYMS
    if auto:
        syms = [f[:-4] for f in sorted(os.listdir(dirpath)) if f.endswith(".csv")]
    px = {}
    for s in syms:
        p = os.path.join(dirpath, s + ".csv")
        if not os.path.exists(p):
            continue
        c = load_ohlc(p, load_rolls(rolls_dir, s))["close"]
        c.index = (c.index + pd.Timedelta(hours=8)).normalize()
        px[s] = c[~c.index.duplicated()]
    P = pd.DataFrame(px).sort_index()
    P = P[P.notna().sum(axis=1) >= min_assets]
    if min_amount and min_amount > 0:
        amt = {}
        for s in P.columns:
            p = os.path.join(dirpath, s + ".csv")
            try:
                ad = pd.read_csv(p, usecols=["time", "amount"])
            except Exception:
                continue
            ad["time"] = pd.to_datetime(ad["time"], utc=True)
            ad = ad.drop_duplicates("time").set_index("time")
            ad.index = (ad.index + pd.Timedelta(hours=8)).normalize()
            amt[s] = ad["amount"].sort_index()
        A = pd.DataFrame(amt).reindex(P.index)
        liq = A.rolling(20, min_periods=10).mean()
        P = P.where(liq >= min_amount)
    P = P[P.index >= pd.Timestamp(start, tz="UTC")]
    return P


def cot_series(C, idx, col, lag=4, sign=1.0):
    s = C[col].reindex(C.index.union(idx)).sort_index().ffill().reindex(idx).shift(lag)
    return sign * s.to_numpy()


def build_signals(P, cot_csv):
    R = np.log(P).diff()
    R[R.abs() > 0.15] = np.nan
    sig = {"mom": np.log(P).diff(60), "rev": -np.log(P).diff(5), "rev20": -np.log(P).diff(20),
           "vol": -R.rolling(60).std()}
    if cot_csv and os.path.exists(cot_csv):
        C = pd.read_csv(cot_csv, index_col=0, parse_dates=True)
        idx = pd.Index(P.index.tz_localize(None))
        for key, col, sgn in (("hp", "mm_ratio", -1.0), ("hp_z", "mm_ratio_z", -1.0),
                              ("hp_chg", "mm_d4", 1.0)):
            d = {}
            for code, sym in CODES.items():
                c = f"cot_{code}_{col}"
                if c in C.columns:
                    d[sym] = cot_series(C, idx, c, sign=sgn)
            if d:
                sig[key] = pd.DataFrame(d, index=idx).set_axis(P.index, axis=0)
    return sig, R


def backtest(P, sig, R, cost_scale=1.0, target_vol=0.10, frac=0.3, rebal_dow=2,
             flat_cost_bps=None):
    out = {}
    for k, s in sig.items():
        cols = [c for c in s.columns if c in R.columns]
        if len(cols) < 4:
            continue
        Ri = R[cols]
        r = s[cols].rank(axis=1, pct=True)
        w = (r - 0.5) * 2.0
        w = w.where(w.abs() >= (1 - 2 * frac), np.nan)
        reb = pd.Series(False, index=P.index)
        reb[P.index.dayofweek == rebal_dow] = True
        held = w.where(reb).ffill().fillna(0.0)
        held = held.sub(held.mean(axis=1), axis=0)
        gross = (held.shift(1) * Ri).sum(axis=1)
        cb = np.array([(flat_cost_bps if flat_cost_bps is not None else COST_BPS.get(x, 3.0)) * cost_scale for x in cols])
        cost = (held.diff().abs() * cb * 1e-4).sum(axis=1)
        pnl = (gross - cost).fillna(0.0)
        out[k] = pnl * (target_vol / np.sqrt(252)) / (pnl.std() or 1)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=os.path.expanduser("~/trading_data/kline/1d"))
    ap.add_argument("--cot", default=os.path.expanduser("~/trading_data/alt/cot_features.csv"))
    ap.add_argument("--start", default="2011-01-01")
    ap.add_argument("--cost-scale", type=float, default=1.0)
    ap.add_argument("--frac", type=float, default=0.3, help="top/bottom fraction of the panel")
    ap.add_argument("--auto", action="store_true", help="discover all csvs in --dir")
    ap.add_argument("--min-assets", type=int, default=6)
    ap.add_argument("--cost-bps", type=float, default=None, help="flat per-side cost in bps")
    ap.add_argument("--rebal-dow", type=int, default=2, help="0=Mon..4=Fri")
    ap.add_argument("--only", default="", help="comma list to restrict the universe")
    ap.add_argument("--min-amount", type=float, default=0.0, help="min 20d avg turnover (native ccy)")
    a = ap.parse_args()
    P = load_px(a.dir, a.start, a.auto, a.min_assets, a.min_amount)
    if a.only:
        keep = [s.strip() for s in a.only.split(",") if s.strip() in P.columns]
        P = P[keep]
    sig, R = build_signals(P, a.cot)
    print(f"panel {P.shape} {P.index[0].date()}..{P.index[-1].date()} signals={list(sig)}", flush=True)
    res = backtest(P, sig, R, cost_scale=a.cost_scale, frac=a.frac, rebal_dow=a.rebal_dow,
                   flat_cost_bps=a.cost_bps)
    for k, pnl in res.items():
        st = stats(pnl)
        yr = pnl.groupby(pnl.index.year).apply(lambda d: round(float(d.sum()), 3))
        print(f"{k:7s} sharpe={st['sharpe']:+.2f} ann={st['ann_ret']:+.3f} dd={st['max_dd']:+.3f} "
              f"mwin={st['month_win']:.2f} payoff={st['payoff']:.2f} | {yr.to_dict()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
