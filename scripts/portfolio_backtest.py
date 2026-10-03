#!/usr/bin/env python3
"""多品种期货组合回测（日线，固定参数，无逐月挑选）。

信号（每个品种）：
  trend   三组 EWMA 差（8/32、16/64、32/128 日）除以价格波动，截断到 ±2 后平均
  revert  过去 5 日收益的反向，按波动标准化
仓位：品种权重 = 信号 × (目标波动 / 品种年化波动) / 品种数，整个组合再按过去 60 日实现波动缩放到 --target-vol。
信号只用 t 日收盘及以前数据，赚 t+1 日收益；换手按 --cost-bps 扣成本。
输入：目录下每个品种一个 CSV（time,open,high,low,close[,volume]，小时线或日线均可）。

示例：
  python scripts/portfolio_backtest.py --dir ~/trading_data/kline/60m --target-vol 0.25
"""
import argparse
import glob
import json
import math
import os
import sys

import numpy as np
import pandas as pd

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

from scripts.build_training_table import load_ohlcv  # noqa: E402


def load_daily_closes(directory, symbols=None):
    closes = {}
    for path in sorted(glob.glob(os.path.join(os.path.expanduser(directory), "*.csv"))):
        sym = os.path.splitext(os.path.basename(path))[0]
        if symbols and sym not in symbols:
            continue
        df = load_ohlcv(path)
        closes[sym] = df.set_index("time")["close"].resample("1D").last()
    px = pd.DataFrame(closes).dropna(how="all")
    return px[px.index.dayofweek < 5]


def roll_mask(px, rolls_dir):
    """主力连续换月当日与次日为 True（未复权的换月跳空不是真实收益）。"""
    mask = pd.DataFrame(False, index=px.index, columns=px.columns)
    if not rolls_dir or not os.path.isdir(rolls_dir):
        return mask
    for sym in px.columns:
        path = os.path.join(rolls_dir, f"{sym}.csv")
        if not os.path.exists(path):
            continue
        r = pd.read_csv(path).dropna(subset=["refer_contract_code"])
        r["time"] = pd.to_datetime(r["time"], utc=True, format="mixed")
        r = r.sort_values("time")
        days = r.loc[r["refer_contract_code"] != r["refer_contract_code"].shift(), "time"].iloc[1:]
        days = pd.DatetimeIndex(days.dt.normalize())
        for d in list(days) + list(days + pd.offsets.BDay(1)):
            if d in mask.index:
                mask.loc[d, sym] = True
    return mask


def clean_returns(px, rolls_dir=None, jump=0.15):
    r = px.pct_change(fill_method=None)
    r = r.mask(roll_mask(px, rolls_dir), 0.0)
    # 兜底：仍有单日超过 jump 的跳空也置 0
    return r.mask(r.abs() > jump, 0.0)


def trend_signal(px, vol_px):
    sig = []
    for fast, slow in ((8, 32), (16, 64), (32, 128)):
        raw = (px.ewm(span=fast).mean() - px.ewm(span=slow).mean()) / vol_px
        scale = 10.0 / raw.abs().expanding(min_periods=250).mean()
        sig.append((raw * scale).clip(-20, 20) / 10)
    return sum(sig) / len(sig)


def revert_signal(ret, vol):
    raw = -ret.rolling(5).sum() / (vol * math.sqrt(5))
    return raw.clip(-2, 2)


def backtest(px, sleeves, target_vol, cost_bps, inst_vol_target=0.2, rolls_dir=None):
    ret = clean_returns(px, rolls_dir)
    # 价格序列也用干净收益重建，避免换月跳空污染趋势信号
    px = (1 + ret.fillna(0)).cumprod().where(px.notna())
    vol = ret.ewm(span=35, min_periods=60).std()
    ann_vol = vol * math.sqrt(256)
    vol_px = vol * px
    fc = {"trend": trend_signal(px, vol_px), "revert": revert_signal(ret, vol)}
    forecast = sum(fc[s] * w for s, w in sleeves.items())
    n_live = px.notna().sum(axis=1).clip(lower=1)
    w = forecast.mul(inst_vol_target / ann_vol).div(n_live, axis=0).fillna(0.0)
    raw_pnl = (w.shift(1) * ret).sum(axis=1)
    realized = raw_pnl.rolling(60, min_periods=60).std().shift(1) * math.sqrt(256)
    lev = (target_vol / realized).clip(upper=10).fillna(0.0)
    w_scaled = w.mul(lev, axis=0)
    turnover = w_scaled.diff().abs().sum(axis=1)
    pnl = (w_scaled.shift(1) * ret).sum(axis=1) - turnover.shift(1).fillna(0) * cost_bps / 1e4
    return pnl, w_scaled


def summarize(pnl, start):
    pnl = pnl[pnl.index >= start]
    eq = (1 + pnl).cumprod()
    dd = float((1 - eq / eq.cummax()).max())
    monthly = eq.resample("ME").last().pct_change().dropna()
    first = eq.resample("ME").last().iloc[0] / 1 - 1
    monthly = pd.concat([pd.Series([first], index=[monthly.index[0] - pd.offsets.MonthEnd(1)]), monthly])
    daily_sharpe = pnl.mean() / pnl.std() * math.sqrt(256) if pnl.std() > 0 else 0.0
    mpos, mneg = monthly[monthly > 0], monthly[monthly < 0]
    return {
        "sharpe_daily_annualized": round(float(daily_sharpe), 3),
        "sharpe_monthly_annualized": round(float(monthly.mean() / monthly.std() * math.sqrt(12)), 3),
        "cagr_pct": round(float((eq.iloc[-1] ** (256 / len(eq)) - 1) * 100), 2),
        "avg_monthly_pct": round(float(monthly.mean() * 100), 3),
        "median_monthly_pct": round(float(monthly.median() * 100), 3),
        "monthly_win_rate": round(float((monthly > 0).mean()), 3),
        "monthly_payoff": round(float(mpos.mean() / abs(mneg.mean())), 3) if len(mpos) and len(mneg) else 0.0,
        "months_ge_5pct": int((monthly >= 0.05).sum()),
        "months": int(len(monthly)),
        "max_drawdown": round(dd, 4),
        "monthly_pct": {str(k.date()): round(float(v * 100), 2) for k, v in monthly.items()},
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", required=True)
    ap.add_argument("--symbols", help="逗号分隔，默认目录下全部")
    ap.add_argument("--trend", type=float, default=1.0, help="趋势信号权重")
    ap.add_argument("--revert", type=float, default=0.0, help="反转信号权重")
    ap.add_argument("--target-vol", type=float, default=0.25)
    ap.add_argument("--cost-bps", type=float, default=3.0, help="每单位名义换手成本（基点）")
    ap.add_argument("--rolls-dir", help="换月记录目录，默认 <dir>/rolls")
    ap.add_argument("--start", default="2021-08-01")
    ap.add_argument("--out")
    args = ap.parse_args()

    px = load_daily_closes(args.dir, args.symbols.split(",") if args.symbols else None)
    sleeves = {k: v for k, v in (("trend", args.trend), ("revert", args.revert)) if v}
    rolls_dir = os.path.expanduser(args.rolls_dir or os.path.join(args.dir, "rolls"))
    pnl, _ = backtest(px, sleeves, args.target_vol, args.cost_bps, rolls_dir=rolls_dir)
    res = summarize(pnl, pd.Timestamp(args.start, tz="UTC"))
    res["symbols"] = list(px.columns)
    res["args"] = vars(args)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=2)
    print(json.dumps({k: v for k, v in res.items() if k not in ("monthly_pct", "args")}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
