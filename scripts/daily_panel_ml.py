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
import io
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


def load_panel(dirpath, start, min_assets=12, symbols=None):
    rolls_dir = os.path.join(dirpath, "rolls")
    files = sorted(x for x in os.listdir(dirpath) if x.endswith(".csv"))
    if symbols:
        want = {x.strip() for x in symbols.split(",")}
        files = [x for x in files if x[:-4] in want]
    cols = {}
    daymap = {}
    for f in files:
        s = f[:-4]
        df = load_ohlc(os.path.join(dirpath, f), load_rolls(rolls_dir, s))
        raw = df.index.to_numpy()
        r = np.log(df["close"]).diff()
        r[(r.index + pd.Timedelta(hours=8)).normalize().isin(list(load_rolls(rolls_dir, s)))] = 0.0
        r[r.abs() > 0.12] = 0.0
        r.index = (r.index + pd.Timedelta(hours=8)).normalize()
        kept = ~np.asarray(r.index.duplicated())
        daymap[s] = (raw[kept], r.index.to_numpy()[kept], df["close"].to_numpy()[kept])
        r = r[kept]
        cols[s] = r[r.index >= pd.Timestamp(start, tz="UTC")]
    R = pd.DataFrame(cols).sort_index()
    R = R[R.notna().sum(axis=1) >= min_assets]
    S = R.ewm(span=60, min_periods=20).std()
    return R, S, daymap


FRED_ALT = ["DTWEXBGS", "DFII10", "DGS10", "DGS2", "T10YIE", "VIXCLS", "DCOILWTICO"]
CBOE_ALT = ["GVZ", "VIX", "VIX9D", "VIX3M", "VVIX"]


