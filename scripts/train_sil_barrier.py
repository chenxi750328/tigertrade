#!/usr/bin/env python3
"""Train a SIL model whose label is the trade we actually want.

The live bracket uses a stop and a target of about the same size, so the payoff ratio
cannot clear 2:1. Costs make a gross 2:1 target even worse: a win of 2R minus commission
is always smaller, relative to a loss of 1R plus commission, than 2. This script labels
each bar by which side hits a 3R target before a 1R stop (net payoff can exceed 2 after
~$20 round-trip cost), trains the compact MoE on 15-minute bars from the long SILmain
history, picks the confidence threshold on the validation slice, and reports the 2026
holdout against the profitability targets.

Usage:
  python scripts/train_sil_barrier.py --data ~/trading_data/kline/sil_1m.csv
"""
import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn.functional as F

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.strategies.tiny_moe import SEQ, TinyMoE, build_features  # noqa: E402
from src.strategies import torch_runtime as rt  # noqa: E402

MULTIPLIER = 1000.0
COST_USD = 20.0  # ~2 ticks of entry slippage + 1 tick exit + $2.5 commission each side
PAYOFF = 3.0
HORIZON = 16  # 16 x 15min = 4 hours
MIN_R = 0.08  # $80 of risk; below this, costs eat the payoff ratio
START_EQUITY = 49_323.0  # commodity-segment equity after the 2026-10-08 flatten
CONTRACTS = 2


def load_15m(path):
    df = pd.read_csv(path, parse_dates=["time"])
    df = df.sort_values("time").set_index("time")
    out = df.resample("15min").agg(
        open=("open", "first"), high=("high", "max"), low=("low", "min"),
        close=("close", "last"), volume=("volume", "sum"),
    ).dropna()
    out = out[out["volume"] > 0].reset_index()
    return out


def atr(df, n=14):
    prev = df["close"].shift(1)
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev).abs(),
        (df["low"] - prev).abs(),
    ], axis=1).max(axis=1)
    return tr.rolling(n, min_periods=n).mean()


def label_barriers(df):
    """1 = long hits +3R before -1R, 2 = short hits -3R before +1R, else 0."""
    high = df["high"].to_numpy()
    low = df["low"].to_numpy()
    open_ = df["open"].to_numpy()
    risk = atr(df).shift(1).to_numpy()
    n = len(df)
    y = np.zeros(n, dtype=np.int64)
    r_used = np.full(n, np.nan)
    for i in range(n - HORIZON - 1):
        R = risk[i]
        if not np.isfinite(R) or R < MIN_R:
            continue
        entry = open_[i + 1]
        if not np.isfinite(entry) or entry <= 0:
            continue
        long_tp, long_sl = entry + PAYOFF * R, entry - R
        short_tp, short_sl = entry - PAYOFF * R, entry + R
        long_res = short_res = 0
        for j in range(i + 1, i + 1 + HORIZON):
            if long_res == 0:
                hit_sl, hit_tp = low[j] <= long_sl, high[j] >= long_tp
                if hit_sl:
                    long_res = -1
                elif hit_tp:
                    long_res = 1
            if short_res == 0:
                hit_sl, hit_tp = high[j] >= short_sl, low[j] <= short_tp
                if hit_sl:
                    short_res = -1
                elif hit_tp:
                    short_res = 1
            if long_res and short_res:
                break
        if long_res == 1 and short_res != 1:
            y[i] = 1
        elif short_res == 1 and long_res != 1:
            y[i] = 2
        r_used[i] = R
    return y, r_used


def make_windows(feats, y, r_used, times):
    xs, ys, rs, ts, idxs = [], [], [], [], []
    n = len(feats)
    for i in range(SEQ - 1, n - HORIZON - 1):
        if not np.isfinite(r_used[i]):
            continue
        xs.append(feats[i - SEQ + 1:i + 1])
        ys.append(y[i])
        rs.append(r_used[i])
        ts.append(times[i])
        idxs.append(i)
    return (np.stack(xs).astype(np.float32), np.asarray(ys, np.int64),
            np.asarray(rs, np.float32), pd.DatetimeIndex(ts), np.asarray(idxs))


