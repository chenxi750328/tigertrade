#!/usr/bin/env python3
"""从 Tiger 拉期货 K 线历史，输出训练用标准 CSV。

输出列：time(UTC, ISO), open, high, low, close, volume, symbol
默认拉主力连续合约（如 SILmain）。Tiger 对已到期的单个合约只保留最后 1 根分钟线，
所以要长历史请用主力连续；指定多个合约时按时间拼接，同一时刻保留成交量大的那个。
接口限流 60 次/分钟，每页 1000 根，1 分钟线一年约 6~7 分钟拉完。

示例：
  python scripts/fetch_kline_history.py --period 1min --begin 2025-10-01 --out ~/trading_data/kline/sil_1m.csv
  python scripts/fetch_kline_history.py --symbols SIL2612,SIL2703 --period 60min --out /tmp/sil_60m.csv
"""
import argparse
import os
import re
import sys
import time
from datetime import datetime, timezone

import pandas as pd

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

from src.config import TradingConfig  # noqa: E402

def _to_ms(s):
    if s is None:
        return None
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def fetch_symbol(qc, symbol, period, begin_ms, end_ms, page_limit=1000, max_pages=2000):
    from tigeropen.common.consts import BarPeriod

    bar_period = {
        "1min": BarPeriod.ONE_MINUTE, "5min": BarPeriod.FIVE_MINUTES, "15min": BarPeriod.FIFTEEN_MINUTES,
        "30min": BarPeriod.HALF_HOUR, "60min": BarPeriod.ONE_HOUR, "day": BarPeriod.DAY,
    }[period]
    frames, token = [], None
    for page in range(max_pages):
        if page and page % 100 == 0:
            print(f"  {symbol}: {page} 页, {sum(len(f) for f in frames)} 根", flush=True)
        # 带 page_token 翻页时 begin/end 必须与首页保持一致
        df = qc.get_future_bars(
            [symbol], period=bar_period, begin_time=begin_ms, end_time=end_ms,
            limit=page_limit, page_token=token,
        )
        if df is None or len(df) == 0:
            break
        frames.append(df)
        token = df["next_page_token"].iloc[-1] if "next_page_token" in df.columns else None
        if not token or (isinstance(token, float) and pd.isna(token)):
            break
        time.sleep(1.1)
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True)
    df["time"] = pd.to_datetime(df["time"], unit="ms", utc=True)
    df["symbol"] = symbol
    return df[["time", "open", "high", "low", "close", "volume", "symbol"]]


def stitch(frames):
    """多合约拼接：同一时刻保留成交量最大的合约。"""
    df = pd.concat([f for f in frames if len(f)], ignore_index=True)
    if df.empty:
        return df
    df = df.sort_values(["time", "volume"]).drop_duplicates("time", keep="last")
    return df.sort_values("time").reset_index(drop=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", help="逗号分隔的合约代码，如 SILmain 或 SIL2612,SIL2703；默认取 config 当前品种的主力连续（如 SILmain）")
    ap.add_argument("--period", default="1min", choices=["1min", "5min", "15min", "30min", "60min", "day"])
    ap.add_argument("--begin", help="起始时间 ISO，如 2025-10-01；默认不限")
    ap.add_argument("--end", help="结束时间 ISO；默认现在")
    ap.add_argument("--config", default=os.path.join(REPO_ROOT, "openapicfg_dem"), help="Tiger 配置目录")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    from tigeropen.quote.quote_client import QuoteClient
    from tigeropen.tiger_open_config import TigerOpenClientConfig

    qc = QuoteClient(TigerOpenClientConfig(props_path=args.config))
    base = re.match(r"^[A-Za-z]+", TradingConfig.SYMBOL_SHORT).group(0)
    symbols = args.symbols.split(",") if args.symbols else [f"{base}main"]
    begin_ms = _to_ms(args.begin) or _to_ms("2000-01-01")
    end_ms = _to_ms(args.end) or int(time.time() * 1000)

    frames = []
    for sym in symbols:
        try:
            df = fetch_symbol(qc, sym, args.period, begin_ms, end_ms)
        except Exception as e:  # 单个合约失败不影响其它
            print(f"{sym}: 拉取失败 {e}")
            continue
        if len(df):
            print(f"{sym}: {len(df)} 根, {df['time'].iloc[0]} ~ {df['time'].iloc[-1]}")
        else:
            print(f"{sym}: 无数据")
        frames.append(df)

    out = stitch(frames)
    if out.empty:
        print("没有拉到任何数据")
        return 1
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    out.to_csv(args.out, index=False)
    print(f"写出 {len(out)} 行 -> {args.out}（{out['time'].iloc[0]} ~ {out['time'].iloc[-1]}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
