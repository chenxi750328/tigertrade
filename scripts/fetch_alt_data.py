#!/usr/bin/env python3
"""Fetch alternative-data dimensions that are NOT in the OHLCV files, so the daily panel can be
tested against genuinely new information instead of another rearrangement of prices.

Dimensions and sources (all verified reachable, no API key):
  fred : real yields / dollar / curve slope / breakeven inflation (FRED CSV endpoint)
  cot  : CFTC Commitments of Traders, disaggregated, managed-money net positioning per market
  gvz  : CBOE gold implied-volatility index history
  gld  : SPDR Gold Shares daily holdings (ETF flow proxy)

Output: ~/trading_data/alt/<name>.csv, one file per series group, tz-naive daily index.
"""
import argparse
import io
import os
import sys
import zipfile

import pandas as pd
import requests

FRED = ["DTWEXBGS", "DFII10", "DGS10", "DGS2", "T10YIE", "VIXCLS", "DCOILWTICO"]
COT_YEARS = list(range(2010, 2027))
COT_MARKETS = ("SILVER - COMMODITY EXCHANGE INC.", "GOLD - COMMODITY EXCHANGE INC.",
               "COPPER- COMMODITY EXCHANGE INC.", "CRUDE OIL, LIGHT SWEET - NEW YORK MERCANTILE",
               "U.S. DOLLAR INDEX - ICE FUTURES U.S.")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; tigertrade-research/1.0)"}


def get(url, **kw):
    r = requests.get(url, headers=HEADERS, timeout=60, allow_redirects=True, **kw)
    r.raise_for_status()
    return r


def fetch_fred(outdir):
    frames = []
    for sid in FRED:
        try:
            r = get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}")
            df = pd.read_csv(io.StringIO(r.text))
            df.columns = ["date", sid]
            df["date"] = pd.to_datetime(df["date"])
            df[sid] = pd.to_numeric(df[sid], errors="coerce")
            frames.append(df.set_index("date"))
            print(f"  fred {sid}: {len(df)} rows {df['date'].min().date()}..{df['date'].max().date()}")
        except Exception as e:
            print(f"  fred {sid}: FAILED {e}")
    if frames:
        out = pd.concat(frames, axis=1).sort_index()
        out.to_csv(os.path.join(outdir, "fred_macro.csv"))
        print(f"-> fred_macro.csv {out.shape}")


def fetch_cot(outdir):
    rows = []
    for y in COT_YEARS:
        url = f"https://www.cftc.gov/files/dea/history/fut_disagg_txt_{y}.zip"
        try:
            r = get(url)
            zf = zipfile.ZipFile(io.BytesIO(r.content))
            name = [n for n in zf.namelist() if n.lower().endswith(".txt")][0]
            df = pd.read_csv(io.BytesIO(zf.read(name)), low_memory=False)
        except Exception as e:
            print(f"  cot {y}: FAILED {e}")
            continue
        df.columns = [c.strip() for c in df.columns]
        mkt = df["Market_and_Exchange_Names"].astype(str).str.upper().str.strip()
        keep = mkt.str.startswith(tuple(m.upper()[:20] for m in COT_MARKETS))
        d = df[keep]
        if not len(d):
            print(f"  cot {y}: no target markets")
            continue
        date_col = [c for c in d.columns if c.lower().startswith("report_date_as")][0]
        cols = {"mkt": "Market_and_Exchange_Names", "date": date_col,
                "oi": "Open_Interest_All",
                "mm_long": "M_Money_Positions_Long_ALL", "mm_short": "M_Money_Positions_Short_ALL",
                "pm_long": "Prod_Merc_Positions_Long_ALL", "pm_short": "Prod_Merc_Positions_Short_ALL"}
        use = {k: v for k, v in cols.items() if v in d.columns}
        sub = d[list(use.values())].rename(columns={v: k for k, v in use.items()})
        sub["date"] = pd.to_datetime(sub["date"], errors="coerce")
        for c in sub.columns:
            if c not in ("mkt", "date"):
                sub[c] = pd.to_numeric(sub[c], errors="coerce")
        rows.append(sub)
        print(f"  cot {y}: {len(sub)} rows")
    if rows:
        out = pd.concat(rows, ignore_index=True).dropna(subset=["date"]).sort_values(["mkt", "date"])
        out.to_csv(os.path.join(outdir, "cot_disagg.csv"), index=False)
        print(f"-> cot_disagg.csv {out.shape}, markets={out['mkt'].nunique()}")


def fetch_gvz(outdir):
    try:
        r = get("https://cdn.cboe.com/api/global/us_indices/daily_prices/GVZ_History.csv")
        df = pd.read_csv(io.StringIO(r.text))
        df.columns = [c.strip().lower() for c in df.columns]
        df["date"] = pd.to_datetime(df["date"])
        df = df.set_index("date")[["close"]].rename(columns={"close": "gvz"})
        df.to_csv(os.path.join(outdir, "gvz.csv"))
        print(f"-> gvz.csv {df.shape} {df.index.min().date()}..{df.index.max().date()}")
    except Exception as e:
        print(f"  gvz FAILED {e}")


def fetch_gld(outdir):
    try:
        r = get("https://www.spdrgoldshares.com/assets/dynamic/GLD/GLD_US_archive_EN.csv")
        txt = r.text
        lines = [ln for ln in txt.splitlines() if ln.strip()]
        hdr = next(i for i, ln in enumerate(lines) if "Date" in ln and "Tonnes" in ln)
        df = pd.read_csv(io.StringIO("\n".join(lines[hdr:])))
        df.columns = [c.strip() for c in df.columns]
        dcol = [c for c in df.columns if c.lower().startswith("date")][0]
        tcol = [c for c in df.columns if "tonne" in c.lower()][0]
        out = pd.DataFrame({"date": pd.to_datetime(df[dcol], errors="coerce"),
                            "gld_tonnes": pd.to_numeric(df[tcol].astype(str).str.replace(",", ""),
                                                        errors="coerce")}).dropna()
        out = out.set_index("date").sort_index()
        out.to_csv(os.path.join(outdir, "gld_holdings.csv"))
        print(f"-> gld_holdings.csv {out.shape} {out.index.min().date()}..{out.index.max().date()}")
    except Exception as e:
        print(f"  gld FAILED {e}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.expanduser("~/trading_data/alt"))
    ap.add_argument("--only", default="fred,cot,gvz,gld")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    for name in a.only.split(","):
        print(f"[{name}]")
        globals()[f"fetch_{name.strip()}"](a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
