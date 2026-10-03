#!/usr/bin/env python3
"""A/B/C comparison: can the model discover its own features, and how does that
compare with traditional hand-computed features?

Same events, same triple-barrier labels, same purged quarterly refit, same cost model
and one-position simulation for all three input styles:

  A  raw normalised price window (levels vs current close + volume z) -> Conv1D
  B  stationary window (vol-scaled returns + body/range + volume z)   -> Conv1D
  C  traditional feature vector (r1..r288, pos, vol, clock, ...)      -> LightGBM

The only thing that changes is what the model is allowed to see.
"""
import argparse
import json
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ml_intraday_walkforward import features, load_bars  # noqa: E402
from sil_meta_label import (TICK, FEE, atr, label_events, primary_signals,  # noqa: E402
                            simulate, report)


def edge_events(prim):
    """Keep only the bar where a rule turns on (state change), not every bar in state."""
    ev = []
    for k, name in enumerate(prim.columns):
        s = prim[name]
        on = (s != 0) & (s != s.shift(1))
        e = pd.DataFrame({"side": s[on]})
        e["stype"] = k
        ev.append(e)
    e = pd.concat(ev).sort_index()
    return e[~e.index.duplicated(keep="first")]


def channel_stack(o, f, kind):
    c = o["close"]
    lv = np.log1p(o["volume"])
    vz = ((lv - lv.rolling(288, min_periods=48).mean()) / lv.rolling(288, min_periods=48).std())
    sig = f["vol_lvl"].to_numpy() * 0 + 1  # placeholder, filled below
    if kind == "A":
        ref = np.log(c)
        ch = [np.log(o["close"]) - ref, np.log(o["high"]) - ref, np.log(o["low"]) - ref,
              np.log(o["open"]) - ref, vz]
    else:
        lr = np.log(c).diff()
        s = lr.ewm(span=288, min_periods=288).std()
        ch = [lr / s, np.log(o["close"] / o["open"]) / s, np.log(o["high"] / o["low"]) / s, vz]
    X = np.stack([np.nan_to_num(x.to_numpy(), nan=0.0, posinf=0.0, neginf=0.0) for x in ch])
    return X.astype(np.float32)