def load_alt_features(altdir, index):
    """New MEASUREMENTS (not functions of our OHLCV): real/nominal yields, curve slope, breakeven
    inflation, dollar index, VIX, WTI spot, gold implied vol (GVZ), GLD holdings. For every series
    we take level z-score plus 1d/5d changes, all shifted one day so a label can only use data
    published strictly before its session."""
    idx = pd.Index(index.tz_localize(None))
    feats = pd.DataFrame(index=idx)
    series = {}
    for sid in FRED_ALT:
        p = os.path.join(altdir, f"{sid}.csv")
        if not os.path.exists(p):
            continue
        df = pd.read_csv(p)
        df.columns = ["date", sid]
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
        df[sid] = pd.to_numeric(df[sid], errors="coerce")
        series[sid] = df.dropna().drop_duplicates("date").set_index("date")[sid].sort_index()
    for name in CBOE_ALT:
        p = os.path.join(altdir, f"{name}_History.csv")
        if not os.path.exists(p):
            continue
        try:
            df = pd.read_csv(p)
            df.columns = [c.strip().lower() for c in df.columns]
            dcol = [c for c in df.columns if "date" in c][0]
            vcol = [c for c in df.columns if c != dcol][-1]
            df[dcol] = pd.to_datetime(df[dcol], errors="coerce")
            series[name] = pd.to_numeric(df[vcol], errors="coerce").groupby(df[dcol]).last().sort_index()
        except Exception as e:
            print(f"  alt {name}: skipped ({e})")
    for name, fname, keys in (("GLD_T", "GLD_archive.csv", ("date", "tonne")),
                              ("SLV_T", "SLV_archive.csv", ("date", "tonne"))):
        gld = os.path.join(altdir, fname)
        if not os.path.exists(gld):
            continue
        try:
            lines = [ln for ln in open(gld, errors="ignore").read().splitlines() if ln.strip()]
            hdr = next((i for i, ln in enumerate(lines)
                        if all(k in ln.lower() for k in keys)), None)
            if hdr is None:
                raise ValueError("no holdings header")
            df = pd.read_csv(io.StringIO("\n".join(lines[hdr:])))
            df.columns = [c.strip() for c in df.columns]
            dcol = [c for c in df.columns if c.lower().startswith("date")][0]
            tcol = [c for c in df.columns if "tonne" in c.lower()][0]
            s = pd.DataFrame({"date": pd.to_datetime(df[dcol], errors="coerce"),
                              "v": pd.to_numeric(df[tcol].astype(str).str.replace(",", ""),
                                                 errors="coerce")}).dropna()
            series[name] = s.set_index("date")["v"].sort_index()
        except Exception as e:
            print(f"  alt {name}: skipped ({e})")
    for sid, s in series.items():
        a = s.reindex(idx, method="ffill").shift(1)
        feats[f"alt_{sid}_d1"] = a.diff()
        feats[f"alt_{sid}_d5"] = a.diff(5)
        feats[f"alt_{sid}_z"] = (a - a.rolling(252, min_periods=60).mean()) / a.rolling(252, min_periods=60).std()
    if "DGS10" in series and "DGS2" in series:
        sp = (series["DGS10"] - series["DGS2"]).reindex(idx, method="ffill").shift(1)
        feats["alt_slope_d5"] = sp.diff(5)
        feats["alt_slope_z"] = (sp - sp.rolling(252, min_periods=60).mean()) / sp.rolling(252, min_periods=60).std()
    if "DFII10" in series and "T10YIE" in series:
        rr = (series["T10YIE"] - series["DFII10"]).reindex(idx, method="ffill").shift(1)
        feats["alt_be_minus_real_z"] = (rr - rr.rolling(252, min_periods=60).mean()) / rr.rolling(252, min_periods=60).std()
    if "GVZ" in series and "VIXCLS" in series:
        gp = (series["GVZ"] / series["VIXCLS"]).reindex(idx, method="ffill").shift(1)
        feats["alt_gvz_vix_z"] = (gp - gp.rolling(252, min_periods=60).mean()) / gp.rolling(252, min_periods=60).std()
    if "VIX9D" in series and "VIX3M" in series:
        ts = (series["VIX9D"] / series["VIX3M"]).reindex(idx, method="ffill").shift(1)
        feats["alt_vix_termslope_z"] = (ts - ts.rolling(252, min_periods=60).mean()) / ts.rolling(252, min_periods=60).std()
        feats["alt_vix_termslope_d5"] = ts.diff(5)
    if "VVIX" in series and "VIXCLS" in series:
        vv = (series["VVIX"] / series["VIXCLS"]).reindex(idx, method="ffill").shift(1)
        feats["alt_vvix_vix_z"] = (vv - vv.rolling(252, min_periods=60).mean()) / vv.rolling(252, min_periods=60).std()
    feats = feats.replace([np.inf, -np.inf], np.nan)
    return feats


def load_cot_features(altdir, index, lag_days=4):
    """Per-asset CFTC positioning features. COT is dated Tuesday and released Friday, so shift by
    lag_days before use; a label on session t then only sees positioning that was public."""
    p = os.path.join(altdir, "cot_features.csv")
    if not os.path.exists(p):
        return {}
    F = pd.read_csv(p, index_col=0, parse_dates=True)
    idx = pd.Index(index.tz_localize(None))
    F = F.reindex(F.index.union(idx)).sort_index().ffill().reindex(idx).shift(lag_days)
    out = {}
    for col in F.columns:
        sym = col.split("_")[1]
        out.setdefault(sym, {})[col] = F[col]
    return {k: pd.DataFrame(v) for k, v in out.items()}


def session_labels(bar_index, daily_raw_ts, daily_labels):
    """Assign each bar to the trading session that ends at the first daily bar stamped >= the
    bar's end. Keeps the intraday aggregation on the SAME session definition as the daily file
    (whose bars are stamped at the session close, e.g. 21:00 UTC), so a feature built for label
    t can only use bars up to that session's close -- no one-day look-ahead."""
    pos = np.searchsorted(daily_raw_ts, bar_index.to_numpy(), side="left")
    pos = np.clip(pos, 0, len(daily_labels) - 1)
    return pd.Index(daily_labels[pos], name="day")


