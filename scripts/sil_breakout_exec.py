#!/usr/bin/env python3
"""How much of the breakout edge is real execution, not an optimistic fill?

Same primary (close beyond the 288-bar extreme) and same triple barrier (tp/sl in ATR,
time limit), but three honest ways to get filled:

  stop_level : buy-stop resting at the breakout level, filled at level + 1 tick.
               Only valid with --events cross (the level is known before the bar, so the
               stop can be resting; the fill happens when the range touches it).
  next_open  : market order on the NEXT bar's open + 1 tick. Only valid with
               --events close (a close beyond the level is only known at bar close).
  limit_close: resting limit at the signal bar's close (optimistic, kept as a bound).

Two look-ahead traps this script exists to avoid:
  * --events close with stop_level  -> fills at a price the bar already blew through.
  * --events cross with next_open   -> fills at the SAME bar's open, which precedes the cross.
"""
import argparse
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ml_intraday_walkforward import load_bars  # noqa: E402
from sil_meta_label import TICK, FEE, atr  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default=os.path.expanduser("~/trading_data/kline/sil_1m.csv"))
    ap.add_argument("--bar", type=int, default=5)
    ap.add_argument("--lookback", type=int, default=288)
    ap.add_argument("--tp", type=float, default=3.0)
    ap.add_argument("--sl", type=float, default=1.0)
    ap.add_argument("--hold", type=int, default=288)
    ap.add_argument("--risk", type=float, default=0.01)
    ap.add_argument("--events", default="cross", choices=["cross", "close"])
    ap.add_argument("--modes", default="stop_level,next_open,limit_close")
    ap.add_argument("--mode-e", default=None, help="entry mode for --events cross (stop_level/next_open)")
    a = ap.parse_args()
    o = load_bars(a.csv, a.bar)
    hi, lo, op, cl = (o[k].to_numpy() for k in ("high", "low", "open", "close"))
    av = atr(o).to_numpy()
    level_hi = pd.Series(hi).rolling(a.lookback).max().shift(1).to_numpy()
    level_lo = pd.Series(lo).rolling(a.lookback).min().shift(1).to_numpy()
    long_on = (cl > level_hi) & ~np.roll(cl > level_hi, 1)
    short_on = (cl < level_lo) & ~np.roll(cl < level_lo, 1)
    # honest crossings: the bar's range touches the resting stop price
    cross_long = (hi >= level_hi) & ~np.roll(hi >= level_hi, 1)
    cross_short = (lo <= level_lo) & ~np.roll(lo <= level_lo, 1)
    use_cross = a.events == "cross"
    lon = cross_long if use_cross else long_on
    shor = cross_short if use_cross else short_on
    idx = np.where((lon | shor) & np.isfinite(av) & np.isfinite(level_hi))[0]
    side = np.where(lon[idx], 1.0, -1.0)
    lvl = np.where(side > 0, level_hi[idx], level_lo[idx])
    print(f"bars={len(o):,} signals={len(idx):,} long={int((side>0).sum())}", flush=True)

    years = sorted(set(o.index.year))
    rows = []
    for mode in a.modes.split(","):
        e = idx + (0 if a.events == "cross" else 1)
        keep = e + a.hold + 1 < len(o)
        ee, ss, ll, aa = e[keep], side[keep], lvl[keep], av[idx[keep]]
        t = o.index[idx[keep]]
        if mode == "stop_level":
            if a.events != "cross":
                raise SystemExit("stop_level needs --events cross, otherwise the fill is look-ahead")
            entry = ll + ss * TICK
        elif mode == "next_open":
            if a.events != "close":
                raise SystemExit("next_open needs --events close, otherwise it fills at the same bar's open")
            entry = op[ee] + ss * TICK
        else:
            entry = cl[idx[keep]]
        tpp = entry + ss * a.tp * aa
        slp = entry - ss * a.sl * aa
        off = np.arange(a.hold)
        rows_pnl, rows_k = [], []
        for b in range(0, len(ee), 4000):
            sub = slice(b, min(len(ee), b + 4000))
            rr = ee[sub][:, None] + off[None, :]
            hs, ls, s2 = hi[rr], lo[rr], ss[sub][:, None]
            hit_tp = np.where(s2 > 0, hs >= tpp[sub][:, None], ls <= tpp[sub][:, None])
            hit_sl = np.where(s2 > 0, ls <= slp[sub][:, None], hs >= slp[sub][:, None])
            ftp = np.where(hit_tp.any(1), hit_tp.argmax(1), a.hold)
            fsl = np.where(hit_sl.any(1), hit_sl.argmax(1), a.hold)
            tp_win = ftp <= fsl
            tout = (ftp == a.hold) & (fsl == a.hold)
            ex = np.where(tp_win, tpp[sub] - ss[sub] * 0, slp[sub] + ss[sub] * TICK)
            ex = np.where(tout, cl[np.minimum(ee[sub] + a.hold - 1, len(cl) - 1)] - ss[sub] * TICK, ex)
            rows_pnl.append(ss[sub] * (ex - entry[sub]) - 2 * FEE)
            rows_k.append(np.where(tp_win, ftp, np.where(tout, a.hold - 1, fsl)) + ee[sub])
        pnl = np.concatenate(rows_pnl)
        kex = np.concatenate(rows_k)
        tr = pd.DataFrame({"time": t, "pnl": pnl, "k_exit": kex, "risk_px": a.sl * aa, "i": ee})
        busy, rr = -1, []
        for i, p, k, rp, tt in zip(tr["i"], tr["pnl"], tr["k_exit"], tr["risk_px"], tr["time"]):
            if i <= busy:
                continue
            busy = int(k)
            rr.append((tt, a.risk * p / rp))
        rt = pd.DataFrame(rr, columns=["time", "ret"]).set_index("time")
        daily = np.log1p(rt["ret"]).groupby(rt.index.normalize()).sum()
        bd = pd.bdate_range(daily.index.min(), daily.index.max(), tz="UTC")
        daily = daily.reindex(bd, fill_value=0.0)
        w, l = tr["pnl"][tr["pnl"] > 0], tr["pnl"][tr["pnl"] <= 0]
        print(f"\n== {mode}: n={len(rt):,} win={len(w)/len(tr):.3f} "
              f"payoff={w.mean()/-l.mean():.2f} exp={tr['pnl'].mean()*1000:+.2f} USD/contract "
              f"sharpe={daily.mean()/daily.std()*np.sqrt(252) if daily.std()>0 else 0:+.2f}", flush=True)
        yr = tr.set_index("time")
        line = []
        for y in years:
            g = yr[yr.index.year == y]
            line.append(f"{y}:{g['pnl'].mean()*1000:+.1f}({len(g)})" if len(g) >= 20 else f"{y}:--")
        print("   yearly exp(USD, trades):", "  ".join(line))
        rows.append((mode, len(rt), round(len(w) / len(tr), 3), round(float(w.mean() / -l.mean()), 2),
                     round(float(tr["pnl"].mean() * 1000), 2)))
    print("\n", pd.DataFrame(rows, columns=["mode", "n", "win", "payoff", "exp_usd"]).to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