def make_windows(X, idx, W):
    T = X.shape[1]
    out = np.zeros((len(idx), X.shape[0], W), dtype=np.float32)
    for j, i in enumerate(idx):
        lo = max(0, i - W + 1)
        out[j, :, W - (i - lo + 1):] = X[:, lo:i + 1]
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default=os.path.expanduser("~/trading_data/kline/sil_1m.csv"))
    ap.add_argument("--bar", type=int, default=5)
    ap.add_argument("--window", type=int, default=48)
    ap.add_argument("--tp", type=float, default=2.0)
    ap.add_argument("--sl", type=float, default=1.0)
    ap.add_argument("--hold", type=int, default=48)
    ap.add_argument("--start", default="2022-01-01")
    ap.add_argument("--risk", type=float, default=0.01)
    ap.add_argument("--epochs", type=int, default=12)
    ap.add_argument("--rounds", type=int, default=300)
    ap.add_argument("--threads", type=int, default=12)
    ap.add_argument("--kinds", default="A,B,C")
    ap.add_argument("--thresholds", default="0.0,0.55,0.6,0.65")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    import torch
    import torch.nn as nn
    import lightgbm as lgb

    torch.set_num_threads(a.threads)
    o = load_bars(a.csv, a.bar)
    bpd = 24 * 60 // a.bar
    f, lr, sig, cum = features(o, bpd)
    av = atr(o)
    prim = primary_signals(o, f)
    events = edge_events(prim)
    lab = label_events(o, events, av, a.tp, a.sl, a.hold)
    ok = lab["pnl"].notna() & f["r288"].reindex(events.index).notna() & f["vol_lvl"].reindex(events.index).notna()
    events, lab = events[ok], lab[ok]
    y = (lab["pnl"] > 0).astype(int)
    pos = o.index.get_indexer(events.index)
    print(f"bars={len(o):,} events={len(events):,} win={y.mean():.3f} by type={y.groupby(events['stype']).mean().round(3).to_dict()}", flush=True)

    scal = pd.DataFrame(index=events.index)
    scal["side"] = events["side"].to_numpy()
    scal["stype"] = events["stype"].to_numpy()
    scal["atr_rel"] = (av.reindex(events.index) / o["close"].reindex(events.index)).to_numpy()
    scal["tod"] = (events.index.hour * 60 + events.index.minute) / 1440.0
    scal["dow"] = events.index.dayofweek / 4.0
    scal_np = scal.to_numpy(dtype=np.float32)

    trad = f.reindex(events.index).copy()
    trad["side"] = events["side"].to_numpy()
    trad["stype"] = events["stype"].to_numpy()
    trad["atr_rel"] = scal["atr_rel"]
    trad["tod"] = scal["tod"]
    trad["dow"] = scal["dow"]
    for c in [c for c in trad.columns if c.startswith("r") and c[1:].isdigit()]:
        trad[c + "_s"] = trad[c] * trad["side"]

    edges = list(pd.date_range(pd.Timestamp(a.start, tz="UTC"),
                               events.index.max() + pd.offsets.MonthBegin(1), freq="3MS", tz="UTC"))
    emb = pd.Timedelta(minutes=a.bar * (a.hold + 2))
    results = {}

    class Net(nn.Module):
        def __init__(self, cin, cscal):
            super().__init__()
            self.c1 = nn.Conv1d(cin, 32, 3, padding=1)
            self.c2 = nn.Conv1d(32, 32, 3, padding=2, dilation=2)
            self.head = nn.Sequential(nn.Linear(64 + cscal, 48), nn.ReLU(), nn.Dropout(0.2), nn.Linear(48, 1))

        def forward(self, x, s):
            h = torch.relu(self.c1(x))
            h = torch.relu(self.c2(h))
            h = torch.cat([h.mean(-1), h.amax(-1)], dim=1)
            return self.head(torch.cat([h, s], dim=1)).squeeze(1)

    kinds = a.kinds.split(",")
    for kind in kinds:
        probs = np.full(len(events), np.nan)
        for lo_, hi_ in zip(edges[:-1], edges[1:]):
            tr_m = np.asarray(events.index < lo_ - emb)
            te_m = np.asarray((events.index >= lo_) & (events.index < hi_))
            if te_m.sum() == 0 or tr_m.sum() < 2000:
                continue
            if kind == "C":
                Xtr, Xte = trad[tr_m], trad[te_m]
                m = lgb.train(dict(objective="binary", learning_rate=0.03, num_leaves=15,
                                   min_data_in_leaf=300, feature_fraction=0.7, bagging_fraction=0.7,
                                   bagging_freq=1, lambda_l2=10.0, verbose=-1, num_threads=a.threads),
                              lgb.Dataset(Xtr, y[tr_m], categorical_feature=["stype"]), a.rounds)
                probs[te_m] = m.predict(Xte)
            else:
                X = channel_stack(o, f, kind)
                W = make_windows(X, pos, a.window)
                tr_i = np.where(tr_m)[0]
                split = int(len(tr_i) * 0.85)
                va_i = tr_i[split:]
                tr_i = tr_i[:split]
                net = Net(X.shape[0], scal_np.shape[1])
                opt = torch.optim.Adam(net.parameters(), lr=1e-3, weight_decay=1e-5)
                lossf = nn.BCEWithLogitsLoss()
                Xt = torch.from_numpy(W)
                St = torch.from_numpy(scal_np)
                yt = torch.from_numpy(y.to_numpy(dtype=np.float32))
                best, wait = -1.0, 0
                bs = None
                for ep in range(a.epochs):
                    net.train()
                    perm = np.random.RandomState(ep).permutation(len(tr_i))
                    for b0 in range(0, len(perm), 1024):
                        b = tr_i[perm[b0:b0 + 1024]]
                        opt.zero_grad()
                        out = net(Xt[b], St[b])
                        loss = lossf(out, yt[b])
                        loss.backward()
                        opt.step()
                    net.eval()
                    with torch.no_grad():
                        pv = torch.sigmoid(net(Xt[va_i], St[va_i])).numpy()
                    from sklearn.metrics import roc_auc_score
                    try:
                        auc = roc_auc_score(y.to_numpy()[va_i], pv)
                    except ValueError:
                        auc = 0.0
                    if auc > best + 1e-4:
                        best, wait, bs = auc, 0, {k: v.clone() for k, v in net.state_dict().items()}
                    else:
                        wait += 1
                        if wait >= 3:
                            break
                net.load_state_dict(bs)
                net.eval()
                te_i = np.where(te_m)[0]
                with torch.no_grad():
                    probs[te_i] = torch.sigmoid(net(Xt[te_i], St[te_i])).numpy()
        from sklearn.metrics import roc_auc_score
        m_ = ~np.isnan(probs)
        P = pd.DataFrame({"p": probs[m_]}, index=events.index[m_])
        P["y"] = y[m_].to_numpy()
        P["stype"] = events["stype"][m_].to_numpy()
        P = pd.concat([P, lab[["pnl", "entry", "risk_px", "k_exit", "i_entry"]][m_]], axis=1)
        auc = roc_auc_score(P["y"], P["p"])
        print(f"[{kind}] OOS AUC={auc:.4f} n={len(P):,}", flush=True)
        results[kind] = {"auc": round(float(auc), 4)}
        for th in [float(x) for x in a.thresholds.split(",")]:
            tag = "all" if th == 0 else f"p>{th}"
            r = simulate(P[P["p"] > th], a.risk, o.index)
            results[kind][tag] = report(r, f"[{kind}] {tag}")
        if a.out:
            P.to_pickle(f"{a.out}.{kind}.pkl")
    print("\nSUMMARY", json.dumps(results, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
