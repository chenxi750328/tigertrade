#!/usr/bin/env python3
"""Raw-edge scan on SIL 5-minute bars: is there any entry rule with positive
expectancy after costs, before any machine learning?

Signals are state-change events. Each event is evaluated with a triple barrier
(tp/sl in ATR multiples, time limit in bars) using vectorised first-touch logic.
Costs are explicit per leg:
  taker: 1 tick slippage + FEE,  maker(limit): 0 slippage + FEE (TP legs are limits)
Selection window is printed first, out-of-sample window second; only rules that are
positive in BOTH are worth modelling.
"""
import argparse
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ml_intraday_walkforward import load_bars  # noqa: E402
from sil_meta_label import TICK, FEE, atr  # noqa: E402

HOLDS = (12, 48, 288)
GEOMS = ((1, 1), (1.5, 1), (2, 1), (1, 1.5), (1, 2), (2, 2), (3, 1))


def build_signals(o):
    c = o["close"].to_numpy()
    hi, lo, vol = o["high"].to_numpy(), o["low"].to_numpy(), o["volume"].to_numpy()
    lr = np.log(o["close"]).diff()
    lr[o.index.to_series().diff() > pd.Timedelta(hours=2)] = 0.0
    lr = lr.fillna(0).to_numpy()
    av = atr(o).to_numpy()
    sig = {}

    def add(name, mask, direction):
        m = np.asarray(mask) & np.isfinite(direction) & np.isfinite(av)
        d = np.zeros_like(m, dtype=int)
        d[m] = np.sign(direction[m]).astype(int)
        on = m & (d != 0) & (np.roll(d, 1) != d) & (np.roll(m, 1) == False)  # noqa: E712
        on[0] = False
        sig[name] = (np.where(on)[0], d[on])

    for k in (1, 3, 6, 12):
        r = pd.Series(c).pct_change(k).to_numpy()
        for q in (0.01, 0.05):
            thr = np.nanquantile(np.abs(r), 1 - q)
            add(f"revert_r{k}_q{q}", np.abs(r) > thr, -np.sign(r))
            add(f"momentum_r{k}_q{q}", np.abs(r) > thr, np.sign(r))
    for n in (12, 48, 288):
        mx = pd.Series(hi).rolling(n).max().shift(1).to_numpy()
        mn = pd.Series(lo).rolling(n).min().shift(1).to_numpy()
        add(f"breakout_{n}", c > mx, np.ones_like(c))
        add(f"breakdown_{n}", c < mn, -np.ones_like(c))
    ma = pd.Series(c).rolling(20).mean().to_numpy()
    sd = pd.Series(c).rolling(20).std().to_numpy()
    add("boll_short", c > ma + 2 * sd, -np.ones_like(c))
    add("boll_long", c < ma - 2 * sd, np.ones_like(c))
    lv = np.log1p(pd.Series(vol))
    vz = (lv - lv.rolling(288, min_periods=288).mean()) / lv.rolling(288, min_periods=288).std()
    vz = vz.to_numpy()
    add("volspike_with", vz > 3, np.sign(lr))
    add("volspike_against", vz > 3, -np.sign(lr))
    hr = o.index.hour.to_numpy() + o.index.minute.to_numpy() / 60.0
    for a, b, tag in ((13.5, 15.0, "us_open"), (18.0, 19.5, "fix")):
        m = (hr >= a) & (hr < b)
        for side, nm in ((1, "long"), (-1, "short")):
            add(f"clock_{tag}_{nm}", m & (np.roll(m, 1) == False), np.full_like(c, side, dtype=float))  # noqa: E712
    return sig, av


def _chunks(n, size=4000):
    for b in range(0, n, size):
        yield b, min(n, b + size)


def evaluate(o, idx, side, av, tp, sl, hold, cost):
    op, hi, lo, cl = (o[k].to_numpy() for k in ("open", "high", "low", "close"))
    off = np.arange(hold)
    pnl, k_exit, t_idx, ent_i, risk_px, sgn = [], [], [], [], [], []
    for b0, b1 in _chunks(len(idx)):
        e = idx[b0:b1] + 1
        s = side[b0:b1].astype(float)
        ok = e + hold <= len(o)
        e, s = e[ok], s[ok]
        if len(e) == 0:
            continue
        a = av[idx[b0:b1]][ok]
        entry = op[e] + s * TICK * cost["entry"]
        tpp = entry + s * tp * a
        slp = entry - s * sl * a
        rows = e[:, None] + off[None, :]
        hs, ls = hi[rows], lo[rows]
        pos = s > 0
        hit_tp = np.where(pos[:, None], hs >= tpp[:, None], ls <= tpp[:, None])
        hit_sl = np.where(pos[:, None], ls <= slp[:, None], hs >= slp[:, None])
        ftp = np.where(hit_tp.any(1), hit_tp.argmax(1), hold)
        fsl = np.where(hit_sl.any(1), hit_sl.argmax(1), hold)
        tp_win = ftp <= fsl
        timedout = (ftp == hold) & (fsl == hold)
        exit_p = np.where(tp_win, tpp - s * TICK * cost["tp"], slp + s * TICK * cost["sl"])
        exit_p = np.where(timedout, cl[np.minimum(e + hold - 1, len(cl) - 1)] - s * TICK * cost["sl"], exit_p)
        pnl.append(s * (exit_p - entry) - 2 * FEE)
        k_exit.append(np.where(tp_win, ftp, np.where(timedout, hold - 1, fsl)) + e)
        t_idx.append(idx[b0:b1][ok])
        ent_i.append(e)
        risk_px.append(sl * a)
        sgn.append(s)
    if not pnl:
        return None
    return pd.DataFrame({"i": np.concatenate(ent_i), "pnl": np.concatenate(pnl),
                         "k_exit": np.concatenate(k_exit), "risk_px": np.concatenate(risk_px),
                         "side": np.concatenate(sgn)}).assign(
        time=lambda d: o.index[d["i"].to_numpy()])