def assert_session_alignment(daymap, intraday_dir, symbols, tol=0.004, min_frac=0.80):
    """Guard against the one-day look-ahead from a session-label mismatch between the intraday and
    daily files (daily bars are stamped at the session close, e.g. 21:00 UTC, while the 60m
    session's last bar can sit hours earlier). If the aggregation closes on the daily close, the
    two close series match almost exactly; if it is off by a day, they do not and the "features"
    already contain part of the forward return window. Aborts instead of printing a flattering
    backtest."""
    rolls_dir = os.path.join(intraday_dir, "rolls")
    for s in symbols:
        if s not in daymap:
            continue
        p = os.path.join(intraday_dir, s + ".csv")
        if not os.path.exists(p):
            continue
        df = load_ohlc(p, load_rolls(rolls_dir, s))
        raw_ts, labels, closes = daymap[s]
        day = pd.Series(session_labels(df.index, raw_ts, labels), index=df.index)
        ic = df["close"].groupby(day).last()
        dc = pd.Series(closes, index=pd.Index(labels))
        common = ic.index.intersection(dc.index)
        if len(common) < 200:
            continue
        a = ic.reindex(common).to_numpy(float)
        b = dc.reindex(common).to_numpy(float)
        frac = float(np.mean(np.abs(a - b) / np.maximum(np.abs(b), 1e-9) < tol))
        if frac < min_frac:
            raise SystemExit(
                f"ABORT: intraday/daily session labels are misaligned for {s}: only {frac:.1%} of "
                f"{len(common)} days have matching closes (need >={min_frac:.0%}). This is the "
                "one-day look-ahead trap -- fix the session mapping before trusting any result.")


def load_intraday_features(dirpath, symbols, daymap=None, window=60, drop_last=0):
    """Aggregate 60m bars into per-trade-day features: overnight gap, realized vol ratio,
    range position, trend efficiency, intraday momentum, volume z-score."""
    rolls_dir = os.path.join(dirpath, "rolls")
    out = {}
    for s in symbols:
        p = os.path.join(dirpath, s + ".csv")
        if not os.path.exists(p):
            continue
        df = load_ohlc(p, load_rolls(rolls_dir, s))
        if daymap and s in daymap:
            raw_ts, labels, _cl = daymap[s]
            day = pd.Series(session_labels(df.index, raw_ts, labels), index=df.index)
        else:
            day = (df.index + pd.Timedelta(hours=8)).normalize()
        if drop_last:
            rev = df.groupby(day).cumcount(ascending=False)
            df, day = df[rev >= drop_last], day[rev >= drop_last]
        g = df.groupby(day)
        o, h, l, c = g["open"].first(), g["high"].max(), g["low"].min(), g["close"].last()
        r = np.log(df["close"]).diff()
        f = pd.DataFrame(index=o.index)
        f["gap"] = np.log(o / c.shift(1))
        rv = np.sqrt((r ** 2).groupby(day).sum())
        f["rv_ratio"] = rv / rv.rolling(window, min_periods=20).mean()
        f["range"] = (h - l) / c
        f["range_pos"] = (c - l) / (h - l).replace(0, np.nan)
        f["eff"] = (c - o).abs() / r.groupby(day).apply(lambda x: x.abs().sum()).replace(0, np.nan)
        f["intra_mom"] = r.groupby(day).sum() / rv.replace(0, np.nan)
        v = g["volume"].sum()
        f["vol_z"] = (v - v.rolling(window, min_periods=20).mean()) / v.rolling(window, min_periods=20).std()
        f = f.replace([np.inf, -np.inf], np.nan)
        out[s] = f.add_prefix(f"if_{s}_")
    return out


