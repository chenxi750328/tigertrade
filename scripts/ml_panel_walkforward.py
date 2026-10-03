#!/usr/bin/env python3
"""Multi-asset hourly panel: stationary features + LightGBM, walk-forward OOS backtest.

Pools all instruments in --dir (Tiger XXmain 60m CSVs from fetch_kline_history.py),
predicts the vol-normalised forward return over --horizon hours, retrains every
--retrain-months on an expanding window (with a horizon-sized embargo), and turns
predictions into vol-targeted positions with per-side costs.
"""
import argparse
import json
import os
import sys

import numpy as np
import pandas as pd

LOOKBACKS = (1, 2, 4, 8, 24, 72, 120, 240, 480)
# Approximate per-side cost in bps: (1 tick slippage + $2.5 fee) / typical notional.
COST_BPS = {"ESmain": 0.5, "NQmain": 0.2, "YMmain": 0.35, "RTYmain": 0.7, "GCmain": 0.4,
            "SILmain": 1.9, "HGmain": 1.3, "PLmain": 1.2, "CLmain": 1.9, "NGmain": 3.6,
            "ZNmain": 1.6, "ZBmain": 3.0, "ZCmain": 6.7, "ZSmain": 2.9, "ZWmain": 5.5}
FACTOR_SYMS = ("ESmain", "GCmain", "ZNmain", "CLmain", "SILmain")


def load_rolls(rolls_dir, sym):
    path = os.path.join(rolls_dir, f"{sym}.csv")
    if not os.path.exists(path):
        return set()
    r = pd.read_csv(path).dropna(subset=["refer_contract_code"])
    r["time"] = pd.to_datetime(r["time"], utc=True)
    r = r.sort_values("time")
    chg = r["refer_contract_code"] != r["refer_contract_code"].shift()
    days = r.loc[chg.iloc[1:].index[chg.iloc[1:]], "time"].dt.normalize()
    out = set()
    for d in days:
        out.update({d - pd.Timedelta(days=1), d, d + pd.Timedelta(days=1)})
    return out


def load_close(path, rolls):
    df = pd.read_csv(path, usecols=["time", "close"])
    df["time"] = pd.to_datetime(df["time"], utc=True)
    s = df.drop_duplicates("time").set_index("time")["close"].sort_index()
    s = s[s > 0]
    lr = np.log(s).diff()
    bad = lr.index.normalize().isin(list(rolls)) | (lr.abs() > 0.15)
    lr[bad] = 0.0
    return lr.fillna(0.0)


def symbol_features(lr):
    sig = lr.ewm(span=240, min_periods=120).std()
    sig_s = lr.ewm(span=24, min_periods=24).std()
    cum = lr.cumsum()
    f = pd.DataFrame(index=lr.index)
    for k in LOOKBACKS:
        f[f"r{k}"] = (cum - cum.shift(k)) / (sig * np.sqrt(k))
    f["volratio"] = sig_s / sig
    f["vol_lvl"] = sig / sig.rolling(24 * 250, min_periods=24 * 60).mean()
    for n in (24, 120, 480):
        ma = cum.rolling(n).mean()
        f[f"dma{n}"] = (cum - ma) / (sig * np.sqrt(n))
        hi, lo = cum.rolling(n).max(), cum.rolling(n).min()
        f[f"pos{n}"] = (cum - lo) / (hi - lo).replace(0, np.nan)
    f["hour"] = lr.index.hour
    f["dow"] = lr.index.dayofweek
    return f, sig, cum