def one_position(tr, o, risk=0.01):
    tr = tr.sort_values("time")
    busy, rows = -1, []
    for i, pnl, k, rp, t in zip(tr["i"], tr["pnl"], tr["k_exit"], tr["risk_px"], tr["time"]):
        if i <= busy:
            continue
        busy = int(k)
        rows.append((t, risk * pnl / rp))
    return pd.DataFrame(rows, columns=["time", "ret"])


def summarize(tr, o, risk=0.01):
    if tr is None or len(tr) < 30:
        return None
    rt = one_position(tr, o, risk)
    if rt.empty:
        return None
    rt = rt.set_index("time")
    daily = np.log1p(rt["ret"]).groupby(rt.index.normalize()).sum()
    bd = pd.bdate_range(daily.index.min(), daily.index.max(), tz="UTC")
    daily = daily.reindex(bd, fill_value=0.0)
    w, l = tr["pnl"][tr["pnl"] > 0], tr["pnl"][tr["pnl"] <= 0]
    return {
        "n": int(len(rt)), "win": round(float(len(w) / len(tr)), 3),
        "payoff": round(float(w.mean() / -l.mean()), 2) if len(w) and len(l) else None,
        "exp": round(float(tr["pnl"].mean() * 1000), 2),
        "sharpe": round(float(daily.mean() / daily.std() * np.sqrt(252)), 2) if daily.std() > 0 else 0.0,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default=os.path.expanduser("~/trading_data/kline/sil_1m.csv"))
    ap.add_argument("--bar", type=int, default=5)
    ap.add_argument("--split", default="2022-07-01")
    ap.add_argument("--top", type=int, default=25)
    a = ap.parse_args()
    o = load_bars(a.csv, a.bar)
    sig, av = build_signals(o)
    print(f"bars={len(o):,} signals={len(sig)}", flush=True)
    split = pd.Timestamp(a.split, tz="UTC")
    costs = {"taker": {"entry": 1, "tp": 0, "sl": 1}, "maker": {"entry": 0, "tp": 0, "sl": 1}}
    rows = []
    for name, (idx, side) in sig.items():
        for tp, sl in GEOMS:
            for hold in HOLDS:
                for cname, cost in costs.items():
                    tr = evaluate(o, idx, side.astype(float), av, tp, sl, hold, cost)
                    if tr is None:
                        continue
                    ins = tr[tr["time"] < split]
                    oos = tr[tr["time"] >= split]
                    si, so = summarize(ins, o), summarize(oos, o)
                    row = dict(sig=name, tp=tp, sl=sl, hold=hold, cost=cname,
                               is_n=si and si["n"], is_win=si and si["win"], is_exp=si and si["exp"],
                               is_sharpe=si and si["sharpe"],
                               oos_n=so and so["n"], oos_win=so and so["win"],
                               oos_payoff=so and so["payoff"], oos_exp=so and so["exp"],
                               oos_sharpe=so and so["sharpe"])
                    for y in range(2020, 2027):
                        ty = tr[tr["time"].dt.year == y]
                        row[f"n_{y}"] = len(ty)
                        row[f"exp_{y}"] = round(float(ty["pnl"].mean() * 1000), 2) if len(ty) >= 20 else None
                    rows.append(row)
    df = pd.DataFrame(rows)
    df.to_csv(os.path.expanduser("~/trading_data/research/edge_scan.csv"), index=False)
    print(f"\n=== rules positive in BOTH windows (sorted by OOS expectancy), {len(df)} configs scanned ===")
    good = df[(df["is_exp"] > 0) & (df["oos_exp"] > 0)].sort_values("oos_exp", ascending=False)
    print(f"positive in both: {len(good)}")
    print(good.head(a.top).to_string(index=False))
    print("\n=== top 15 by in-sample only (what naive selection would pick) ===")
    print(df.sort_values("is_exp", ascending=False).head(15).to_string(index=False))
    print("\n=== best OOS regardless of IS ===")
    print(df.sort_values("oos_exp", ascending=False).head(15).to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