def build(R, S, horizon, window, intraday=None, if_lag=0, alt=None, cot=None):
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
    extra = set()
    if intraday:
        for s in syms:
            if s in intraday:
                extra |= set(intraday[s].columns)
    if cot:
        for s in syms:
            code = s[:-4] if s.endswith("main") else s
            if code in cot:
                extra |= set(cot[code].columns)
    extra_intra = sorted(extra)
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
        if intraday and s in intraday:
            for col in intraday[s].columns:
                f[col] = intraday[s][col].shift(if_lag).reindex(R.index)
        for col in extra_intra:
            if col not in f:
                f[col] = np.nan
        if alt is not None:
            for col in alt.columns:
                f[col] = alt[col].reindex(R.index.tz_localize(None)).to_numpy()
        code = s[:-4] if s.endswith("main") else s
        if cot and code in cot:
            for col in cot[code].columns:
                f[col] = cot[code][col].to_numpy()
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


def positions_from_pred(pred, M, R, target_vol, scale, cost_scale=1.0, xs_demean=False, beta_neutral=False):
    if xs_demean:
        tmp = pd.DataFrame({"time": M["time"].to_numpy(), "p": pred})
        pred = (tmp["p"] - tmp.groupby("time")["p"].transform("mean")).to_numpy()
    w = np.clip(pred / scale, -1, 1)
    inst_vol = M["sig"].to_numpy() * np.sqrt(252)
    w = w * np.clip(target_vol / inst_vol, 0, 10)
    if beta_neutral:
        tmp = pd.DataFrame({"time": M["time"].to_numpy(), "w": w})
        w = (tmp["w"] - tmp.groupby("time")["w"].transform("mean")).to_numpy()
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


