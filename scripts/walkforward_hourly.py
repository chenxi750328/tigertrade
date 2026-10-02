#!/usr/bin/env python3
"""小时线趋势策略的逐月滚动检验（样本外）。

信号：过去 lookback 根收益率突破其近 window 根历史分位（高于 1-q 做多，低于 q 做空；direction=-1 时反向做），
下一根收盘价进场，持有 hold 根或触发 stop_atr×ATR 止损出场。
每个自然月开始时只用此前 train_months 个月的数据在参数网格里选（扣成本后）夏普最高的一组，再用于当月。
仓位按风险定：每笔止损亏损约为当时权益的 risk 比例，复利计算；计入手续费与滑点。

输入：1 分钟或小时 OHLCV CSV（time,open,high,low,close[,volume]），非小时线会先重采样。
示例：
  python scripts/walkforward_hourly.py --csv ~/trading_data/kline/sil_1m.csv --out /tmp/wf.json
"""
import argparse
import itertools
import json
import math
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

from scripts.build_training_table import load_ohlcv  # noqa: E402

GRIDS = {
    "small": list(itertools.product((24, 48, 72), (24, 48, 72), (0.15, 0.2, 0.3), (1.5, 2.5, 4.0), (1,))),
    # 含反转（direction=-1）和周级别周期
    "wide": list(itertools.product((24, 72, 168, 336), (24, 72, 168), (0.1, 0.2, 0.3), (2.0, 4.0, 8.0), (1, -1))),
}


def to_hourly(df):
    if df["time"].diff().median() >= pd.Timedelta("55min"):
        return df.reset_index(drop=True)
    h = df.set_index("time").resample("1h", label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}).dropna(subset=["close"])
    return h.reset_index()


