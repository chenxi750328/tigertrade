#!/usr/bin/env python3
"""Which one-lot books stay inside the remaining drawdown room.

This is a size check, not a signal. A name fits only when every close-to-close
day in the last 252 sessions is inside the room. A 2-sigma day that fits is not
enough: platinum's full-sample 2-sigma looks small while the last year does not.
No position is taken from a positive mean.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

OUT = Path(__file__).resolve().parents[1] / "models" / "room_fit.json"
BASE = Path.home() / "trading_data" / "kline"
BASELINE = 50884.01
NAV = 48548.28
FLOOR = 0.9 * BASELINE
ROOM = NAV - FLOOR
WINDOW = 252

# Tiger get_contract on 2026-10-09, symbols already in the roll files. Not a quote.
# ZM has no roll file, so it was not queried. None means not read.
MARGIN = {
    "ZN": 2165.625,
    "ZB": 4171.75,
    "ZC": 1732.5,
    "ZW": 3157.0,
}

# multiplier turns the file's price unit into dollars per one lot
BOOKS = {
    "ZN": ("1d/ZNmain.csv", 1000.0, 80.0, 180.0),
    "ZB": ("1d/ZBmain.csv", 1000.0, 80.0, 180.0),
    "ZC": ("1d/ZCmain.csv", 5000.0, 2.0, 20.0),
    "ZW": ("1d/ZWmain.csv", 5000.0, 2.0, 20.0),
    "ZS": ("1d/ZSmain.csv", 5000.0, 5.0, 30.0),
    "ZL": ("1d_wide/ZLmain.csv", 60000.0, 0.2, 2.0),
    "ZM": ("1d_wide/ZMmain.csv", 100.0, 150.0, 800.0),
    "MGC": ("1d_wide/MGCmain.csv", 10.0, 800.0, 5000.0),
    "HE": ("1d_wide/HEmain.csv", 40000.0, 0.3, 2.5),
    "PL": ("1d_wide/PLmain.csv", 50.0, 400.0, 4000.0),
    "SIL": ("1d/SILmain.csv", 1000.0, 10.0, 80.0),
}


def silver_calendar(room):
    """Adjacent listed silver months. A day with one dead leg is still a mark.

    The quiet stretch of the current front pair is not a larger position.
    """
    curve = Path.home() / "trading_data" / "kline" / "curve"
    files = sorted(curve.glob("SIL*.csv"))
    series = []
    for path in files:
        df = pd.read_csv(path, usecols=["time", "close", "volume"])
        df["day"] = pd.to_datetime(df["time"], utc=True).dt.strftime("%Y-%m-%d")
        df = df.drop_duplicates("day", keep="last").set_index("day").sort_index()
        series.append((path.stem, df))
    breaches = []
    liquid_max = 0.0
    for (na, a), (nb, b) in zip(series, series[1:]):
        both = a.join(b, lsuffix="_a", rsuffix="_b", how="inner")
        chg = ((both["close_a"] - both["close_b"]) * 1000.0).diff().dropna()
        for day, val in chg.items():
            dollar = float(val)
            if abs(dollar) <= room:
                vol_a = float(both.loc[day, "volume_a"])
                vol_b = float(both.loc[day, "volume_b"])
                if vol_a >= 100 and vol_b >= 100:
                    liquid_max = max(liquid_max, abs(dollar))
                continue
            breaches.append({
                "day": day,
                "pair": f"{na}-{nb}",
                "dollar": dollar,
                "volume_a": int(both.loc[day, "volume_a"]),
                "volume_b": int(both.loc[day, "volume_b"]),
            })
    return {
        "fits_room": False,
        "max_lots": 0,
        "days_beyond_room": len(breaches),
        "breaches": breaches,
        "liquid_both_legs_at_least_100_max_abs": liquid_max,
        "note": "Do not raise the lot count from the liquid subset. One listed leg was under 100 contracts on every day that exceeded the room.",
    }


def main():
    rows = {}
    for name, (rel, mult, lo, hi) in BOOKS.items():
        px = pd.read_csv(BASE / rel, usecols=["time", "open", "high", "low", "close"])
        px["day"] = pd.to_datetime(px["time"], utc=True)
        px = px.drop_duplicates("day", keep="last").sort_values("day")
        med = float(px["close"].median())
        unit_ok = lo < med < hi
        cc = (px["close"].diff() * mult).dropna().tail(WINDOW)
        dollar = cc.to_numpy()
        last = px.tail(WINDOW)
        prev = px["close"].shift().loc[last.index]
        session = pd.concat(
            [(last["high"] - last["open"]).abs(), (last["low"] - last["open"]).abs()],
            axis=1,
        ).max(axis=1) * mult
        overnight = pd.concat(
            [(last["high"] - prev).abs(), (last["low"] - prev).abs()],
            axis=1,
        ).max(axis=1) * mult
        margin = MARGIN.get(name)
        worst = float(dollar.min())
        worst_abs = float(np.max(np.abs(dollar)))
        worst_intraday = float(session.max())
        worst_overnight = float(overnight.max())
        two_sigma = float(dollar.std(ddof=1) * 2)
        fits = bool(unit_ok and np.all(np.abs(dollar) <= ROOM))
        # A short loses on the up day, and the broker marks the high and the low
        # before the close. Cap by both, not by the worst close alone.
        lots = 0
        span = max(worst_abs, worst_intraday, worst_overnight)
        if unit_ok and span > 0:
            by_day = int(ROOM // span)
            by_cash = int(NAV // margin) if margin is not None else by_day
            lots = max(0, min(by_day, by_cash))
        annual = None
        sharpe_for_5 = None
        sharpe_for_p1 = None
        if lots > 0:
            daily_sigma = (two_sigma / 2.0) * lots
            annual = daily_sigma * np.sqrt(252) / NAV
            if annual > 0:
                sharpe_for_5 = 0.60 / annual
                sharpe_for_p1 = 0.18 / annual
        rows[name] = {
            "median_close": med,
            "unit_ok": unit_ok,
            "n": int(len(dollar)),
            "two_sigma": two_sigma,
            "worst": worst,
            "worst_abs_close": worst_abs,
            "worst_intraday": worst_intraday,
            "worst_overnight_mark": worst_overnight,
            "days_beyond_room": int(np.sum(np.abs(dollar) > ROOM)),
            "fits_room": fits,
            "initial_margin": margin,
            "margin_fits_cash": None if margin is None else bool(margin < NAV),
            "margin_inside_room": None if margin is None else bool(margin <= ROOM),
            "max_lots_inside_worst_day_and_cash": lots,
            "annual_vol_at_max_lots": None if annual is None else float(annual),
            "sharpe_needed_for_5pct_month": None if sharpe_for_5 is None else float(sharpe_for_5),
            "sharpe_needed_for_p1_month": None if sharpe_for_p1 is None else float(sharpe_for_p1),
        }
    doc = {
        "scored": False,
        "position": 0,
        "counts_as_commodity_nav": False,
        "baseline_net_liq": BASELINE,
        "nav": NAV,
        "floor": FLOOR,
        "room": ROOM,
        "window": WINDOW,
        "rule": "fits only if every last-252 close-to-close day is inside the room",
        "books": rows,
        "silver_calendar": silver_calendar(ROOM),
        "margin_asof": "2026-10-09",
        "margin_source": "TradeClient.get_contract sec_type=FUT, front codes from roll files",
        "note": "Lots are capped by the largest close-to-close day, the open-to-high or open-to-low, and the prior close marked to the next high or low. The sharpe figures are a ceiling before costs, not an edge. Do not trade the max lot count.",
    }
    OUT.write_text(json.dumps(doc, indent=2) + "\n")
    fit = [k for k, v in rows.items() if v["fits_room"]]
    margin_ok = [k for k, v in rows.items() if v["fits_room"] and v["margin_inside_room"]]
    silver = doc["silver_calendar"]
    print(json.dumps({
        "room": round(ROOM, 2),
        "fit": fit,
        "fit_and_margin_inside_room": margin_ok,
        "silver_spread_lots": silver["max_lots"],
        "silver_days_beyond_room": silver["days_beyond_room"],
        "scored": False,
    }))


if __name__ == "__main__":
    main()
