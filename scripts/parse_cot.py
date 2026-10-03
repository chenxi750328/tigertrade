#!/usr/bin/env python3
"""Parse CFTC disaggregated COT zips into per-market positioning features.

COT is a different KIND of measurement from prices/macro: it reports who holds the positions
(managed money vs producer/hedger). Report is dated Tuesday and released Friday ~15:30 ET, so
features are shifted to be usable only from the following week to avoid look-ahead.

Output: ~/trading_data/alt/cot_features.csv  (index = report date)
"""
import argparse
import glob
import io
import os
import re
import sys
import zipfile

import numpy as np
import pandas as pd

MARKETS = {
    "SILVER": "SIL", "GOLD": "GC", "COPPER": "HG", "CRUDE OIL, LIGHT SWEET": "CL",
    "U.S. DOLLAR INDEX": "DX", "NATURAL GAS": "NG", "PLATINUM": "PL",
    "E-MINI S&P 500": "ES", "10-YEAR U.S. TREASURY NOTES": "ZN", "U.S. TREASURY BONDS": "ZB",
    "CORN": "ZC", "SOYBEANS": "ZS", "WHEAT": "ZW", "E-MINI NASDAQ": "NQ",
    "E-MINI RUSSELL": "RTY", "DOW JONES": "YM",
    "UST 10Y NOTE": "ZN", "UST BOND": "ZB", "ULTRA U.S. TREASURY BOND": "UB",
    "E-MINI S&P 500 STOCK INDEX": "ES", "NASDAQ-100 STOCK INDEX": "NQ",
    "RUSSELL E-MINI": "RTY",
}

# financial futures files use "Dealer/Asset Manager" columns instead of M_Money
FIN_MARKETS = {
    "E-MINI S&P 500": "ES", "NASDAQ-100 STOCK INDEX": "NQ", "RUSSELL E-MINI": "RTY",
    "DOW JONES INDUSTRIAL": "YM", "UST 10Y NOTE": "ZN", "UST BOND": "ZB",
    "VIX FUTURES": "VX", "10-YEAR U.S. TREASURY NOTES": "ZN", "U.S. TREASURY BONDS": "ZB",
}


def pick(cols, *pats):
    for p in pats:
        for c in cols:
            if re.search(p, c, re.I):
                return c
    return None