def train_model(x, y, tr, va, epochs):
    mu = x[tr].mean((0, 1), keepdims=True)
    sd = np.where(x[tr].std((0, 1), keepdims=True) < 1e-6, 1.0, x[tr].std((0, 1), keepdims=True))
    xn = (x - mu) / sd
    counts = np.bincount(y[tr], minlength=3).astype(np.float32)
    w = counts.sum() / np.maximum(counts, 1.0)
    w = w / w.mean()
    torch.manual_seed(0)
    dev = rt.get_device()
    print(f"[device] {rt.describe(dev)}", flush=True)
    model = TinyMoE().to(dev)
    opt = torch.optim.AdamW(model.parameters(), lr=2e-3, weight_decay=1e-2)
    amp = rt.Amp(dev)
    xt, yt = rt.to_device(xn[tr], dev), rt.to_device(y[tr], dev)
    xv, yv = rt.to_device(xn[va], dev), rt.to_device(y[va], dev)
    weight = rt.to_device(w, dev)
    best, best_score = None, -1.0
    for ep in range(epochs):
        model.train()
        perm = torch.randperm(len(xt), device=dev)
        for i in range(0, len(xt), 256):
            b = perm[i:i + 256]
            opt.zero_grad()
            with amp.ctx():
                logits, aux = model(xt[b])
                loss = F.cross_entropy(logits.float(), yt[b], weight=weight) + 0.01 * aux
            amp.scale(loss).backward()
            amp.step(opt)
            amp.update()
        model.eval()
        with torch.no_grad(), amp.ctx():
            logits = model(xv)[0].float()
            acc = (logits.argmax(-1) == yv).float().mean().item()
            pr = torch.softmax(logits, -1)
            # validation score: how often the predicted side is correct when we would trade
            take = pr.max(-1).values >= 0.40
            pred = logits.argmax(-1)
            traded = take & (pred != 0)
            hit = (pred == yv) & traded
            prec = (hit.sum() / traded.sum().clamp(min=1)).item()
        print(f"epoch {ep+1}/{epochs} val_acc {acc:.3f} trade_precision {prec:.3f} "
              f"trades {int(traded.sum())}", flush=True)
        if prec > best_score and int(traded.sum()) > 20:
            best_score = prec
            best = {k: v.detach().clone() for k, v in model.state_dict().items()}
    if best is not None:
        model.load_state_dict(best)
    model.eval()
    return model, mu, sd


def predict(model, x, mu, sd):
    dev = next(model.parameters()).device
    model.eval()
    xn = rt.to_device(((x - mu) / sd).astype(np.float32), dev)
    preds, confs = [], []
    with torch.no_grad():
        for i in range(0, len(xn), 512):
            logits = model(xn[i:i + 512])[0].float()
            pr = torch.softmax(logits, -1)
            preds.append(pr.argmax(-1).cpu().numpy())
            confs.append(pr.max(-1).values.cpu().numpy())
    return np.concatenate(preds), np.concatenate(confs)


def simulate(df, idxs, pred, conf, risk, thr):
    """One position at a time, CONTRACTS lots, exit at 3R / 1R / horizon. Same-bar tie = stop."""
    high = df["high"].to_numpy()
    low = df["low"].to_numpy()
    open_ = df["open"].to_numpy()
    close = df["close"].to_numpy()
    times = df["time"]
    eq = START_EQUITY
    peak = eq
    max_dd = 0.0
    trades = []
    equity_points = []
    i_ptr = 0
    order = np.argsort(idxs)
    busy_until = -1
    for k in order:
        i = int(idxs[k])
        if i <= busy_until or i + 1 >= len(df):
            continue
        side = int(pred[k])
        if side == 0 or conf[k] < thr:
            continue
        R = float(risk[k])
        if not np.isfinite(R) or R < MIN_R:
            continue
        direction = 1 if side == 1 else -1
        entry = float(open_[i + 1]) + direction * 0.01  # 2 ticks adverse, tick=0.005
        tp = entry + direction * PAYOFF * R
        sl = entry - direction * R
        exit_px, exit_i, reason = None, None, "horizon"
        last = min(len(df) - 1, i + 1 + HORIZON)
        for j in range(i + 1, last + 1):
            if direction == 1:
                hit_sl, hit_tp = low[j] <= sl, high[j] >= tp
            else:
                hit_sl, hit_tp = high[j] >= sl, low[j] <= tp
            if hit_sl:
                exit_px, exit_i, reason = sl, j, "stop"
                break
            if hit_tp:
                exit_px, exit_i, reason = tp, j, "target"
                break
        if exit_px is None:
            exit_i = last
            exit_px = float(close[exit_i])
        pnl = direction * (exit_px - entry) * MULTIPLIER * CONTRACTS - COST_USD * CONTRACTS
        eq += pnl
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak if peak else 0.0)
        trades.append({
            "entry_time": str(times.iloc[i + 1]),
            "exit_time": str(times.iloc[exit_i]),
            "pnl": pnl,
            "reason": reason,
        })
        equity_points.append((times.iloc[exit_i], eq))
        busy_until = exit_i
        i_ptr += 1
    return trades, eq, max_dd, equity_points


