#!/usr/bin/env python3
"""Daily cross-asset panel: do external variables and a sequence model beat simple
hand features, now that costs no longer bite at the daily horizon?

Two input styles on the SAME days, labels, purged refit, cost model and vol-targeted
backtest:

  lgb : hand features for the target asset (multi-horizon vol-scaled returns, vol ratio,
        cross-sectional ranks, factor-asset returns)
  seq : a window of the whole panel z = r/sigma (all assets) into a small Conv1D with an
        asset embedding -- the model discovers its own cross-asset features

Target: the asset's own forward --horizon-day return scaled by its current vol.
Positions are vol-targeted per asset, portfolio-scaled to --target-vol, per-asset costs.
"""
import argparse
import json
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ml_panel_walkforward import COST_BPS, load_rolls, stats  # noqa: E402
from tf_edge_scaling import load_ohlc  # noqa: E402

FACTORS = ("ESmain", "GCmain", "ZNmain", "CLmain", "SILmain")
LB = (1, 2, 5, 10, 20, 60)


def load_panel(dirpath, start, min_assets=12):
    rolls_dir = os.path.join(dirpath, "rolls")
    files = sorted(x for x in os.listdir(dirpath) if x.endswith(".csv"))
    cols = {}
    for f in files:
        s = f[:-4]
        df = load_ohlc(os.path.join(dirpath, f), load_rolls(rolls_dir, s))
        r = np.log(df["close"]).diff()
        r[(r.index + pd.Timedelta(hours=8)).normalize().isin(list(load_rolls(rolls_dir, s)))] = 0.0
        r[r.abs() > 0.12] = 0.0
        r.index = (r.index + pd.Timedelta(hours=8)).normalize()
        r = r[~r.index.duplicated()]
        cols[s] = r[r.index >= pd.Timestamp(start, tz="UTC")]
    R = pd.DataFrame(cols).sort_index()
    R = R[R.notna().sum(axis=1) >= min_assets]
    S = R.ewm(span=60, min_periods=20).std()
    return R, S


def build(R, S, horizon, window):
    Z = (R / S)
    cum = R.fillna(0.0).cumsum()
    zz = Z.fillna(0.0).to_numpy(dtype=np.float32)
    ss = S.to_numpy()
    cc = cum.to_numpy()
    syms = list(R.columns)
    xs = {k: (Z.rolling(k).sum() / np.sqrt(k)).rank(axis=1, pct=True) for k in (20, 60)}
    xsf = (Z / S.index.to_series().index.size) * 0 + 0  # placeholder
    rows, seqs, ys, meta, scals, xf = [], [], [], [], [], []
    feat_cols = None
    n = len(R)
    for j, s in enumerate(syms):
        f = pd.DataFrame(index=R.index)
        for k in LB:
            f[f"r{k}"] = (Z[s] * np.sqrt(k)).rolling(k).sum() / np.sqrt(k)
            f[f"mx{k}"] = (R[s] * np.sqrt(k)).rolling(k).sum() / np.sqrt(k)
        f["volratio"] = S[s] / S[s].rolling(120, min_periods=40).mean()
        f["vol_lvl"] = S[s] * 100
        f["xs_r20"] = xs[20][s]
        f["xs_r60"] = xs[60][s]
        for s2 in FACTORS:
            if s2 in R:
                f[f"f_{s2[:-4]}_1"] = Z[s2]
                f[f"f_{s2[:-4]}_5"] = Z[s2].rolling(5).sum() / np.sqrt(5)
        c = pd.Series(cc[:, j], index=R.index)
        f["y"] = ((c.shift(-horizon) - c) / (S[s] * np.sqrt(horizon))).clip(-5, 5)
        f["r_next"] = R[s].shift(-1)
        f["sig"] = S[s]
        f["asset"] = j
        f["avail"] = R[s].notna()
        rows.append(f)
        if feat_cols is None:
            feat_cols = [c for c in f.columns if c not in ("y", "r_next", "sig", "avail")]
        fv = f[feat_cols].to_numpy(dtype=np.float32)
        yy = f["y"].to_numpy()
        avail = f["avail"].to_numpy()
        for t in range(window - 1, n - horizon):
            if not np.isfinite(yy[t]) or not avail[t]:
                continue
            w = zz[t - window + 1:t + 1, :]
            if not np.isfinite(w).all():
                continue
            seqs.append(w.T)
            ys.append(yy[t])
            meta.append((R.index[t], j, float(ss[t, j])))
            scals.append([f["volratio"].iat[t], f["vol_lvl"].iat[t],
                          f["xs_r20"].iat[t], f["xs_r60"].iat[t]])
            xf.append(fv[t])
    P = pd.concat(rows)
    X = np.stack(seqs).astype(np.float32)
    Y = np.array(ys, dtype=np.float32)
    M = pd.DataFrame(meta, columns=["time", "asset", "sig"])
    SC = np.nan_to_num(np.array(scals, dtype=np.float32))
    XF = np.nan_to_num(np.array(xf, dtype=np.float32))
    return dict(P=P, X=X, Y=Y, M=M, SC=SC, XF=XF, FEAT=feat_cols, syms=syms, R=R, S=S)


