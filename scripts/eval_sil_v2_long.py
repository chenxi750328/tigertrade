#!/usr/bin/env python3
"""Out-of-sample check of the live moe_sil2612_v2 weights on SILmain 1m history.

Same features, same 10-bar (or opposite-signal) exit, same 0.36 confidence gate as DEMO.
Round-trip cost is charged (default $20: 2 ticks in + 1 tick out + commission). The short
SIL2612 holdout did not deduct this, so a positive gross return there can still lose money.
Does not write a new checkpoint and does not touch the running DEMO.
"""
import json
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import torch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.strategies.tiny_moe import SEQ, HORIZON, MULTIPLIER, TinyMoE, build_features  # noqa: E402

START_EQUITY = 100_000.0


def predict(model, feats, mu, sd, batch=4096):
    n = len(feats)
    action = np.zeros(n, np.int8)
    conf = np.zeros(n, np.float32)
    model.eval()
    with torch.no_grad():
        for start in range(SEQ - 1, n - 1, batch):
            end = min(start + batch, n - 1)
            chunk = feats[start - SEQ + 1:end]
            windows = np.lib.stride_tricks.sliding_window_view(chunk, SEQ, axis=0)
            windows = np.moveaxis(windows, -1, 1)
            xn = (windows - mu) / sd
            logits, _ = model(torch.tensor(np.ascontiguousarray(xn), dtype=torch.float32))
            prob = torch.softmax(logits, dim=-1)
            action[start:end] = prob.argmax(-1).numpy().astype(np.int8)
            conf[start:end] = prob.max(-1).values.numpy()
    return action, conf


def run_backtest(close, times, action, conf, threshold, cost):
    eq = peak = START_EQUITY
    dd = 0.0
    trades = []
    pos, entry, ei = 0, 0.0, -1
    n = len(close)
    for i in range(SEQ - 1, n - 1):
        fi = i + 1
        px = float(close[fi])
        sig = int(action[i])
        if pos == 0 and sig in (1, 2) and float(conf[i]) >= threshold:
            pos, entry, ei = (1 if sig == 1 else -1), px, fi
        elif pos != 0 and (sig == (2 if pos > 0 else 1) or fi - ei >= HORIZON):
            pnl = pos * (px - entry) * MULTIPLIER - cost
            eq += pnl
            trades.append((times[ei], times[fi], pnl))
            pos = 0
        peak = max(peak, eq)
        if peak:
            dd = max(dd, (peak - eq) / peak)
    p = np.asarray([t[2] for t in trades], np.float64)
    wins, losses = p[p > 0], p[p < 0]
    by_month = {}
    by_year = {}
    for t0, _t1, pnl in trades:
        key = pd.Timestamp(t0).strftime("%Y-%m")
        year = key[:4]
        by_month[key] = by_month.get(key, 0.0) + pnl
        by_year.setdefault(year, []).append(pnl)
    months = sorted(by_month)
    month_ret = [by_month[m] / START_EQUITY for m in months]
    daily = {}
    for _t0, t1, pnl in trades:
        day = pd.Timestamp(t1).strftime("%Y-%m-%d")
        daily[day] = daily.get(day, 0.0) + pnl
    if daily:
        days = pd.date_range(min(daily), max(daily), freq="D")
        series = np.asarray([daily.get(d.strftime("%Y-%m-%d"), 0.0) for d in days], np.float64)
        sharpe = float(series.mean() / series.std() * np.sqrt(365)) if series.std() > 0 else 0.0
    else:
        sharpe = 0.0
    years = {}
    for year, pnls in sorted(by_year.items()):
        a = np.asarray(pnls, np.float64)
        w, l = a[a > 0], a[a < 0]
        years[year] = {
            "trades": int(len(a)),
            "win_rate": float((a > 0).mean()),
            "pnl": float(a.sum()),
            "payoff": float(w.mean() / abs(l.mean())) if len(w) and len(l) else 0.0,
        }
    return {
        "trades": int(len(p)),
        "win_rate": float((p > 0).mean()) if len(p) else 0.0,
        "payoff": float(wins.mean() / abs(losses.mean())) if len(wins) and len(losses) else 0.0,
        "return_pct": (eq - START_EQUITY) / START_EQUITY * 100.0,
        "max_drawdown": float(dd),
        "sharpe": sharpe,
        "avg_month_pct": float(np.mean(month_ret) * 100.0) if month_ret else 0.0,
        "months_over_5pct": int(sum(r > 0.05 for r in month_ret)),
        "months_over_20pct": int(sum(r > 0.20 for r in month_ret)),
        "months": int(len(month_ret)),
        "expectancy_usd": float(p.mean()) if len(p) else 0.0,
        "years": years,
    }


def main():
    data = os.path.expanduser(os.environ.get("SIL_CSV", "~/trading_data/kline/sil_1m.csv"))
    ckpt = os.path.expanduser(os.environ.get("SIL_CKPT", str(ROOT / "models" / "moe_sil2612_v2.pt")))
    cost = float(os.environ.get("SIL_COST_USD", "20"))
    threshold = float(os.environ.get("SIL_THRESHOLD", "0.36"))
    df = pd.read_csv(data, parse_dates=["time"]).sort_values("time").reset_index(drop=True)
    feats = np.nan_to_num(build_features(df), nan=0.0, posinf=0.0, neginf=0.0)
    blob = torch.load(ckpt, map_location="cpu", weights_only=False)
    model = TinyMoE()
    model.load_state_dict(blob["state_dict"])
    mu = np.asarray(blob["mu"], np.float32)
    sd = np.asarray(blob["sd"], np.float32)
    print(f"rows {len(df)} {df['time'].iloc[0]} .. {df['time'].iloc[-1]} cost {cost} thr {threshold}", flush=True)
    action, conf = predict(model, feats, mu, sd)
    close = df["close"].to_numpy(np.float64)
    times = df["time"].to_numpy()
    # Buy-and-hold one contract over the same span, no timing.
    bh = (float(close[-1]) - float(close[SEQ])) * MULTIPLIER
    stats = run_backtest(close, times, action, conf, threshold, cost)
    gross = run_backtest(close, times, action, conf, threshold, 0.0)
    # Years before the SIL2612 sample the weights were fit on (from 2026-09-15).
    pre = {y: v for y, v in stats["years"].items() if y < "2026"}
    out = {
        "threshold": threshold,
        "cost_usd": cost,
        "net": stats,
        "gross": {k: gross[k] for k in ("trades", "win_rate", "payoff", "return_pct", "max_drawdown", "sharpe", "avg_month_pct", "expectancy_usd")},
        "buy_hold_1lot_usd": bh,
        "pre_2026_net_pnl": float(sum(v["pnl"] for v in pre.values())),
        "gates": {
            "month_gt_5": bool(stats["avg_month_pct"] > 5),
            "month_gt_20": bool(stats["avg_month_pct"] > 20),
            "win_gt_60": bool(stats["win_rate"] > 0.60),
            "sharpe_gt_2": bool(stats["sharpe"] > 2),
            "dd_lt_10": bool(stats["max_drawdown"] < 0.10),
            "payoff_gt_2": bool(stats["payoff"] > 2),
        },
    }
    text = json.dumps(out, indent=2)
    print(text, flush=True)
    dest = ROOT / "models" / "moe_sil2612_v2_long.json"
    dest.write_text(text, encoding="utf-8")
    print("saved", dest, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