ALL_MARKETS = {**MARKETS, **FIN_MARKETS}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=os.path.expanduser("~/trading_data/alt"))
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    rows = []
    zips = sorted(glob.glob(os.path.join(a.dir, "cot_*.zip")) + glob.glob(os.path.join(a.dir, "fin_*.zip")))
    for z in zips:
        try:
            zf = zipfile.ZipFile(z)
            name = [n for n in zf.namelist() if n.lower().endswith(".txt")][0]
            df = pd.read_csv(io.BytesIO(zf.read(name)), low_memory=False)
        except Exception as e:
            print(f"  {os.path.basename(z)}: skip ({e})")
            continue
        df.columns = [c.strip() for c in df.columns]
        col = {k: pick(df.columns, p) for k, p in {
            "mkt": r"^Market_and_Exchange", "date": r"^Report_Date_as_MM_DD_YYYY|^Report_Date_as",
            "oi": r"Open_Interest_All",
            "mm_l": r"(Lev_Money|M_Money)_Positions_Long_ALL",
            "mm_s": r"(Lev_Money|M_Money)_Positions_Short_ALL",
            "mm_sl": r"(Lev_Money|M_Money)_Positions_Spread_ALL",
            "pm_l": r"(Prod_Merc|Dealer)_Positions_Long_ALL",
            "pm_s": r"(Prod_Merc|Dealer)_Positions_Short_ALL",
            "sw_l": r"(Swap|Asset_Mgr)_Positions_Long_ALL",
            "sw_s": r"(Swap|Asset_Mgr)_Positions_Short_ALL",
        }.items()}
        if not col.get("mkt") or not col.get("date"):
            print(f"  {os.path.basename(z)}: no market/date col")
            continue
        for k, v in col.items():
            if v:
                df[k] = df[v]
        df = df[[c for c in ("mkt", "date", "oi", "mm_l", "mm_s", "mm_sl", "pm_l", "pm_s", "sw_l", "sw_s")
                 if c in df.columns and pd.notna(df[c]).any()]]
        if "oi" not in df.columns:
            continue
        mkt = df["mkt"].astype(str).str.strip()
        keep = pd.Series(False, index=df.index)
        for pat in ALL_MARKETS:
            keep |= mkt.str.upper().str.startswith(pat.upper())
        d = df[keep].copy()
        if not len(d):
            continue
        d["date"] = pd.to_datetime(d["date"], errors="coerce")
        for c in ("oi", "mm_l", "mm_s", "mm_sl", "pm_l", "pm_s", "sw_l", "sw_s"):
            if c in d.columns:
                d[c] = pd.to_numeric(d[c].astype(str).str.replace(",", ""), errors="coerce")
        d["market"] = d["mkt"].astype(str).str.strip()
        keepcols = [c for c in ("market", "date", "oi", "mm_l", "mm_s", "mm_sl", "pm_l", "pm_s",
                                "sw_l", "sw_s") if c in d.columns]
        rows.append(d[keepcols])
    if not rows:
        print("no COT data parsed")
        return 1
    P = pd.concat(rows, ignore_index=True).dropna(subset=["date"]).sort_values(["market", "date"])
    for c in ("oi", "mm_l", "mm_s", "mm_sl", "pm_l", "pm_s", "sw_l", "sw_s"):
        if c not in P.columns:
            P[c] = np.nan
    P["mm_net"] = P["mm_l"].fillna(0) - P["mm_s"].fillna(0)
    P["sw_net"] = P["sw_l"].fillna(0) - P["sw_s"].fillna(0)
    P["pm_net"] = P["pm_l"].fillna(0) - P["pm_s"].fillna(0)
    P["mm_ratio"] = P["mm_net"] / P["oi"].replace(0, np.nan)
    P["pm_ratio"] = P["pm_net"] / P["oi"].replace(0, np.nan)
    P["mm_ratio_z"] = P.groupby("market")["mm_ratio"].transform(
        lambda s: (s - s.rolling(156, min_periods=52).mean()) / s.rolling(156, min_periods=52).std())
    P["mm_d1"] = P.groupby("market")["mm_net"].diff()
    P["mm_d4"] = P.groupby("market")["mm_net"].diff(4)
    P["oi_d4"] = P.groupby("market")["oi"].pct_change(4)
    P["crowd"] = P["mm_ratio_z"]
    venues = ["COMMODITY EXCHANGE INC", "NEW YORK MERCANTILE EXCHANGE", "CHICAGO BOARD OF TRADE",
              "CHICAGO MERCANTILE EXCHANGE", "ICE FUTURES U.S.", "ICE FUTURES EUROPE"]
    up = P["market"].str.upper()
    chosen = {}
    for pat, sym in sorted(ALL_MARKETS.items(), key=lambda kv: -len(kv[0])):
        cand = P[up.str.startswith(pat.upper())]
        if not len(cand):
            continue
        for v in venues:
            sub = cand[cand["market"].str.upper().str.contains(v)]
            if len(sub):
                chosen[sym] = sub
                break
    if not chosen:
        print("no venue match")
        return 1
    frames = []
    for sym, d in chosen.items():
        d = d.drop_duplicates("date").set_index("date").sort_index()
        frames.append(d[["mm_ratio", "mm_ratio_z", "mm_d1", "mm_d4", "pm_ratio", "oi_d4"]].add_prefix(f"cot_{sym}_"))
    F = pd.concat(frames, axis=1)
    F = F.reindex(pd.date_range(F.index.min(), F.index.max(), freq="W-TUE")).ffill()
    dest = a.out or os.path.join(a.dir, "cot_features.csv")
    F.to_csv(dest)
    print(f"-> {dest} {F.shape} symbols={sorted(chosen)} {F.index.min().date()}..{F.index.max().date()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
