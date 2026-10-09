#!/usr/bin/env python3
"""Does HK tick-rule imbalance predict the next move by more than the round-trip cost?

The account can see HK L2 and directed ticks. US futures depth is permission-denied, and the
SIL minute model has no gross edge. This checks the remaining path on 00700 ticks: sign of
taker imbalance versus the forward return, entered on the next bar so the signal bar is not
the fill. Hurdle is 26 bp round trip (stamp about 10 bp per side plus commission), which is
what earlier HK tests used. A result below that hurdle is not a strategy.
"""
import json
import os
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
TICK_PATH = Path(os.path.expanduser("~/trading_data/hk/ticks/00700_20261008.csv"))
OF_DIR = Path(os.path.expanduser("~/trading_data/hk/orderflow"))
COST_BPS = 26.0
HORIZONS_SEC = (30, 120, 600)


def fetch_ticks(pages=40):
    from tigeropen.quote.quote_client import QuoteClient
    from tigeropen.tiger_open_config import TigerOpenClientConfig

    qc = QuoteClient(TigerOpenClientConfig(props_path=str(ROOT / "openapicfg_dem")))
    frames = []
    end = None
    seen = set()
    for _ in range(pages):
        kwargs = {"limit": 1000}
        if end is not None:
            kwargs["end_index"] = int(end)
        batch = qc.get_trade_ticks(["00700"], **kwargs)
        if batch is None or len(batch) == 0:
            break
        key = (int(batch["index"].min()), int(batch["index"].max()))
        if key in seen:
            break
        seen.add(key)
        frames.append(batch)
        nxt = int(batch["index"].min()) - 1
        if end is not None and nxt >= end:
            break
        end = nxt
        time.sleep(0.15)
    if not frames:
        raise SystemExit("no ticks")
    df = pd.concat(frames, ignore_index=True).drop_duplicates("index").sort_values("index")
    TICK_PATH.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(TICK_PATH, index=False)
    return df


def load_ticks():
    if TICK_PATH.exists() and TICK_PATH.stat().st_size > 0:
        return pd.read_csv(TICK_PATH)
    return fetch_ticks()


def bar_test(ticks):
    ticks = ticks.copy()
    ticks["ts"] = pd.to_datetime(ticks["time"], unit="ms", utc=True)
    ticks["buy"] = np.where(ticks["direction"].astype(str) == "+", ticks["volume"], 0.0)
    ticks["sell"] = np.where(ticks["direction"].astype(str) == "-", ticks["volume"], 0.0)
    g = ticks.set_index("ts").resample("10s")
    bars = pd.DataFrame({
        "close": g["price"].last(),
        "buy": g["buy"].sum(),
        "sell": g["sell"].sum(),
    }).dropna(subset=["close"])
    tot = bars["buy"] + bars["sell"]
    bars["imb"] = np.where(tot > 0, (bars["buy"] - bars["sell"]) / tot, 0.0)
    out = {}
    imb = bars["imb"].to_numpy()
    close = bars["close"].to_numpy()
    idx = bars.index
    for sec in HORIZONS_SEC:
        steps = max(1, sec // 10)
        # Signal on bar i, fill at i+1 close, exit at i+1+steps. Drops the last incomplete pairs.
        sig = imb[:-steps - 1]
        entry = close[1:len(close) - steps]
        exit_ = close[1 + steps:]
        n = min(len(sig), len(entry), len(exit_))
        sig, entry, exit_ = sig[:n], entry[:n], exit_[:n]
        ret_bps = (exit_ / entry - 1.0) * 1e4
        take = np.abs(sig) >= 0.2
        signed = np.sign(sig[take]) * ret_bps[take]
        se = float(signed.std(ddof=1) / np.sqrt(len(signed))) if len(signed) > 2 else float("nan")
        out[f"{sec}s"] = {
            "n": int(take.sum()),
            "gross_bps": float(signed.mean()) if len(signed) else 0.0,
            "se_bps": se,
            "net_bps": float(signed.mean() - COST_BPS) if len(signed) else 0.0,
            "win_rate": float((signed > 0).mean()) if len(signed) else 0.0,
        }
    return {
        "symbol": "00700",
        "ticks": int(len(ticks)),
        "start": str(idx.min()),
        "end": str(idx.max()),
        "bars_10s": int(len(bars)),
        "cost_bps_round_trip": COST_BPS,
        "horizons": out,
    }


def snapshot_test():
    rows = []
    for p in OF_DIR.glob("*/*.csv"):
        try:
            df = pd.read_csv(p)
        except Exception:
            continue
        if "last" not in df.columns or len(df) < 3:
            continue
        df = df.sort_values("snapshot_ts")
        df["fwd_bps"] = (df["last"].shift(-1) / df["last"] - 1.0) * 1e4
        rows.append(df.dropna(subset=["fwd_bps"]))
    if not rows:
        return {"n": 0}
    all_ = pd.concat(rows, ignore_index=True)
    sig = all_["tick_imb"].fillna(0.0).to_numpy()
    fwd = all_["fwd_bps"].to_numpy()
    take = np.abs(sig) >= 0.2
    signed = np.sign(sig[take]) * fwd[take]
    return {
        "n": int(take.sum()),
        "names": int(all_["symbol"].nunique()) if "symbol" in all_.columns else None,
        "gross_bps": float(signed.mean()) if len(signed) else 0.0,
        "median_spread_bps": float(all_["spread_bp"].median()) if "spread_bp" in all_.columns else None,
        "net_vs_26bps": float(signed.mean() - COST_BPS) if len(signed) else 0.0,
    }


def main():
    ticks = load_ticks()
    result = {"ticks": bar_test(ticks), "snapshots": snapshot_test()}
    print(json.dumps(result, indent=2), flush=True)
    dest = ROOT / "models" / "hk_tick_imbalance.json"
    dest.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print("saved", dest, flush=True)


if __name__ == "__main__":
    main()
