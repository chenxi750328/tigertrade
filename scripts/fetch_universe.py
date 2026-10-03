#!/usr/bin/env python3
"""Fetch daily history for a BROAD, heterogeneous futures universe from Tiger.

The original 15-name panel (metals/energy/grains/indices/rates) shares too many common drivers
to give a cross-sectional model anything to differentiate on. This pulls a wider set spanning
FX, crypto, volatility, European rates/equity and Asian indices, so cross-sectional tests are
run on assets whose drivers genuinely differ.

Output: <out>/<SYMBOL>main.csv with columns time,open,high,low,close,volume,symbol
"""
import argparse
import os
import sys
import time
from datetime import datetime, timezone

import pandas as pd

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

UNIVERSE = [
    # FX futures
    "EURmain", "AUDmain", "CADmain", "CHFmain", "NZDmain", "MXPmain", "MJYmain", "MEURmain",
    # crypto
    "MBTmain", "METHmain",
    # volatility
    "VIXmain", "FVSmain",
    # rates (US curve + Europe)
    "ZTmain", "ZFmain", "ZNmain", "TNmain", "ZBmain", "UBmain",
    "FGBSmain", "FGBMmain", "FGBLmain", "FGBXmain",
    # equity indices
    "ESmain", "NQmain", "RTYmain", "YMmain", "MESmain",
    "FDAXmain", "FESXmain", "FDXMmain", "NKmain", "NK225MCmain",
    # metals
    "GCmain", "SILmain", "HGmain", "PLmain", "PAmain", "MGCmain", "ALImain", "MHGmain",
    # energy
    "CLmain", "NGmain", "RBmain", "HOmain", "BZmain", "QMmain", "MCLmain",
    # agriculture + livestock
    "ZCmain", "ZSmain", "ZWmain", "ZMmain", "ZLmain", "ZOmain", "KEmain", "HEmain",
]


def to_ms(s):
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def fetch(qc, symbol, begin_ms, end_ms):
    from tigeropen.common.consts import BarPeriod
    frames, token = [], None
    for _ in range(60):
        df = qc.get_future_bars([symbol], period=BarPeriod.DAY, begin_time=begin_ms,
                                end_time=end_ms, limit=1000, page_token=token)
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.expanduser("~/trading_data/kline/1d_wide"))
    ap.add_argument("--symbols", default=",".join(UNIVERSE))
    ap.add_argument("--begin", default="2000-01-01")
    ap.add_argument("--config", default=os.path.join(REPO_ROOT, "openapicfg_dem"))
    ap.add_argument("--skip-existing", action="store_true")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    rolls_src = os.path.expanduser("~/trading_data/kline/1d/rolls")
    rolls_dst = os.path.join(a.out, "rolls")
    os.makedirs(rolls_dst, exist_ok=True)
    if os.path.isdir(rolls_src):
        for f in os.listdir(rolls_src):
            d = os.path.join(rolls_dst, f)
            if not os.path.exists(d):
                try:
                    os.link(os.path.join(rolls_src, f), d)
                except OSError:
                    pass

    from tigeropen.quote.quote_client import QuoteClient
    from tigeropen.tiger_open_config import TigerOpenClientConfig
    qc = QuoteClient(TigerOpenClientConfig(props_path=a.config))
    begin, end = to_ms(a.begin), int(time.time() * 1000)
    ok = fail = 0
    for i, s in enumerate(a.symbols.split(","), 1):
        s = s.strip()
        dest = os.path.join(a.out, s + ".csv")
        if a.skip_existing and os.path.exists(dest):
            continue
        df = pd.DataFrame()
        for attempt in range(6):
            try:
                df = fetch(qc, s, begin, end)
                break
            except Exception as e:
                msg = str(e)
                if "rate limit" in msg or "limiting" in msg:
                    wait = 20 + 15 * attempt
                    print(f"[{i}] {s}: rate limited, wait {wait}s", flush=True)
                    time.sleep(wait)
                    continue
                print(f"[{i}] {s}: ERR {msg[:70]}", flush=True)
                break
        if len(df) < 300:
            print(f"[{i}] {s}: only {len(df)} bars, skip", flush=True)
            fail += 1
            continue
        df.to_csv(dest, index=False)
        print(f"[{i}] {s}: {len(df)} bars {df['time'].iloc[0].date()}..{df['time'].iloc[-1].date()}",
              flush=True)
        ok += 1
        time.sleep(5)
    print(f"done: {ok} ok, {fail} failed -> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