def positions_from_pred(pred, M, R, target_vol, scale, cost_scale=1.0, xs_demean=False):
    if xs_demean:
        tmp = pd.DataFrame({"time": M["time"].to_numpy(), "p": pred})
        pred = (tmp["p"] - tmp.groupby("time")["p"].transform("mean")).to_numpy()
    w = np.clip(pred / scale, -1, 1)
    inst_vol = M["sig"].to_numpy() * np.sqrt(252)
    w = w * np.clip(target_vol / inst_vol, 0, 10)
    df = pd.DataFrame({"time": M["time"].to_numpy(), "asset": M["asset"].to_numpy(), "w": w})
    ret = np.nan_to_num(R.to_numpy(), nan=0.0)
    idx = {t: i for i, t in enumerate(R.index)}
    cb = np.array([COST_BPS.get(s, 3.0) * cost_scale for s in R.columns])
    gross = np.zeros(len(R.index))
    cost = np.zeros(len(R.index))
    prev = np.zeros(len(R.columns))
    for t, g in df.groupby("time"):
        i = idx[t]
        cur = np.zeros(len(R.columns))
        cur[g["asset"].to_numpy()] = g["w"].to_numpy()
        cost[i] = float((np.abs(cur - prev) * cb * 1e-4).sum())
        if i + 1 < len(R.index):
            gross[i + 1] = float((cur * ret[i + 1]).sum())
        prev = cur
    pnl = pd.Series(gross - cost, index=R.index)
    return pnl * (target_vol / np.sqrt(252)) / (pnl.std() or 1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=os.path.expanduser("~/trading_data/kline/1d"))
    ap.add_argument("--horizon", type=int, default=5)
    ap.add_argument("--window", type=int, default=60)
    ap.add_argument("--start", default="2018-01-01")
    ap.add_argument("--min-assets", type=int, default=12)
    ap.add_argument("--retrain-months", type=int, default=6)
    ap.add_argument("--model", default="lgb,seq")
    ap.add_argument("--epochs", type=int, default=25)
    ap.add_argument("--threads", type=int, default=12)
    ap.add_argument("--target-vol", type=float, default=0.10)
    ap.add_argument("--scale", type=float, default=0.3)
    ap.add_argument("--cost-scale", type=float, default=1.0)
    ap.add_argument("--no-factors", action="store_true", help="ablation: drop external-variable features")
    ap.add_argument("--tag", default="")
    ap.add_argument("--xs-demean", action="store_true", help="long-short: remove the cross-sectional mean prediction each day")
    ap.add_argument("--rounds", type=int, default=300)
    ap.add_argument("--out", default=None)
    ap.add_argument("--max-train", type=int, default=0, help="cap seq training rows per refit (0=all)")
    ap.add_argument("--batch", type=int, default=2048)
    a = ap.parse_args()
    import torch
    import torch.nn as nn
    import lightgbm as lgb

    torch.set_num_threads(a.threads)
    R, S = load_panel(a.dir, a.start, a.min_assets)
    D = build(R, S, a.horizon, a.window)
    P, X, Y, M = D["P"], D["X"], D["Y"], D["M"]
    scal = D["SC"]
    times = M["time"].dt.tz_localize(None).to_numpy()
    print(f"days={len(R)} assets={len(R.columns)} samples={len(X):,} "
          f"{R.index[0].date()}..{R.index[-1].date()}", flush=True)

    feat_cols = [c for c in D["FEAT"] if not (a.no_factors and c.startswith("f_"))]
    lgb_x = D["XF"][:, [D["FEAT"].index(c) for c in feat_cols]]
    asset_id = M["asset"].to_numpy()
    scal_cols = ["volratio", "vol_lvl", "xs_r20", "xs_r60"]
    t0 = pd.Timestamp(a.start)
    edges = list(pd.date_range(t0, (R.index.max() + pd.offsets.MonthBegin(1)).tz_localize(None), freq=f"{a.retrain_months}MS"))

    class Net(nn.Module):
        def __init__(self, n_assets, nfeat):
            super().__init__()
            self.emb = nn.Embedding(n_assets, 8)
            self.c1 = nn.Conv1d(n_assets, 32, 3, padding=1)
            self.c2 = nn.Conv1d(32, 32, 5, padding=4, dilation=2)
            self.head = nn.Sequential(nn.Linear(64 + 8 + nfeat, 64), nn.ReLU(),
                                      nn.Dropout(0.2), nn.Linear(64, 1))

        def forward(self, x, aid, s):
            h = torch.relu(self.c1(x))
            h = torch.relu(self.c2(h))
            h = torch.cat([h.mean(-1), h.amax(-1)], 1)
            return self.head(torch.cat([h, self.emb(aid), s], 1)).squeeze(1)

    Xt, Yt = torch.from_numpy(X), torch.from_numpy(Y)
    At, St = torch.from_numpy(asset_id), torch.from_numpy(scal)
    for kind in a.model.split(","):
        p_out = np.full(len(X), np.nan)
        for lo_, hi_ in zip(edges[:-1], edges[1:]):
            tr = times < np.datetime64(lo_ - pd.Timedelta(days=a.horizon + 2))
            te = (times >= np.datetime64(lo_)) & (times < np.datetime64(hi_))
            if te.sum() == 0:
                continue
            if tr.sum() < 3000:
                print(f"    skip {lo_.date()}: train {int(tr.sum())} < 3000", flush=True)
                continue
            if kind == "lgb":
                m = lgb.train(dict(objective="huber", alpha=1.5, learning_rate=0.03, num_leaves=31,
                                   min_data_in_leaf=500, feature_fraction=0.7, bagging_fraction=0.7,
                                   bagging_freq=1, lambda_l2=10.0, verbose=-1, num_threads=a.threads),
                              lgb.Dataset(lgb_x[tr], Y[tr], feature_name=list(feat_cols),
                                          categorical_feature=["asset"] if "asset" in feat_cols else "auto"),
                              a.rounds)
                p_out[te] = m.predict(lgb_x[te])
            else:
                rng = np.random.RandomState(0)
                ti = np.where(tr)[0]
                rng.shuffle(ti)
                if a.max_train and len(ti) > a.max_train:
                    ti = ti[:a.max_train]
                vs = max(1, int(len(ti) * 0.15))
                va, trn = ti[:vs], ti[vs:]
                net = Net(len(R.columns), len(scal_cols))
                opt = torch.optim.Adam(net.parameters(), lr=1e-3, weight_decay=1e-5)
                lf = nn.SmoothL1Loss(beta=1.0)
                best, wait, bs = 1e9, 0, None
                for ep in range(a.epochs):
                    net.train()
                    perm = rng.permutation(trn)
                    for b0 in range(0, len(perm), a.batch):
                        b = perm[b0:b0 + a.batch]
                        opt.zero_grad()
                        loss = lf(net(Xt[b], At[b], St[b]), Yt[b])
                        loss.backward()
                        opt.step()
                    net.eval()
                    with torch.no_grad():
                        vl = float(lf(net(Xt[va], At[va], St[va]), Yt[va]))
                    if vl < best - 1e-5:
                        best, wait, bs = vl, 0, {k: v.clone() for k, v in net.state_dict().items()}
                    else:
                        wait += 1
                        if wait >= 5:
                            break
                net.load_state_dict(bs)
                net.eval()
                ti2 = np.where(te)[0]
                with torch.no_grad():
                    p_out[ti2] = net(Xt[ti2], At[ti2], St[ti2]).numpy()
        m_ = ~np.isnan(p_out)
        ic = float(pd.Series(p_out[m_]).corr(pd.Series(Y[m_])))
        print(f"[{kind}{a.tag}] OOS n={int(m_.sum()):,} IC={ic:+.4f} mean_pred={p_out[m_].mean():+.3f}", flush=True)
        MM = M[m_].reset_index(drop=True)
        pnl = positions_from_pred(p_out[m_], MM, R, a.target_vol, a.scale, a.cost_scale, a.xs_demean)
        print(f"[{kind}{a.tag}] PORTFOLIO {json.dumps(stats(pnl))}", flush=True)
        yearly = pnl.groupby(pnl.index.year).apply(lambda d: round(float(np.exp(d.sum()) - 1), 3))
        print(f"[{kind}{a.tag}] yearly {yearly.to_dict()}", flush=True)
        if a.out:
            np.save(f"{a.out}.{kind}.npy", p_out)
            np.save(f"{a.out}.meta.npy", np.column_stack([times.astype("datetime64[D]").astype(str),
                                                          M["asset"].to_numpy()]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
