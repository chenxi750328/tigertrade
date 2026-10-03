#!/usr/bin/env python3
"""Rebuild the futures term structure (carry) from per-contract daily bars, and snapshot it daily.

Why: the front/back spread is the classic commodity 'carry' signal, but our continuous main files
only keep the last price, so carry could not be tested. Tiger *does* return daily history for
individual (even expired) contract months, so the whole curve can be reconstructed -- we just pay
for it in future_kline quota, hence the slow, resumable drip.

Modes
  backfill : enumerate monthly contracts root+YY+MM for --years and pull each contract's daily
             bars once; resumable via a progress file; quota-aware backoff.
  snapshot : pull the nearest N listed contracts per root once (cheap, run daily) and append to
             curve_live.csv -- this is the forward collector.

Output <out>/<ROOT>.csv   columns: time, code, yymm, close
       <out>/_progress.json
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone

import pandas as pd

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

DEFAULT_ROOTS = ["SIL", "GC", "HG", "PL", "CL", "NG", "ZC", "ZS", "ZW", "ES", "NQ", "ZN", "ZB"]


def month_codes(years):
    out = []
    for y in years:
        yy = f"{y % 100:02d}"
        for m in range(1, 13):
            out.append((yy + f"{m:02d}", y, m))
    return out


def load_progress(path):
    if os.path.exists(path):
        try:
            return json.load(open(path))
        except Exception:
            return {}
    return {}


def save_progress(path, prog):
    tmp = path + ".tmp"
    json.dump(prog, open(tmp, "w"), indent=0)
    os.replace(tmp, path)


def pull_contract(qc, code, begin_ms, end_ms):
    from tigeropen.common.consts import BarPeriod
    df = qc.get_future_bars([code], period=BarPeriod.DAY, begin_time=begin_ms, end_time=end_ms,
                            limit=1000)
    if df is None or len(df) == 0:
        return pd.DataFrame()
    df = df.copy()
    df["time"] = pd.to_datetime(df["time"], unit="ms", utc=True)
    return df[["time", "close"]]


def is_quota_err(e):
    m = str(e).lower()
    return "quota" in m or "rate limit" in m or "limiting" in m or "limit" in m


def backfill(qc, roots, out, years, begin, per_call_sleep=1.2, quota_sleep=90):
    prog_path = os.path.join(out, "_progress.json")
    prog = load_progress(prog_path)
    begin_ms = int(pd.Timestamp(begin, tz="UTC").timestamp() * 1000)
    end_ms = int(time.time() * 1000)
    codes = month_codes(years)
    for root in roots:
        dest = os.path.join(out, root + ".csv")
        done = set(prog.get(root, []))
        rows = []
        if os.path.exists(dest):
            rows.append(pd.read_csv(dest, parse_dates=["time"]))
        n_new = 0
        for yymm, y, m in codes:
            if yymm in done:
                continue
            code = f"{root}{yymm}"
            for attempt in range(8):
                try:
                    df = pull_contract(qc, code, begin_ms, end_ms)
                    break
                except Exception as e:
                    if is_quota_err(e):
                        print(f"  quota wait {quota_sleep}s", flush=True)
                        time.sleep(quota_sleep)
                        continue
                    df = pd.DataFrame()   # contract not exists / no data
                    break
            else:
                print(f"  {code}: gave up after retries", flush=True)
                continue
            if len(df):
                df["code"] = code
                df["yymm"] = yymm
                rows.append(df)
                n_new += 1
            done.add(yymm)
            prog[root] = sorted(done)
            if n_new % 5 == 0:
                if rows:
                    pd.concat(rows, ignore_index=True).drop_duplicates(
                        ["time", "code"]).sort_values(["time", "code"]).to_csv(dest, index=False)
                save_progress(prog_path, prog)
            time.sleep(per_call_sleep)
        if rows:
            pd.concat(rows, ignore_index=True).drop_duplicates(
                ["time", "code"]).sort_values(["time", "code"]).to_csv(dest, index=False)
        save_progress(prog_path, prog)
        print(f"[{root}] done, {len(done)} contracts in file", flush=True)
    return 0


def snapshot(qc, roots, out, nearest=6):
    from tigeropen.common.consts import BarPeriod
    now = datetime.now(timezone.utc)
    rows = []
    for root in roots:
        try:
            # find the exchange that lists this root
            code = None
            for ex in ("COMEX", "NYMEX", "CBOT", "CME", "CBOE", "EUREX"):
                try:
                    df = qc.get_future_contracts(ex)
                except Exception:
                    continue
                if df is None or "contract_code" not in df.columns:
                    continue
                sub = df[df["contract_code"].astype(str).str.startswith(root)
                         & ~df["contract_code"].astype(str).str.endswith("main")]
                if len(sub):
                    sub = sub.copy()
                    sub["cm"] = sub["contract_month"].astype(str)
                    sub = sub[sub["cm"].str.len() == 6].sort_values("cm").head(nearest)
                    codes = sub["contract_code"].tolist()
                    for c in codes:
                        try:
                            b = qc.get_future_bars([c], period=BarPeriod.DAY, limit=1)
                            if b is not None and len(b):
                                rows.append({"snapshot_ts": now.isoformat(), "root": root,
                                             "code": c, "month": sub.loc[sub["contract_code"] == c,
                                             "cm"].iloc[0], "close": float(b["close"].iloc[0])})
                        except Exception:
                            pass
                    break
        except Exception as e:
            print(f"  {root}: {str(e)[:70]}", flush=True)
        time.sleep(0.6)
    if rows:
        dest = os.path.join(out, "curve_live.csv")
        new = pd.DataFrame(rows)
        if os.path.exists(dest):
            new = pd.concat([pd.read_csv(dest), new], ignore_index=True)
        new.to_csv(dest, index=False)
        print(f"snapshot: +{len(rows)} points -> {dest}", flush=True)
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["backfill", "snapshot"])
    ap.add_argument("--out", default=os.path.expanduser("~/trading_data/kline/curve"))
    ap.add_argument("--roots", default=",".join(DEFAULT_ROOTS))
    ap.add_argument("--years", default="2015-2026")
    ap.add_argument("--begin", default="2014-01-01")
    ap.add_argument("--config", default=os.path.join(REPO_ROOT, "openapicfg_dem"))
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    y0, y1 = a.years.split("-")
    years = list(range(int(y0), int(y1) + 1))
    from tigeropen.quote.quote_client import QuoteClient
    from tigeropen.tiger_open_config import TigerOpenClientConfig
    qc = QuoteClient(TigerOpenClientConfig(props_path=a.config))
    roots = [r.strip() for r in a.roots.split(",") if r.strip()]
    if a.mode == "backfill":
        return backfill(qc, roots, a.out, years, a.begin)
    return snapshot(qc, roots, a.out)


if __name__ == "__main__":
    sys.exit(main())
