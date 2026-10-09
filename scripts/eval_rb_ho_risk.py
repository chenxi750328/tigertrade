#!/usr/bin/env python3
"""Dollar risk of two product spreads and two metal outrights. Not a position.

Heating oil and gasoline are both 42,000 gallons. The heating-oil crack
against crude was never negative, so this script does not move that rule
onto gasoline and does not score a short. One palladium contract is 100
ounces. One platinum contract is 50 ounces. The mean of a static hold is
not a signal.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

WIDE = Path.home() / "trading_data/kline/1d_wide"
OUT = Path(__file__).resolve().parents[1] / "models" / "rb_ho_risk.json"
ROOM = 2753.0
GAL = 42000.0


def load(sym):
    frame = pd.read_csv(WIDE / f"{sym}main.csv", usecols=["time", "close"])
    frame["close"] = pd.to_numeric(frame["close"], errors="coerce")
    frame["day"] = pd.to_datetime(frame["time"], utc=True).dt.strftime("%Y-%m-%d")
    return frame.dropna().drop_duplicates("day", keep="last").set_index("day")["close"].astype(float).sort_index()


def risk(series):
    series = series.dropna()
    std = float(series.std())
    mean = float(series.mean())
    return {
        "days": int(len(series)),
        "mean_usd": mean,
        "std_usd": std,
        "two_sigma_usd": 2.0 * std,
        "fits_drawdown_room": bool(2.0 * std < ROOM),
        "t_of_mean": float(mean / (std / np.sqrt(len(series)))) if std > 0 else None,
    }


def main():
    ho, rb, cl = load("HO"), load("RB"), load("CL")
    pa, pl = load("PA"), load("PL")
    ok = (
        0.5 < float(ho.median()) < 10.0
        and 0.5 < float(rb.median()) < 10.0
        and 20.0 < float(cl.median()) < 200.0
        and 100.0 < float(pa.median()) < 5000.0
        and 100.0 < float(pl.median()) < 5000.0
    )
    if not ok:
        result = {"rule": "No position. Product or metal prices are not in quote units.", "scored": False}
        OUT.write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result, indent=2))
        return
    both = pd.concat({"ho": ho, "rb": rb, "cl": cl}, axis=1).dropna()
    gas_crack = both["rb"] * 42.0 - both["cl"]
    regrade = (GAL * (both["ho"] - both["rb"]).diff()).dropna()
    gas_package = (GAL * both["rb"].diff() - 1000.0 * both["cl"].diff()).dropna()
    pa_pl = pd.concat({"pa": pa, "pl": pl}, axis=1).dropna()
    result = {
        "rule": "No position. One HO minus one RB, the one-lot gasoline crack package, and one palladium or platinum outright. The heating-oil crack rule is not moved onto gasoline.",
        "scored": False,
        "room_usd": ROOM,
        "ho_minus_rb": risk(regrade),
        "frac_ho_richer_than_rb": float((both["ho"] > both["rb"]).mean()),
        "gasoline_crack_package": risk(gas_package),
        "gasoline_crack_frac_negative": float((gas_crack < 0).mean()),
        "gasoline_crack_median_usd_bbl": float(gas_crack.median()),
        "one_pa": risk((100.0 * pa.diff()).dropna()),
        "one_pl": risk((50.0 * pl.diff()).dropna()),
        "frac_pa_richer_than_pl": float((pa_pl["pa"] > pa_pl["pl"]).mean()),
        "gates": {"joint": False},
    }
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
