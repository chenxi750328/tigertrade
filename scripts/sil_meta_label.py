#!/usr/bin/env python3
"""SIL triple-barrier + meta-labeling walk-forward.

Primary rules (channel breakout, Bollinger reversion, EMA cross) propose a side at
the close of a 5-minute bar. Entry is the next bar's open. Each trade has a take-profit
at tp*ATR, a stop at sl*ATR and a time limit of --hold bars (both barriers hit in the
same bar counts as the stop). A LightGBM classifier, retrained quarterly on an expanding
window with a --hold embargo, predicts whether the trade will be profitable after costs;
only trades with p > threshold are taken, one position at a time. Sizing risks --risk
of equity per trade at the stop distance.
"""
import argparse
import json
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ml_intraday_walkforward import features, load_bars  # noqa: E402

TICK = 0.005
FEE = 2.5 / 1000  # USD per contract per side, in price units (1000 oz)


def primary_signals(o, f):
    c = o["close"]
    sig = pd.DataFrame(index=o.index)
    hi48 = o["high"].rolling(48).max().shift(1)
    lo48 = o["low"].rolling(48).min().shift(1)
    sig["brk"] = np.where(c > hi48, 1, np.where(c < lo48, -1, 0))
    ma, sd = c.rolling(20).mean(), c.rolling(20).std()
    sig["boll"] = np.where(c < ma - 2 * sd, 1, np.where(c > ma + 2 * sd, -1, 0))
    e1, e2 = c.ewm(span=12).mean(), c.ewm(span=48).mean()
    cross = np.sign(e1 - e2)
    sig["ema"] = np.where(cross != cross.shift(1), cross, 0)
    return sig


