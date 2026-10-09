#!/usr/bin/env python3
"""Costed SIL trend scan. The fixed 3R barrier produced payoff>2 and a coin-flip win rate.

A trailing stop can let winners exceed 2R while cutting losers at 1R, which is the only
payoff shape that can stay above 2:1 after commissions. This scans a few breakout/trail
settings on 15-minute bars, chooses on data before 2025, and reports 2025-2026 holdout
against the six targets. It does not place orders.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

COST = 20.0  # USD per contract per round trip
MULT = 1000.0
START = 49_323.0
MAX_LOTS = 2


def load_15m(path):
    df = pd.read_csv(path, parse_dates=["time"])
    df = df.sort_values("time").set_index("time")
    out = df.resample("15min").agg(
        open=("open", "first"), high=("high", "max"), low=("low", "min"),
        close=("close", "last"), volume=("volume", "sum"),
    ).dropna()
    return out[out["volume"] > 0]


def metrics(trades, equity_daily):
    if not trades:
        return {"trades": 0}
    p = np.asarray([t["pnl"] for t in trades], float)
    w, l = p[p > 0], p[p < 0]
    months = {}
    for t in trades:
        months[t["month"]] = months.get(t["month"], 0.0) + t["pnl"]
    month_ret = {k: v / START for k, v in months.items()}
    r = equity_daily.pct_change().dropna()
    sharpe = float(r.mean() / r.std() * np.sqrt(252)) if len(r) > 5 and r.std() > 0 else 0.0
    peak = equity_daily.cummax()
    dd = float(((peak - equity_daily) / peak).max()) if len(equity_daily) else 0.0
    avg_m = float(np.mean(list(month_ret.values()))) if month_ret else 0.0
    win = float((p > 0).mean())
    payoff = float(w.mean() / abs(l.mean())) if len(w) and len(l) else 0.0
    return {
        "trades": int(len(p)),
        "win_rate": round(win, 3),
        "payoff": round(payoff, 3),
        "avg_month_pct": round(avg_m * 100, 2),
        "sharpe": round(sharpe, 2),
        "max_dd": round(dd, 3),
        "end_equity": round(float(equity_daily.iloc[-1]), 0) if len(equity_daily) else START,
        "targets": {
            "month_gt_5": avg_m > 0.05,
            "month_gt_20": bool(month_ret) and min(month_ret.values()) > 0.20,
            "win_gt_60": win > 0.60,
            "sharpe_gt_2": sharpe > 2,
            "dd_lt_10": dd < 0.10,
            "payoff_gt_2": payoff > 2,
        },
    }


def run(df, lookback, atr_n, atr_mult, side_mode, start, end):
    """side_mode: 'both' | 'long' | 'short'. Enter next open after a close breakout."""
    sl = df.loc[start:end]
    if len(sl) < lookback + atr_n + 5:
        return {"trades": 0}, pd.Series(dtype=float)
    high = sl["high"].to_numpy()
    low = sl["low"].to_numpy()
    close = sl["close"].to_numpy()
    open_ = sl["open"].to_numpy()
    prev = sl["close"].shift(1)
    tr = pd.concat([
        sl["high"] - sl["low"], (sl["high"] - prev).abs(), (sl["low"] - prev).abs()
    ], axis=1).max(axis=1)
    atr = tr.rolling(atr_n).mean().shift(1).to_numpy()
    prior_high = sl["high"].rolling(lookback).max().shift(1).to_numpy()
    prior_low = sl["low"].rolling(lookback).min().shift(1).to_numpy()
    times = sl.index
    eq = START
    trades = []
    eq_pts = []
    pos = 0
    entry = trail = 0.0
    lots = 1
    entry_i = 0
    for i in range(1, len(sl) - 1):
        if pos != 0:
            if pos > 0:
                trail = max(trail, close[i] - atr_mult * atr[i] if np.isfinite(atr[i]) else trail)
                if low[i] <= trail:
                    exit_px = trail
                    pnl = (exit_px - entry) * MULT * lots - COST * lots
                    eq += pnl
                    trades.append({"pnl": pnl, "month": str(times[i])[:7]})
                    pos = 0
            else:
                trail = min(trail, close[i] + atr_mult * atr[i] if np.isfinite(atr[i]) else trail)
                if high[i] >= trail:
                    exit_px = trail
                    pnl = (entry - exit_px) * MULT * lots - COST * lots
                    eq += pnl
                    trades.append({"pnl": pnl, "month": str(times[i])[:7]})
                    pos = 0
        if pos == 0 and np.isfinite(atr[i]) and atr[i] > 0:
            go_long = close[i] > prior_high[i] and side_mode != "short"
            go_short = close[i] < prior_low[i] and side_mode != "long"
            if go_long or go_short:
                direction = 1 if go_long else -1
                entry = open_[i + 1] + direction * 0.01
                risk = atr_mult * atr[i] * MULT
                lots = int(max(1, min(MAX_LOTS, (0.01 * eq) / max(risk, 1.0))))
                trail = entry - direction * atr_mult * atr[i]
                pos = direction
                entry_i = i + 1
        if i % 96 == 0 or i == len(sl) - 2:
            mtm = eq
            if pos != 0:
                mtm += pos * (close[i] - entry) * MULT * lots
            eq_pts.append((times[i].normalize(), mtm))
    if pos != 0:
        px = close[-1]
        pnl = pos * (px - entry) * MULT * lots - COST * lots
        eq += pnl
        trades.append({"pnl": pnl, "month": str(times[-1])[:7]})
    daily = pd.Series({t: v for t, v in eq_pts}).groupby(level=0).last() if eq_pts else pd.Series(dtype=float)
    return metrics(trades, daily), daily


def main():
    path = Path.home() / "trading_data/kline/sil_1m.csv"
    df = load_15m(path)
    print(f"bars {len(df)} {df.index[0]} {df.index[-1]}", flush=True)
    grid = []
    for lookback in (16, 32, 64):
        for atr_mult in (1.5, 2.5, 4.0):
            for mode in ("both", "long"):
                grid.append((lookback, 14, atr_mult, mode))
    ranked = []
    for lookback, atr_n, atr_mult, mode in grid:
        sel, _ = run(df, lookback, atr_n, atr_mult, mode, "2020-07-01", "2024-12-31")
        sel["cfg"] = {"lookback": lookback, "atr_mult": atr_mult, "mode": mode}
        ranked.append(sel)
        print("SEL", json.dumps(sel, default=lambda o: bool(o) if isinstance(o, np.bool_) else o), flush=True)
    # choose by pre-2025 sharpe, requiring the payoff shape we need is at least attempted
    usable = [r for r in ranked if r.get("trades", 0) >= 50]
    usable.sort(key=lambda r: (r.get("sharpe", -99), r.get("payoff", 0)), reverse=True)
    best = usable[0]
    print("CHOSEN", json.dumps(best["cfg"], default=str), flush=True)
    hold, _ = run(df, best["cfg"]["lookback"], 14, best["cfg"]["atr_mult"], best["cfg"]["mode"],
                  "2025-01-01", "2026-10-02")
    hold["cfg"] = best["cfg"]
    print("HOLDOUT", json.dumps(hold, default=lambda o: bool(o) if isinstance(o, np.bool_) else o), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
