#!/usr/bin/env python3
"""SIL2612 小时线趋势策略的逐月滚动检验。

每个自然月开始时，只用此前的数据在参数网格里选夏普最高的一组，再用这组在当月交易。
信号用当根收盘及之前的价格，下一根开盘价成交（这里用下一根收盘近似，数据只有 OHLC 小时线）。
"""
import argparse
import itertools
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

MULTIPLIER = 1000.0
START_EQUITY = 100_000.0


def simulate(df, lookback, hold, q, stop_atr, contracts, start_i, end_i):
    c = df["close"].to_numpy()
    h = df["high"].to_numpy()
    lo = df["low"].to_numpy()
    tr = np.maximum(h - lo, np.abs(h - np.roll(c, 1)))
    atr = pd.Series(tr).rolling(24, min_periods=12).mean().to_numpy()
    past = pd.Series(c).pct_change(lookback).to_numpy()
    trades = []
    k = start_i
    while k < end_i - 2:
        hist = past[lookback:k]
        hist = hist[np.isfinite(hist)]
        if len(hist) < 200 or not np.isfinite(past[k]) or not np.isfinite(atr[k]):
            k += 1
            continue
        lo_q, hi_q = np.quantile(hist, [q, 1 - q])
        if past[k] >= hi_q:
            side = 1
        elif past[k] <= lo_q:
            side = -1
        else:
            k += 1
            continue
        entry_i = k + 1
        entry = c[entry_i]
        stop = entry - side * stop_atr * atr[k]
        exit_i = min(entry_i + hold, end_i - 1)
        exit_px = c[exit_i]
        for j in range(entry_i + 1, exit_i + 1):
            if side > 0 and lo[j] <= stop:
                exit_i, exit_px = j, stop
                break
            if side < 0 and h[j] >= stop:
                exit_i, exit_px = j, stop
                break
        trades.append((df["time"].iloc[entry_i], side * (exit_px - entry) * MULTIPLIER * contracts))
        k = exit_i
    return trades


def score(trades):
    if len(trades) < 3:
        return -1e9
    pn = np.array([p for _, p in trades])
    return pn.mean() / (pn.std() + 1e-9) * math.sqrt(len(pn))


def stats(trades, months):
    pn = np.array([p for _, p in trades], dtype=float)
    if len(pn) == 0:
        return {}
    eq = START_EQUITY + np.cumsum(pn)
    peak = np.maximum.accumulate(np.concatenate([[START_EQUITY], eq]))[1:]
    dd = float(((peak - eq) / peak).max())
    wins, losses = pn[pn > 0], pn[pn < 0]
    s = pd.Series(pn, index=pd.DatetimeIndex([t for t, _ in trades]))
    monthly = s.resample("ME").sum().reindex(months, fill_value=0.0) / START_EQUITY * 100
    mret = monthly / 100
    return {
        "trades": int(len(pn)),
        "win_rate": float((pn > 0).mean()),
        "payoff": float(wins.mean() / abs(losses.mean())) if len(wins) and len(losses) else 0.0,
        "max_drawdown": dd,
        "sharpe_monthly_annualized": float(mret.mean() / mret.std() * math.sqrt(12)) if mret.std() > 0 else 0.0,
        "total_return_pct": float((eq[-1] - START_EQUITY) / START_EQUITY * 100),
        "monthly_pct": {str(k.date()): round(float(v), 2) for k, v in monthly.items()},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default="/tmp/sil2612_60m.csv")
    ap.add_argument("--contracts", type=int, default=4)
    ap.add_argument("--out", default="/tmp/walkforward_hourly_sil2612.json")
    args = ap.parse_args()

    df = pd.read_csv(args.csv, parse_dates=["time"]).sort_values("time").reset_index(drop=True)
    grid = list(itertools.product((24, 48, 72), (24, 48, 72), (0.15, 0.2, 0.3), (1.5, 2.5, 4.0)))
    month_starts = pd.date_range(df["time"].iloc[0].normalize() + pd.offsets.MonthBegin(2),
                                 df["time"].iloc[-1], freq="MS", tz="UTC")
    all_trades, picks = [], {}
    for m0 in month_starts:
        m1 = m0 + pd.offsets.MonthBegin(1)
        start_i = int(df["time"].searchsorted(m0))
        end_i = int(df["time"].searchsorted(m1))
        if start_i < 300 or start_i >= len(df) - 2:
            continue
        best, best_s = None, -1e18
        for lb, hold, q, st in grid:
            s = score(simulate(df, lb, hold, q, st, 1, 300, start_i))
            if s > best_s:
                best, best_s = (lb, hold, q, st), s
        lb, hold, q, st = best
        month_trades = simulate(df, lb, hold, q, st, args.contracts, start_i, min(end_i, len(df)))
        picks[str(m0.date())] = {"lookback": lb, "hold": hold, "quantile": q, "stop_atr": st,
                                 "in_sample_score": round(best_s, 3), "trades": len(month_trades)}
        all_trades.extend(month_trades)
    months = pd.DatetimeIndex([m + pd.offsets.MonthEnd(0) for m in month_starts])
    result = {"csv": args.csv, "contracts": args.contracts, "picks": picks, "out_of_sample": stats(all_trades, months)}
    Path(args.out).write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