class Backtester:
    def __init__(self, df, multiplier, tick, fee, slip_ticks, window):
        self.df = df
        self.t = df["time"].to_numpy()
        self.c = df["close"].to_numpy(float)
        self.h = df["high"].to_numpy(float)
        self.l = df["low"].to_numpy(float)
        prev = np.roll(self.c, 1)
        tr = np.maximum(self.h - self.l, np.maximum(np.abs(self.h - prev), np.abs(self.l - prev)))
        self.atr = pd.Series(tr).rolling(24, min_periods=12).mean().to_numpy()
        self.mult, self.cost_per_contract = multiplier, 2 * (fee + slip_ticks * tick * multiplier)
        self.window = window
        self._sig = {}

    def signal(self, lookback, q):
        key = (lookback, q)
        if key not in self._sig:
            past = pd.Series(self.c).pct_change(lookback)
            hist = past.shift(1)
            lo = hist.rolling(self.window, min_periods=200).quantile(q)
            hi = hist.rolling(self.window, min_periods=200).quantile(1 - q)
            sig = np.where(past >= hi, 1, np.where(past <= lo, -1, 0))
            sig[~np.isfinite(lo.to_numpy())] = 0
            self._sig[key] = sig
        return self._sig[key]

    def run(self, params, start_i, end_i, equity, risk, max_contracts):
        """返回 (trades, equity)。trades: (entry_time, pnl, equity_before)。"""
        lookback, hold, q, stop_atr, direction = params
        sig = self.signal(lookback, q) * direction
        c, h, l, atr = self.c, self.h, self.l, self.atr
        trades, k = [], start_i
        while k < end_i - 2:
            side = sig[k]
            if side == 0 or not np.isfinite(atr[k]) or atr[k] <= 0:
                k += 1
                continue
            entry_i = k + 1
            entry = c[entry_i]
            stop_dist = stop_atr * atr[k]
            contracts = int(min(max_contracts, (equity * risk) // (stop_dist * self.mult)))
            if contracts < 1:
                k += 1
                continue
            stop = entry - side * stop_dist
            exit_i = min(entry_i + hold, end_i - 1)
            exit_px = c[exit_i]
            for j in range(entry_i + 1, exit_i + 1):
                if side > 0 and l[j] <= stop:
                    exit_i, exit_px = j, stop
                    break
                if side < 0 and h[j] >= stop:
                    exit_i, exit_px = j, stop
                    break
            pnl = side * (exit_px - entry) * self.mult * contracts - self.cost_per_contract * contracts
            trades.append((self.t[entry_i], pnl, equity))
            equity += pnl
            k = exit_i
        return trades, equity


def sharpe_of(trades):
    if len(trades) < 5:
        return -1e9
    r = np.array([p / e for _, p, e in trades])
    return r.mean() / (r.std() + 1e-12) * math.sqrt(len(r))


def summarize(trades, month_index, start_equity):
    if not trades:
        return {"trades": 0}
    pnl = np.array([p for _, p, _ in trades])
    eq = start_equity + np.cumsum(pnl)
    peak = np.maximum.accumulate(np.concatenate([[start_equity], eq]))[1:]
    times = pd.DatetimeIndex([pd.Timestamp(t) for t, _, _ in trades])
    eq_s = pd.Series(eq, index=times)
    month_end_eq = eq_s.resample("ME").last().reindex(month_index).ffill().fillna(start_equity)
    month_start_eq = month_end_eq.shift(1).fillna(start_equity)
    monthly = (month_end_eq - month_start_eq) / month_start_eq
    wins, losses = pnl[pnl > 0], pnl[pnl < 0]
    return {
        "trades": int(len(pnl)),
        "win_rate": round(float((pnl > 0).mean()), 4),
        "payoff": round(float(wins.mean() / abs(losses.mean())), 3) if len(wins) and len(losses) else 0.0,
        "max_drawdown": round(float(((peak - eq) / peak).max()), 4),
        "sharpe_monthly_annualized": round(float(monthly.mean() / monthly.std() * math.sqrt(12)), 3) if monthly.std() > 0 else 0.0,
        "avg_monthly_pct": round(float(monthly.mean() * 100), 3),
        "median_monthly_pct": round(float(monthly.median() * 100), 3),
        "months_ge_5pct": int((monthly >= 0.05).sum()),
        "months_negative": int((monthly < 0).sum()),
        "months": int(len(monthly)),
        "total_return_pct": round(float((eq[-1] - start_equity) / start_equity * 100), 2),
        "monthly_pct": {str(k.date()): round(float(v * 100), 2) for k, v in monthly.items()},
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--csv", required=True)
    ap.add_argument("--out", default="/tmp/walkforward_hourly.json")
    ap.add_argument("--start-equity", type=float, default=100_000.0)
    ap.add_argument("--risk", type=float, default=0.01, help="每笔止损亏损占权益比例")
    ap.add_argument("--max-contracts", type=int, default=10)
    ap.add_argument("--multiplier", type=float, default=1000.0)
    ap.add_argument("--tick", type=float, default=0.005)
    ap.add_argument("--fee", type=float, default=2.5, help="单边每手手续费（美元）")
    ap.add_argument("--slip-ticks", type=float, default=1.0, help="单边滑点（跳）")
    ap.add_argument("--window", type=int, default=2000, help="分位数参考窗口（小时线根数）")
    ap.add_argument("--train-months", type=int, default=12)
    ap.add_argument("--grid", choices=list(GRIDS), default="wide")
    ap.add_argument("--direction", type=int, choices=[1, -1], help="只用顺势(1)或反转(-1)")
    ap.add_argument("--from", dest="from_", help="样本外起始月，如 2022-01-01")
    args = ap.parse_args()

    df = to_hourly(load_ohlcv(os.path.expanduser(args.csv)))
    bt = Backtester(df, args.multiplier, args.tick, args.fee, args.slip_ticks, args.window)
    first = df["time"].iloc[0].normalize() + pd.DateOffset(months=args.train_months) + pd.offsets.MonthBegin(1)
    if args.from_:
        first = max(first, pd.Timestamp(args.from_, tz="UTC"))
    month_starts = pd.date_range(first, df["time"].iloc[-1], freq="MS")

    equity, all_trades, picks = args.start_equity, [], {}
    for m0 in month_starts:
        m1 = m0 + pd.offsets.MonthBegin(1)
        t0 = m0 - pd.DateOffset(months=args.train_months)
        tr_s, start_i = int(df["time"].searchsorted(t0)), int(df["time"].searchsorted(m0))
        end_i = int(df["time"].searchsorted(m1))
        if start_i >= len(df) - 2:
            break
        best, best_s = None, -1e18
        grid = [g for g in GRIDS[args.grid] if args.direction is None or g[-1] == args.direction]
        for p in grid:
            s = sharpe_of(bt.run(p, tr_s, start_i, args.start_equity, args.risk, args.max_contracts)[0])
            if s > best_s:
                best, best_s = p, s
        trades, equity = bt.run(best, start_i, min(end_i, len(df)), equity, args.risk, args.max_contracts)
        picks[str(m0.date())] = {"params": best, "in_sample_sharpe": round(best_s, 3), "trades": len(trades),
                                 "equity_end": round(equity, 2)}
        all_trades.extend(trades)

    month_index = pd.DatetimeIndex([m + pd.offsets.MonthEnd(0) for m in month_starts])
    result = {"csv": args.csv, "args": {k: v for k, v in vars(args).items() if k != "csv"},
              "out_of_sample": summarize(all_trades, month_index, args.start_equity), "picks": picks}
    Path(args.out).write_text(json.dumps(result, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    oos = result["out_of_sample"]
    print(json.dumps({k: v for k, v in oos.items() if k != "monthly_pct"}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
