#!/usr/bin/env python3
"""把 1 分钟 OHLCV 转成多模型训练用的多周期特征表（training_data_multitimeframe_*.csv）。

输入 CSV（Tiger 拉取或用户自备都行）至少要有这些列，列名大小写不敏感：
  time    K 线开始时间。ISO 字符串（如 2026-09-01 13:05:00，无时区按 UTC）或毫秒时间戳
  open, high, low, close   价格
  volume  成交量（没有可填 0）
别名也认：datetime/timestamp/date → time，vol → volume。

5 分钟、1 小时、日线由 1 分钟线在本地重采样得到。每根 1 分钟线只拼接在它收盘时
已经收盘的高周期 K 线指标，不会用到当前小时或当日尚未走完的数据。

示例：
  python scripts/build_training_table.py --input ~/trading_data/kline/sil_1m.csv
  python scripts/build_training_table.py --input my_bars.csv --output /tmp/my_table.csv
"""
import argparse
import os
import sys
from datetime import datetime

import numpy as np
import pandas as pd

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

from src.config import data_path  # noqa: E402

_ALIASES = {"datetime": "time", "timestamp": "time", "date": "time", "vol": "volume"}


def load_ohlcv(path):
    df = pd.read_csv(path)
    df.columns = [_ALIASES.get(c.strip().lower(), c.strip().lower()) for c in df.columns]
    missing = [c for c in ("time", "open", "high", "low", "close") if c not in df.columns]
    if missing:
        raise ValueError(f"{path} 缺少列 {missing}；需要 time,open,high,low,close[,volume]")
    if "volume" not in df.columns:
        df["volume"] = 0.0
    t = df["time"]
    if np.issubdtype(t.dtype, np.number):
        df["time"] = pd.to_datetime(t, unit="ms" if t.max() > 1e11 else "s", utc=True)
    else:
        df["time"] = pd.to_datetime(t, utc=True, format="mixed")
    df = df[["time", "open", "high", "low", "close", "volume"]].dropna(subset=["close"])
    df = df.sort_values("time").drop_duplicates("time", keep="last").reset_index(drop=True)
    return df


def _rsi(close, n=14):
    delta = close.diff()
    up = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    down = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = up / down.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(50.0)


def _atr(df, n=14):
    prev = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def indicators(df, suffix):
    out = pd.DataFrame(index=df.index)
    mid = df["close"].rolling(20, min_periods=5).mean()
    std = df["close"].rolling(20, min_periods=5).std()
    upper, lower = mid + 2 * std, mid - 2 * std
    # 样本不足 5 根时没有布林带，用收盘价占位，避免下游把 NaN 当 0
    mid, upper, lower = mid.fillna(df["close"]), upper.fillna(df["close"]), lower.fillna(df["close"])
    width = (upper - lower).replace(0, np.nan)
    out[f"rsi_{suffix}"] = _rsi(df["close"])
    out[f"atr_{suffix}"] = _atr(df)
    out[f"boll_upper_{suffix}"] = upper
    out[f"boll_mid_{suffix}"] = mid
    out[f"boll_lower_{suffix}"] = lower
    out[f"boll_position_{suffix}"] = ((df["close"] - lower) / width).fillna(0.5)
    return out


def resample(df_1m, rule):
    bars = df_1m.set_index("time").resample(rule, label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    ).dropna(subset=["close"])
    bars = bars.reset_index()
    # 这根高周期 K 线收盘、可被使用的时间
    bars["available_at"] = bars["time"] + pd.Timedelta(rule)
    return bars


def higher_tf_features(df_1m, rule, suffix):
    bars = resample(df_1m, rule)
    feats = indicators(bars, suffix)
    feats[f"price_{suffix}"] = bars["close"]
    feats[f"volume_{suffix}"] = bars["volume"]
    prev = bars["close"].shift(1)
    feats[f"trend_{suffix}"] = np.where(bars["close"] > prev * 1.001, 1.0, np.where(bars["close"] < prev * 0.999, 0.0, 0.5))
    if suffix == "1d":
        for n in (5, 10, 20):
            feats[f"ma_{n}d"] = bars["close"].rolling(n, min_periods=1).mean()
    feats["available_at"] = bars["available_at"]
    return feats.sort_values("available_at")


def build_table(df_1m):
    table = pd.DataFrame({"timestamp": df_1m["time"], "price_current": df_1m["close"]})
    table = pd.concat([table, indicators(df_1m, "1m")], axis=1)
    table["volatility_1m"] = df_1m["close"].pct_change().rolling(20, min_periods=5).std().fillna(0.0)
    table["volume_1m"] = df_1m["volume"]
    table["tick_price"] = df_1m["close"]
    table["tick_price_change"] = df_1m["close"].pct_change().fillna(0.0)
    table["tick_volatility"] = 0.0
    table["tick_volume"] = df_1m["volume"]
    table["tick_count"] = 0.0
    table["tick_buy_sell_ratio"] = 0.5

    # 1 分钟线在 time + 1min 收盘，只拼接届时已收盘的高周期 K 线
    table["_close_at"] = df_1m["time"] + pd.Timedelta("1min")
    for rule, suffix in (("5min", "5m"), ("1h", "1h"), ("1D", "1d")):
        feats = higher_tf_features(df_1m, rule, suffix)
        table = pd.merge_asof(
            table.sort_values("_close_at"), feats, left_on="_close_at", right_on="available_at", direction="backward"
        ).drop(columns=["available_at"])
    table = table.drop(columns=["_close_at"])
    table = table.drop(columns=[c for c in ("trend_5m",) if c in table.columns])

    table["grid_lower"] = table["boll_lower_1m"]
    table["grid_upper"] = table["boll_upper_1m"]
    table["current_position"] = 0
    # 开头高周期指标还没有已收盘的 K 线可用，丢掉
    table = table.dropna(subset=["price_1d", "boll_mid_1m"]).reset_index(drop=True)
    return table


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", required=True, help="1 分钟 OHLCV CSV")
    ap.add_argument("--output", help="默认写到数据目录 training_data_multitimeframe_<时间>.csv")
    args = ap.parse_args()

    df = load_ohlcv(os.path.expanduser(args.input))
    gaps = df["time"].diff().dt.total_seconds().div(60)
    if len(df) > 1 and gaps.median() > 1.5:
        print(f"⚠️ 输入看起来不是 1 分钟线（中位间隔 {gaps.median():.1f} 分钟），指标周期会不对")
    table = build_table(df)
    out = args.output or data_path(f"training_data_multitimeframe_{datetime.now():%Y%m%d_%H%M%S}.csv")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    table.to_csv(out, index=False)
    print(f"输入 {len(df)} 根 1 分钟线（{df['time'].iloc[0]} ~ {df['time'].iloc[-1]}）")
    print(f"输出 {len(table)} 行 × {table.shape[1]} 列 -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