def decompose_pnl(pred, M, R, target_vol, scale, cost_scale=1.0):
    """Split the book into a market-timing leg (equal bet on every asset, driven by the daily mean
    prediction) and a selection leg (per-asset deviation, beta-neutral by construction). Tells us
    whether the edge is 'should I hold the complex' vs 'which contract is cheap'."""
    import os as _os
    w = np.clip(pred / scale, -1, 1)
    inst_vol = M["sig"].to_numpy() * np.sqrt(252)
    w = w * np.clip(target_vol / inst_vol, 0, 10)
    df = pd.DataFrame({"time": M["time"].to_numpy(), "asset": M["asset"].to_numpy(), "w": w})
    mean_w = df.groupby("time")["w"].transform("mean").to_numpy()
    df["timing"] = mean_w
    df["selection"] = df["w"] - mean_w
    # demeaned timing: removes the constant long bias so only variation is left (tests timing skill)
    mw = pd.Series(mean_w, index=pd.MultiIndex.from_arrays(
        [df["time"].to_numpy(), df["asset"].to_numpy()])).groupby(level=0).first()
    mw_dm = (mw - mw.rolling(252, min_periods=60).mean()).reindex(df["time"].to_numpy()).to_numpy()
    df["timing_dm"] = mw_dm
    df["always_long"] = 1.0
    ret = np.nan_to_num(R.to_numpy(), nan=0.0)
    idx = {t: i for i, t in enumerate(R.index)}
    cb = np.array([COST_BPS.get(s, 3.0) * cost_scale for s in R.columns])
    LEGS = ("timing", "selection", "timing_dm", "always_long")
    books = {k: np.zeros(len(R.index)) for k in LEGS}
    costs = {k: np.zeros(len(R.index)) for k in LEGS}
    prev = {k: np.zeros(len(R.columns)) for k in LEGS}
    n_ass = np.zeros(len(R.index))
    for t, g in df.groupby("time"):
        i = idx[t]
        n_ass[i] = len(g[g["w"] != 0]) or 1
        for k in books:
            cur = np.zeros(len(R.columns))
            cur[g["asset"].to_numpy()] = g[k].to_numpy()
            if k == "timing":
                cur = np.where(cur != 0, cur, 0.0)
            costs[k][i] = float((np.abs(cur - prev[k]) * cb * 1e-4).sum())
            if i + 1 < len(R.index):
                books[k][i + 1] = float((cur * ret[i + 1]).sum())
            prev[k] = cur
    out = {}
    for k in books:
        pnl = pd.Series(books[k] - costs[k], index=R.index).fillna(0.0)
        out[k] = pnl
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=os.path.expanduser("~/trading_data/kline/1d"))
    ap.add_argument("--horizon", type=int, default=5)
    ap.add_argument("--window", type=int, default=60)
    ap.add_argument("--start", default="2018-01-01")
    ap.add_argument("--min-assets", type=int, default=12)
    ap.add_argument("--alt-dir", default=None, help="dir with FRED/GVZ/GLD csvs -> new-measurement features")
    ap.add_argument("--decompose", action="store_true", help="report market-timing vs cross-sectional selection legs")
    ap.add_argument("--use-cot", action="store_true", help="add CFTC positioning features (needs --alt-dir)")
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
    ap.add_argument("--beta-neutral", action="store_true", help="demean position weights each day (kill net long/short beta)")
    ap.add_argument("--min-train", type=int, default=3000, help="min train rows before the first refit")
    ap.add_argument("--symbols", default=None, help="comma list; default all")
    ap.add_argument("--if-drop-last", type=int, default=0, help="drop the last N 60m bars of each day")
    ap.add_argument("--if-lag", type=int, default=0, help="shift intraday features back N days (leak test)")
    ap.add_argument("--intraday-dir", default=None,
                    help="60m dir; aggregate to per-day intraday features (gap, RV, range pos, efficiency, volume z)")
    ap.add_argument("--max-train", type=int, default=0, help="cap seq training rows per refit (0=all)")
    ap.add_argument("--batch", type=int, default=2048)
    a = ap.parse_args()
    import torch
    import torch.nn as nn
    import lightgbm as lgb

    torch.set_num_threads(a.threads)
    R, S, daymap = load_panel(a.dir, a.start, a.min_assets, a.symbols)
    intraday = None
    if a.intraday_dir:
        assert_session_alignment(daymap, a.intraday_dir, list(R.columns))
        intraday = load_intraday_features(a.intraday_dir, list(R.columns), daymap=daymap,
                                          drop_last=a.if_drop_last)
        print(f"intraday features for {len(intraday)} assets: "
              f"{len(next(iter(intraday.values())).columns) if intraday else 0} cols", flush=True)
    alt = load_alt_features(a.alt_dir, R.index) if a.alt_dir else None
    if alt is not None:
        print(f"alt features: {alt.shape[1]} cols, non-null frac={alt.notna().mean().mean():.2f}", flush=True)
    cot = load_cot_features(a.alt_dir, R.index) if (a.alt_dir and a.use_cot) else None
    if cot:
        print(f"cot features for {len(cot)} assets: {sum(len(v.columns) for v in cot.values())} cols",
              flush=True)
    D = build(R, S, a.horizon, a.window, intraday, a.if_lag, alt, cot)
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
            if tr.sum() < a.min_train:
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
        pnl = positions_from_pred(p_out[m_], MM, R, a.target_vol, a.scale, a.cost_scale,
                                  a.xs_demean, a.beta_neutral)
        print(f"[{kind}{a.tag}] PORTFOLIO {json.dumps(stats(pnl))}", flush=True)
        yearly = pnl.groupby(pnl.index.year).apply(lambda d: round(float(np.exp(d.sum()) - 1), 3))
        print(f"[{kind}{a.tag}] yearly {yearly.to_dict()}", flush=True)
        if a.decompose:
            parts = decompose_pnl(p_out[m_], MM, R, a.target_vol, a.scale, a.cost_scale)
            for name, s in parts.items():
                st = stats(s)
                yr = s.groupby(s.index.year).apply(lambda d: round(float(np.exp(d.sum()) - 1), 3))
                print(f"[{kind}{a.tag}] {name:9s} sharpe={st['sharpe']:+.2f} ann={st['ann_ret']:+.3f} "
                      f"dd={st['max_dd']:+.3f} monthly={st['month_mean']:+.4f} mwin={st['month_win']:.2f} "
                      f"| yearly {yr.to_dict()}", flush=True)
        if a.out:
            np.save(f"{a.out}.{kind}.npy", p_out)
            np.save(f"{a.out}.meta.npy", np.column_stack([times.astype("datetime64[D]").astype(str),
                                                          M["asset"].to_numpy()]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
