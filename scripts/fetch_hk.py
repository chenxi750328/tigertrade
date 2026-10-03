#!/usr/bin/env python3
"""Fetch daily history for a liquid HK equity universe.

The DEMO account is actually entitled to HK equity data (L2 depth, ticks, 1000 kline calls),
so HK is where we can both backtest and forward-collect. This pulls daily bars for a liquidity
candidate set (low tickers + large caps) with page-threading and quota-aware backoff.

Output <out>/<sym>.csv  columns time,open,high,low,close,volume,amount
"""
import argparse
import os
import sys
import time

import pandas as pd

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

LOW = [f"{i:05d}" for i in range(1, 101)]
BIG = """
00700 00981 00939 01398 03690 09988 09618 02318 00941 00883 00857 00386 01299 00005 00016
01810 02020 02331 01113 00027 01928 01044 00291 02382 00002 00003 00006 00011 00012 00017
00019 00066 00101 00175 00267 00288 00388 00762 00788 00868 00960 01093 01099 01109 01177
01211 01288 01378 01658 01766 01876 01898 01919 01997 02007 02018 02269 02313 02319 02359
02388 02628 02688 03328 03988 06862 06808 02333 01209 06618 09961 09888 01024 03888 03866
00268 06690 01193 00285 01929 00881 02342 02899 01772 06865 03323 00293 00230 00303 00992
00968 00992 01299 02600 02883 03333 03993 06098 09633 09668 09863 09926 09992 09896 01268
""".split()
CAND = sorted(set(LOW + BIG))


def page_all(qc, sym, begin_ms, max_pages=6):
    from tigeropen.common.consts import BarPeriod
    frames, token = [], None
    for _ in range(max_pages):
        df = qc.get_bars([sym], period=BarPeriod.DAY, begin_time=begin_ms, end_time=-1,
                         limit=1000, page_token=token)
        if df is None or len(df) == 0:
            break
        frames.append(df)
        token = df["next_page_token"].iloc[-1] if "next_page_token" in df.columns else None
        if token is None or (isinstance(token, float) and pd.isna(token)) or token == "":
            break
        time.sleep(0.8)
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True)
    df["time"] = pd.to_datetime(df["time"], unit="ms", utc=True)
    return df.drop_duplicates("time").sort_values("time")[
        ["time", "open", "high", "low", "close", "volume", "amount"]]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.expanduser("~/trading_data/hk/1d"))
    ap.add_argument("--symbols", default=",".join(CAND))
    ap.add_argument("--begin", default="2013-01-01")
    ap.add_argument("--config", default=os.path.join(REPO_ROOT, "openapicfg_dem"))
    ap.add_argument("--skip-existing", action="store_true")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    from tigeropen.quote.quote_client import QuoteClient
    from tigeropen.tiger_open_config import TigerOpenClientConfig
    qc = QuoteClient(TigerOpenClientConfig(props_path=a.config))
    begin = int(pd.Timestamp(a.begin, tz="UTC").timestamp() * 1000)
    ok = fail = 0
    for i, sym in enumerate(a.symbols.split(","), 1):
        sym = sym.strip()
        if not sym:
            continue
        dest = os.path.join(a.out, sym + ".csv")
        if a.skip_existing and os.path.exists(dest):
            continue
        df = pd.DataFrame()
        for attempt in range(6):
            try:
                df = page_all(qc, sym, begin)
                break
            except Exception as e:
                m = str(e)
                if "rate limit" in m or "limit" in m or "quota" in m or "assessment" in m:
                    wait = 30 + 20 * attempt
                    print(f"[{i}] {sym}: throttled, wait {wait}s", flush=True)
                    time.sleep(wait)
                    continue
                print(f"[{i}] {sym}: ERR {m[:70]}", flush=True)
                break
        if len(df) < 250:
            fail += 1
            continue
        df.to_csv(dest, index=False)
        print(f"[{i}] {sym}: {len(df)} bars {df['time'].iloc[0].date()}..{df['time'].iloc[-1].date()}",
              flush=True)
        ok += 1
        time.sleep(1.0)
    print(f"done: {ok} ok, {fail} skipped -> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