def build_panel(data_dir, rolls_dir, horizon, symbols=None):
    files = sorted(x for x in os.listdir(data_dir) if x.endswith(".csv"))
    syms = [x[:-4] for x in files if symbols is None or x[:-4] in symbols]
    lrs = {s: load_close(os.path.join(data_dir, s + ".csv"), load_rolls(rolls_dir, s)) for s in syms}
    idx = sorted(set().union(*[set(v.index) for v in lrs.values()]))
    idx = pd.DatetimeIndex(idx)

    feats, cums, sigs = {}, {}, {}
    for s, lr in lrs.items():
        f, sig, cum = symbol_features(lr)
        feats[s], sigs[s], cums[s] = f, sig, cum

    fac = pd.DataFrame(index=idx)
    for s in FACTOR_SYMS:
        if s in feats:
            for k in (1, 24, 120):
                fac[f"{s[:-4]}_r{k}"] = feats[s][f"r{k}"].reindex(idx).ffill(limit=3)
    xs = pd.concat({s: feats[s]["r24"].reindex(idx) for s in feats}, axis=1)
    fac["xs_mean_r24"] = xs.mean(axis=1)
    xs120 = pd.concat({s: feats[s]["r120"].reindex(idx) for s in feats}, axis=1)
    fac["xs_mean_r120"] = xs120.mean(axis=1)

    rows = []
    for i, s in enumerate(syms):
        f = feats[s].join(fac, how="left")
        f["xs_rank_r24"] = xs.rank(axis=1, pct=True)[s].reindex(f.index)
        f["xs_rank_r120"] = xs120.rank(axis=1, pct=True)[s].reindex(f.index)
        cum, sig = cums[s], sigs[s]
        fwd = cum.shift(-horizon) - cum
        f["fwd_ret"] = fwd
        f["y"] = (fwd / (sig * np.sqrt(horizon))).clip(-5, 5)
        f["sig"] = sig
        f["lr_next"] = lrs[s].shift(-1)
        f["asset"] = i
        f["sym"] = s
        rows.append(f)
    panel = pd.concat(rows).reset_index().rename(columns={"index": "time"})
    panel = panel.dropna(subset=["r480", "y", "vol_lvl"])
    return panel, syms


def walk_forward(panel, feat_cols, start, retrain_months, horizon, params, rounds):
    import lightgbm as lgb

    panel = panel.sort_values("time")
    t0 = pd.Timestamp(start, tz="UTC")
    end = panel["time"].max()
    edges = list(pd.date_range(t0, end + pd.offsets.MonthBegin(1), freq=f"{retrain_months}MS", tz="UTC"))
    preds = []
    for a, b in zip(edges[:-1], edges[1:]):
        tr = panel[panel["time"] < a - pd.Timedelta(hours=horizon + 1)]
        te = panel[(panel["time"] >= a) & (panel["time"] < b)]
        if te.empty or len(tr) < 50000:
            continue
        ds = lgb.Dataset(tr[feat_cols], tr["y"], categorical_feature=["asset"], free_raw_data=True)
        m = lgb.train(params, ds, num_boost_round=rounds)
        p = te[["time", "sym", "sig", "lr_next", "fwd_ret", "y"]].copy()
        p["pred"] = m.predict(te[feat_cols])
        preds.append(p)
        ic = np.corrcoef(p["pred"], p["y"])[0, 1]
        print(f"  {a.date()}..{b.date()} train={len(tr):,} test={len(te):,} IC={ic:+.4f}", flush=True)
    return pd.concat(preds)


def _banded(target, band):
    w = np.empty_like(target)
    cur = 0.0
    for i, t in enumerate(target):
        if abs(t - cur) > band:
            cur = t
        w[i] = cur
    return w