def report(trades, eq, max_dd, equity_points):
    p = np.asarray([t["pnl"] for t in trades], dtype=np.float64)
    if len(p) == 0:
        return {"trades": 0}
    wins, losses = p[p > 0], p[p < 0]
    months = {}
    for t in trades:
        key = t["exit_time"][:7]
        months[key] = months.get(key, 0.0) + t["pnl"]
    month_rets = {k: v / START_EQUITY for k, v in months.items()}
    # daily sharpe from exit-day pnl
    by_day = {}
    for t in trades:
        by_day[t["exit_time"][:10]] = by_day.get(t["exit_time"][:10], 0.0) + t["pnl"]
    daily = np.asarray(list(by_day.values())) / START_EQUITY
    sharpe = float(daily.mean() / daily.std() * np.sqrt(252)) if len(daily) > 2 and daily.std() > 0 else 0.0
    return {
        "trades": int(len(p)),
        "win_rate": float((p > 0).mean()),
        "payoff": float(wins.mean() / abs(losses.mean())) if len(wins) and len(losses) else 0.0,
        "return_pct": (eq - START_EQUITY) / START_EQUITY * 100.0,
        "max_drawdown": float(max_dd),
        "sharpe": sharpe,
        "avg_month_return_pct": float(np.mean(list(month_rets.values())) * 100.0) if month_rets else 0.0,
        "months": {k: round(v * 100.0, 2) for k, v in sorted(month_rets.items())},
        "targets": {
            "month_gt_5": bool(month_rets) and float(np.mean(list(month_rets.values()))) > 0.05,
            "month_gt_20": bool(month_rets) and min(month_rets.values()) > 0.20,
            "win_gt_60": float((p > 0).mean()) > 0.60,
            "sharpe_gt_2": sharpe > 2.0,
            "dd_lt_10": float(max_dd) < 0.10,
            "payoff_gt_2": (float(wins.mean() / abs(losses.mean())) > 2.0) if len(wins) and len(losses) else False,
        },
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(Path.home() / "trading_data/kline/sil_1m.csv"))
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--out", default=str(ROOT / "models" / "moe_sil_barrier.pt"))
    a = ap.parse_args()
    df = load_15m(a.data)
    print(f"15m bars {len(df)} {df['time'].iloc[0]} .. {df['time'].iloc[-1]}", flush=True)
    y, r_used = label_barriers(df)
    feats = build_features(df)
    x, yy, rr, ts, idxs = make_windows(feats, y, r_used, df["time"])
    print(f"windows {len(yy)} class counts {np.bincount(yy, minlength=3).tolist()}", flush=True)
    tr = ts < "2025-01-01"
    va = (ts >= "2025-01-01") & (ts < "2026-01-01")
    te = ts >= "2026-01-01"
    print(f"train {int(tr.sum())} val {int(va.sum())} test {int(te.sum())}", flush=True)
    model, mu, sd = train_model(x, yy, tr, va, a.epochs)
    pred, conf = predict(model, x, mu, sd)
    # freeze the threshold on validation: best average month among those with payoff>1
    best_thr, best_key = 0.4, None
    for thr in (0.34, 0.38, 0.42, 0.46, 0.50):
        trades, eq, dd, pts = simulate(df, idxs[va], pred[va], conf[va], rr[va], thr)
        stats = report(trades, eq, dd, pts)
        print(f"VAL thr {thr} {json.dumps({k: stats.get(k) for k in ('trades','win_rate','payoff','avg_month_return_pct','sharpe','max_drawdown')})}", flush=True)
        key = (stats.get("avg_month_return_pct") or -999, stats.get("sharpe") or -999)
        if stats.get("trades", 0) >= 30 and (best_key is None or key > best_key):
            best_key, best_thr = key, thr
    trades, eq, dd, pts = simulate(df, idxs[te], pred[te], conf[te], rr[te], best_thr)
    stats = report(trades, eq, dd, pts)
    stats["threshold"] = best_thr
    print("TEST", json.dumps(stats, ensure_ascii=False), flush=True)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    torch.save({"state_dict": model.state_dict(), "mu": mu, "sd": sd,
                "threshold": best_thr, "payoff": PAYOFF, "horizon": HORIZON,
                "bar": "15min"}, a.out)
    Path(a.out).with_suffix(".json").write_text(json.dumps(stats, indent=2), encoding="utf-8")
    print("saved", a.out, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