def atr(o, n=14):
    pc = o["close"].shift(1)
    tr = pd.concat([o["high"] - o["low"], (o["high"] - pc).abs(), (o["low"] - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(span=n, min_periods=n).mean()


def label_events(o, events, a, tp, sl, hold):
    """events: DataFrame(index=time, side, stype). Returns per-event outcome columns."""
    op, hi, lo, cl = (o[k].to_numpy() for k in ("open", "high", "low", "close"))
    pos = o.index.get_indexer(events.index)
    av = a.to_numpy()
    out = np.full((len(events), 5), np.nan)
    n = len(o)
    for j, (i, side) in enumerate(zip(pos, events["side"].to_numpy())):
        e = i + 1
        if e + hold >= n or not np.isfinite(av[i]):
            continue
        entry = op[e] + side * TICK
        tpp = entry + side * tp * av[i]
        slp = entry - side * sl * av[i]
        exit_p, k_exit, kind = cl[e + hold - 1], e + hold - 1, 0
        for k in range(e, e + hold):
            hit_sl = lo[k] <= slp if side > 0 else hi[k] >= slp
            hit_tp = hi[k] >= tpp if side > 0 else lo[k] <= tpp
            if hit_sl:
                exit_p, k_exit, kind = slp - side * TICK, k, -1
                break
            if hit_tp:
                exit_p, k_exit, kind = tpp, k, 1
                break
        if kind == 0:
            exit_p -= side * TICK
        pnl = side * (exit_p - entry) - 2 * FEE
        out[j] = (pnl, entry, sl * av[i], k_exit, kind)
    r = pd.DataFrame(out, index=events.index, columns=["pnl", "entry", "risk_px", "k_exit", "kind"])
    r["i_entry"] = pos + 1
    return r


def simulate(trades, risk, n_index):
    """One position at a time, compounding equity; trades sorted by entry."""
    eq, busy_until, rows = 1.0, -1, []
    for t, r in trades.iterrows():
        if r["i_entry"] <= busy_until:
            continue
        ret = risk * r["pnl"] / r["risk_px"]
        eq *= 1 + ret
        busy_until = r["k_exit"]
        rows.append((n_index[int(r["k_exit"])], ret, r["pnl"]))
    return pd.DataFrame(rows, columns=["time", "ret", "pnl"])


def report(tr, label):
    if tr.empty:
        print(f"{label}: no trades")
        return {}
    tr = tr.set_index("time")
    daily = np.log1p(tr["ret"]).groupby(tr.index.normalize()).sum()
    bdays = pd.bdate_range(daily.index.min(), daily.index.max(), tz="UTC")
    daily = daily.reindex(bdays, fill_value=0.0)
    eq = np.exp(daily.cumsum())
    monthly = np.exp(daily.groupby(daily.index.tz_localize(None).to_period("M")).sum()) - 1
    wins, losses = tr["pnl"][tr["pnl"] > 0], tr["pnl"][tr["pnl"] <= 0]
    st = {
        "trades": int(len(tr)),
        "win": round(float(len(wins) / len(tr)), 3),
        "payoff": round(float(wins.mean() / -losses.mean()), 2) if len(losses) and len(wins) else None,
        "sharpe": round(float(daily.mean() / daily.std() * np.sqrt(252)), 2) if daily.std() > 0 else 0,
        "month_mean": round(float(monthly.mean()), 4),
        "month_win": round(float((monthly > 0).mean()), 3),
        "max_dd": round(float((eq / eq.cummax() - 1).min()), 4),
        "total": round(float(eq.iloc[-1] - 1), 3),
    }
    st["exp_usd_per_trade"] = round(float(tr["pnl"].mean() * 1000), 2)
    print(f"{label}: {json.dumps(st)}", flush=True)
    return st


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default=os.path.expanduser("~/trading_data/kline/sil_1m.csv"))
    ap.add_argument("--bar", type=int, default=5)
    ap.add_argument("--tp", type=float, default=2.0)
    ap.add_argument("--sl", type=float, default=1.0)
    ap.add_argument("--hold", type=int, default=48)
    ap.add_argument("--start", default="2022-01-01")
    ap.add_argument("--risk", type=float, default=0.01)
    ap.add_argument("--rounds", type=int, default=300)
    ap.add_argument("--threads", type=int, default=12)
    ap.add_argument("--thresholds", default="0.5,0.55,0.6,0.65")
    ap.add_argument("--quantiles", default="0.5,0.7,0.8,0.9,0.95")
    ap.add_argument("--out", default=None)
    ap.add_argument("--load-preds", default=None)
    ap.add_argument("--force-side", type=int, default=0, help="0=rule side, +1 always long, -1 always short")
    ap.add_argument("--threads-lgb", type=int, default=None)
    a = ap.parse_args()
    import lightgbm as lgb

    o = load_bars(a.csv, a.bar)
    bpd = 24 * 60 // a.bar
    f, lr, sig, cum = features(o, bpd)
    prim = primary_signals(o, f)
    av = atr(o)
    f["atr_rel"] = av / o["close"]
    ev = []
    for k, name in enumerate(prim.columns):
        s = prim[name]
        e = pd.DataFrame({"side": s[s != 0]})
        e["stype"] = k
        ev.append(e)
    events = pd.concat(ev).sort_index()
    events = events[~events.index.duplicated(keep="first")]
    if a.force_side:
        events = events.copy()
        events["side"] = a.force_side
    lab = label_events(o, events, av, a.tp, a.sl, a.hold)
    X = f.reindex(events.index)
    X["side"] = events["side"].to_numpy()
    X["stype"] = events["stype"].to_numpy()
    for c in [c for c in X.columns if c.startswith("r") and c[1:].isdigit()] + ["r_day", "bar_body", "dma"]:
        if c in X:
            X[c + "_s"] = X[c] * X["side"]
    data = pd.concat([X, lab], axis=1).dropna(subset=["pnl", "r288", "vol_lvl"])
    data["y"] = (data["pnl"] > 0).astype(int)
    feat = [c for c in X.columns]
    if a.threads_lgb:
        a.threads = a.threads_lgb
    print(f"bars={len(o):,} events={len(data):,} base win={data['y'].mean():.3f} "
          f"by type={data.groupby('stype')['y'].mean().round(3).to_dict()}", flush=True)

    t0 = pd.Timestamp(a.start, tz="UTC")
    edges = list(pd.date_range(t0, data.index.max() + pd.offsets.MonthBegin(1), freq="3MS", tz="UTC"))
    params = dict(objective="binary", learning_rate=0.03, num_leaves=15, min_data_in_leaf=300,
                  feature_fraction=0.7, bagging_fraction=0.7, bagging_freq=1, lambda_l2=10.0,
                  verbose=-1, num_threads=a.threads)
    preds = []
    if a.load_preds:
        P = pd.read_pickle(a.load_preds)
        report_blocks(P, prim, o, a)
        return 0
    emb = pd.Timedelta(minutes=a.bar * (a.hold + 2))
    for lo_, hi_ in zip(edges[:-1], edges[1:]):
        tr = data[data.index < lo_ - emb]
        te = data[(data.index >= lo_) & (data.index < hi_)]
        if te.empty:
            continue
        m = lgb.train(params, lgb.Dataset(tr[feat], tr["y"], categorical_feature=["stype"]), a.rounds)
        p = te.copy()
        p["p"] = m.predict(te[feat])
        preds.append(p)
    P = pd.concat(preds)
    from sklearn.metrics import roc_auc_score
    print(f"OOS AUC={roc_auc_score(P['y'], P['p']):.4f} n={len(P):,}")
    by_year = P.groupby(P.index.year).apply(lambda g: round(roc_auc_score(g['y'], g['p']), 4))
    print("AUC by year:", by_year.to_dict())
    if a.out:
        P.to_pickle(a.out)

    report_blocks(P, prim, o, a)
    return 0


def report_blocks(P, prim, o, a):
    report(simulate(P, a.risk, o.index), "ALL primary (no filter)")
    for k in range(prim.shape[1]):
        report(simulate(P[P["stype"] == k], a.risk, o.index), f"primary {prim.columns[k]} only")
    for th in [float(x) for x in a.thresholds.split(",")]:
        report(simulate(P[P["p"] > th], a.risk, o.index), f"meta p>{th}")
    print("--- quantile selection (p>=q keeps the top 1-q fraction) ---")
    for q in [float(x) for x in a.quantiles.split(",")]:
        sub = P[P["p"] >= P["p"].quantile(q)]
        d = report(simulate(sub, a.risk, o.index), f"meta top {int((1-q)*100)}% (q={q})")
        if d:
            print(f"    expectancy {sub['pnl'].mean():+.2f} USD/trade, win {d['win']}, payoff {d['payoff']}")
    print("--- reverse (fade the worst quantile) ---")
    for q in [0.2, 0.3]:
        sub = P[P["p"] <= P["p"].quantile(q)].copy()
        sub["pnl"] = -sub["pnl"]
        d = report(simulate(sub, a.risk, o.index), f"fade bottom {int(q*100)}% (q={q})")
        if d:
            print(f"    expectancy {sub['pnl'].mean():+.2f} USD/trade, win {d['win']}, payoff {d['payoff']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