def backtest(preds, target_vol, cost_bps, horizon, pred_scale, smooth, deadzone=0.0, band=0.0,
             select_days=0, bars_per_day=24):
    """Hourly positions per asset; daily aggregated portfolio stats."""
    out = {}
    pnl_all = []
    hourly_ann = np.sqrt(bars_per_day * 252)
    for s, g in preds.groupby("sym"):
        g = g.sort_values("time").set_index("time")
        pr = g["pred"].where(g["pred"].abs() > deadzone, 0.0)
        raw = (pr / pred_scale).clip(-1, 1)
        if smooth > 1:
            raw = raw.ewm(span=smooth).mean()
        if band > 0:
            raw = pd.Series(_banded(raw.to_numpy(), band), index=raw.index)
        inst_vol = g["sig"] * hourly_ann
        w = raw * (target_vol / inst_vol).clip(upper=10)
        turn = w.diff().abs().fillna(w.abs())
        c = COST_BPS.get(s, 3.0) if cost_bps < 0 else cost_bps
        pnl = w * g["lr_next"] - turn * c * 1e-4
        pnl_all.append(pnl.rename(s))
        d = pnl.groupby(pnl.index.normalize()).sum()
        out[s] = round(float(d.mean() / d.std() * np.sqrt(252)) if d.std() > 0 else 0.0, 2)
    P = pd.concat(pnl_all, axis=1).fillna(0.0)
    if select_days > 0:
        D = P.groupby(P.index.normalize()).sum()
        trail = D.rolling(select_days, min_periods=select_days // 2).sum().shift(1)
        keep = (trail > 0).reindex(P.index.normalize()).set_axis(P.index)
        P = P.where(keep.fillna(False), 0.0)
    n_active = (P != 0).sum(axis=1).clip(lower=1)
    port_h = P.sum(axis=1) / np.sqrt(n_active)
    daily = port_h.groupby(port_h.index.normalize()).sum()
    daily = daily * (target_vol / np.sqrt(252)) / daily.std()
    return daily, out


def stats(daily):
    eq = np.exp(daily.cumsum())
    dd = (eq / eq.cummax() - 1).min()
    monthly = daily.groupby(daily.index.tz_localize(None).to_period("M")).sum()
    m_ret = np.exp(monthly) - 1
    return {
        "sharpe": round(float(daily.mean() / daily.std() * np.sqrt(252)), 2),
        "ann_ret": round(float(np.exp(daily.mean() * 252) - 1), 4),
        "max_dd": round(float(dd), 4),
        "month_mean": round(float(m_ret.mean()), 4),
        "month_win": round(float((m_ret > 0).mean()), 3),
        "day_win": round(float((daily > 0).mean()), 3),
        "payoff": round(float(daily[daily > 0].mean() / -daily[daily < 0].mean()), 2),
        "months": int(len(m_ret)),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=os.path.expanduser("~/trading_data/kline/60m"))
    ap.add_argument("--rolls-dir", default=None)
    ap.add_argument("--symbols", default=None)
    ap.add_argument("--horizon", type=int, default=24)
    ap.add_argument("--start", default="2021-01-01")
    ap.add_argument("--retrain-months", type=int, default=3)
    ap.add_argument("--rounds", type=int, default=300)
    ap.add_argument("--lr", type=float, default=0.03)
    ap.add_argument("--leaves", type=int, default=31)
    ap.add_argument("--min-leaf", type=int, default=2000)
    ap.add_argument("--target-vol", type=float, default=0.10)
    ap.add_argument("--cost-bps", type=float, default=-1.0, help="<0: per-instrument COST_BPS")
    ap.add_argument("--pred-scale", type=float, default=0.1)
    ap.add_argument("--smooth", type=int, default=12)
    ap.add_argument("--cache", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--load-preds", default=None)
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--deadzone", type=float, default=0.0)
    ap.add_argument("--band", type=float, default=0.0)
    ap.add_argument("--select-days", type=int, default=0)
    a = ap.parse_args()

    if a.load_preds:
        preds = pd.read_pickle(a.load_preds)
        return report(preds, a)
    rolls_dir = a.rolls_dir or os.path.join(a.dir, "rolls")
    symbols = set(a.symbols.split(",")) if a.symbols else None
    cache = a.cache or os.path.join(a.dir, f".panel_h{a.horizon}.pkl")
    if os.path.exists(cache) and symbols is None:
        panel = pd.read_pickle(cache)
    else:
        panel, _ = build_panel(a.dir, rolls_dir, a.horizon, symbols)
        if symbols is None:
            panel.to_pickle(cache)
    print(f"panel rows={len(panel):,} syms={panel['sym'].nunique()}", flush=True)

    drop = {"time", "sym", "y", "fwd_ret", "sig", "lr_next"}
    feat_cols = [c for c in panel.columns if c not in drop]
    params = dict(objective="huber", alpha=1.5, learning_rate=a.lr, num_leaves=a.leaves,
                  min_data_in_leaf=a.min_leaf, feature_fraction=0.7, bagging_fraction=0.5,
                  bagging_freq=1, lambda_l2=10.0, verbose=-1, num_threads=a.threads)
    preds = walk_forward(panel, feat_cols, a.start, a.retrain_months, a.horizon, params, a.rounds)
    if a.out:
        preds.to_pickle(a.out)
    return report(preds, a)


def report(preds, a):
    ic = preds.groupby(preds["time"].dt.year).apply(lambda g: np.corrcoef(g["pred"], g["y"])[0, 1])
    print("IC by year:", {int(k): round(v, 4) for k, v in ic.items()})
    daily, per = backtest(preds, a.target_vol, a.cost_bps, a.horizon, a.pred_scale, a.smooth,
                          a.deadzone, a.band, a.select_days)
    st = stats(daily)
    yearly = daily.groupby(daily.index.year).apply(lambda d: round(float(np.exp(d.sum()) - 1), 3))
    print("per-asset sharpe:", per)
    print("yearly:", yearly.to_dict())
    print("PORTFOLIO:", json.dumps(st))
    return 0


if __name__ == "__main__":
    sys.exit(main())
