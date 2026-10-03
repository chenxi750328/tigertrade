#!/usr/bin/env python3
"""Forward collector for HK equity ORDER FLOW -- the one genuinely new, permission-reachable
dimension. The DEMO account has HK L2 depth and trade ticks (active buy/sell direction), which
US futures do not.

Every interval it snapshots the 10-level book and pulls new ticks (incremental via tick index),
then writes per-symbol rows to <out>/<sym>/<date>.csv:

  snapshot_ts, last, bid1, ask1, spread_bp, bid_vol, ask_vol, imb_l1, imb_l5, imb_l10,
  microprice, tick_n, buy_vol, sell_vol, tick_imb, large_buy, large_sell, vwap

Run during HK session, e.g. every minute:
  * 1-8 * * 1-5  cd /home/cx/tigertrade && scripts/hk_orderflow_collect.py --interval 55 --loops 60
"""
import argparse
import os
import sys
import time
from datetime import datetime, timezone

import pandas as pd

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

DEFAULT_SYMS = ["00700", "00981", "09988", "03690", "02318", "00388", "01299", "00005",
                "00939", "01398", "01810", "01211"]


def book_features(depth):
    asks = depth.get("asks") or []
    bids = depth.get("bids") or []
    if not asks or not bids:
        return None
    last = (bids[0][0] + asks[0][0]) / 2.0
    bv = [float(x[1]) for x in bids]
    av = [float(x[1]) for x in asks]

    def imb(k):
        b, a = sum(bv[:k]), sum(av[:k])
        return (b - a) / (b + a) if (b + a) > 0 else 0.0

    bid_notional = sum(bids[i][0] * bids[i][1] for i in range(len(bids)))
    ask_notional = sum(asks[i][0] * asks[i][1] for i in range(len(asks)))
    mp = (bid_notional + ask_notional) / (sum(bv) + sum(av)) if (sum(bv) + sum(av)) > 0 else last
    spread_bp = (asks[0][0] - bids[0][0]) / last * 1e4 if last else 0.0
    return dict(last=last, bid1=bids[0][0], ask1=asks[0][0], spread_bp=spread_bp,
                bid_vol=sum(bv), ask_vol=sum(av), imb_l1=imb(1), imb_l5=imb(5), imb_l10=imb(10),
                microprice=mp)


def tick_features(ticks, large_qty):
    if ticks is None or len(ticks) == 0:
        return dict(tick_n=0, buy_vol=0.0, sell_vol=0.0, tick_imb=0.0, large_buy=0.0,
                    large_sell=0.0, vwap=float("nan"))
    vol = ticks["volume"].astype(float)
    d = ticks["direction"].astype(str)
    price = ticks["price"].astype(float)
    buy = vol[(d == "+")].sum()
    sell = vol[(d == "-")].sum()
    large = vol >= large_qty
    lb = vol[(large) & (d == "+")].sum()
    ls = vol[(large) & (d == "-")].sum()
    tot = buy + sell
    return dict(tick_n=int(len(ticks)), buy_vol=float(buy), sell_vol=float(sell),
                tick_imb=float((buy - sell) / tot if tot > 0 else 0.0),
                large_buy=float(lb), large_sell=float(ls),
                vwap=float((price * vol).sum() / vol.sum()) if vol.sum() > 0 else float("nan"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.expanduser("~/trading_data/hk/orderflow"))
    ap.add_argument("--symbols", default=",".join(DEFAULT_SYMS))
    ap.add_argument("--interval", type=float, default=55.0, help="seconds between snapshots")
    ap.add_argument("--loops", type=int, default=1, help="0 = forever")
    ap.add_argument("--tick-batch", type=int, default=200)
    ap.add_argument("--large-qty", type=float, default=100000, help="large-trade share threshold")
    ap.add_argument("--config", default=os.path.join(REPO_ROOT, "openapicfg_dem"))
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    from tigeropen.quote.quote_client import QuoteClient
    from tigeropen.tiger_open_config import TigerOpenClientConfig
    qc = QuoteClient(TigerOpenClientConfig(props_path=a.config))
    syms = [s.strip() for s in a.symbols.split(",") if s.strip()]
    last_idx = {s: None for s in syms}
    buf = {s: [] for s in syms}
    loop = 0
    while True:
        loop += 1
        ts = datetime.now(timezone.utc).isoformat()
        try:
            depth = qc.get_depth_quote(syms, "HK")
        except Exception as e:
            print(f"[{ts}] depth ERR {str(e)[:80]}", flush=True)
            depth = {}
        for s in syms:
            row = {"snapshot_ts": ts, "symbol": s}
            d = depth.get(s) if isinstance(depth, dict) else None
            if d:
                bf = book_features(d)
                if bf:
                    row.update(bf)
            try:
                t = qc.get_trade_ticks(s, "HK")
                if t is not None and len(t):
                    if last_idx[s] is not None and "index" in t.columns:
                        t = t[t["index"] > last_idx[s]]
                    last_idx[s] = int(t["index"].max()) if len(t) and "index" in t.columns else last_idx[s]
                    row.update(tick_features(t, a.large_qty))
                    buf[s].extend(t.to_dict("records"))
            except Exception:
                pass
            if "last" in row:
                day = datetime.now(timezone.utc).strftime("%Y%m%d")
                ddir = os.path.join(a.out, s)
                os.makedirs(ddir, exist_ok=True)
                f = os.path.join(ddir, f"{day}.csv")
                pd.DataFrame([row]).to_csv(f, mode="a", header=not os.path.exists(f), index=False)
        if a.loops and loop >= a.loops:
            break
        time.sleep(a.interval)
    print("done", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
