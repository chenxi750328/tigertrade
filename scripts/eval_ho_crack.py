#!/usr/bin/env python3
"""Heating-oil crack versus crude. Sign frozen before the result.

Crack = heating oil ($/gal) * 42 minus crude ($/bbl). One heating-oil
contract is 42,000 gallons, one crude contract is 1,000 barrels, so the
hedge is one contract each. Long that crack next session only when
yesterday's crack is negative. Otherwise flat. 1.9bp per leg on the turn.
No short side, no gasoline substitute, and the zero is not moved.
"""
import json
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
WIDE = Path.home() / "trading_data/kline/1d_wide"
OUT = ROOT / "models/ho_crack.json"
EQUITY = 50884.01
ROOM = 2753.0
ONE_WAY = 1.9e-4
GAL = 42000.0
BBL = 1000.0


def load(sym):
    frame = pd.read_csv(WIDE / f"{sym}main.csv", usecols=["time", "open", "close"])
    frame["open"] = pd.to_numeric(frame["open"], errors="coerce")
    frame["close"] = pd.to_numeric(frame["close"], errors="coerce")
    frame["day"] = pd.to_datetime(frame["time"], utc=True).dt.strftime("%Y-%m-%d")
    return frame.drop(columns=["time"]).dropna().drop_duplicates("day", keep="last").set_index("day").sort_index()


def summarize(dollar):
    dollar = dollar.dropna()
    if len(dollar) < 2:
        return {"days": int(len(dollar))}
    ret = dollar / EQUITY
    eq = (1.0 + ret).cumprod()
    peak = eq.cummax()
    months = ret.resample("ME").sum()
    up = dollar[dollar > 0]
    down = dollar[dollar < 0]
    std = float(ret.std())
    return {
        "days": int(len(dollar)),
        "start": str(pd.Timestamp(dollar.index.min()).date()),
        "end": str(pd.Timestamp(dollar.index.max()).date()),
        "geo_month_pct": float(eq.iloc[-1] ** (1.0 / max(1, len(months))) - 1.0) * 100.0,
        "sharpe": float(ret.mean() / std * (252 ** 0.5)) if std > 0 else 0.0,
        "max_dd": float((eq / peak - 1.0).min()),
        "mean_usd": float(dollar.mean()),
        "win": float((dollar > 0).mean()),
        "payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
    }


def _check_sign():
    # $1/gal heating oil against $50 crude is a negative crack. The long profits if oil rises.
    crack = 1.0 * 42.0 - 50.0
    if not (crack < 0):
        raise RuntimeError("synthetic heating-oil crack was not negative")
    gross = GAL * 0.1 - BBL * 0.0
    if not (gross > 0):
        raise RuntimeError("long the crack did not profit when heating oil rose")


def main():
    _check_sign()
    ho = load("HO").add_suffix("_ho")
    cl = load("CL").add_suffix("_cl")
    both = ho.join(cl, how="inner")
    both = both[(both > 0).all(axis=1)]
    med = both.median()
    if not (0.5 < float(med["close_ho"]) < 10.0 and 10.0 < float(med["close_cl"]) < 200.0):
        result = {
            "sign": "long_ho_crack_when_negative",
            "scored": False,
            "reason": "price units are not $/gal and $/bbl",
        }
        OUT.write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result, indent=2))
        return
    both.index = pd.to_datetime(both.index)
    crack = both["close_ho"] * 42.0 - both["close_cl"]
    pos = (crack < 0).astype(float).shift(1).fillna(0.0)
    d_ho = both["close_ho"] - both["open_ho"]
    d_cl = both["close_cl"] - both["open_cl"]
    bad = (d_ho.abs() / both["open_ho"] > 0.15) | (d_cl.abs() / both["open_cl"] > 0.15)
    pos = pos.where(~bad, 0.0)
    package = d_ho * GAL - d_cl * BBL
    gross = pos * package
    turn = pos.diff().abs().fillna(pos.abs())
    cost = turn * (both["open_ho"] * GAL + both["open_cl"] * BBL) * ONE_WAY
    net = gross - cost
    sigma2 = float(package.std() * 2.0)
    stats = summarize(net)
    in_market = float((pos > 0).mean())
    traded = in_market > 0
    result = {
        "rule": "One heating-oil contract versus one crude contract. Long only when yesterday's heating-oil crack is negative. Open to close. 1.9bp per leg on the turn. Gasoline is not a substitute and the zero is not moved.",
        "sign": "long_ho_crack_when_negative",
        "scored": True,
        "flat_is_not_a_pass": not traded,
        "frac_negative": float((crack < 0).mean()),
        "median_crack": float(crack.median()),
        "package_2sigma_usd": sigma2,
        "fits_drawdown_room": bool(sigma2 < ROOM),
        "room_usd": ROOM,
        **stats,
        "in_market": in_market,
        "gross_before_cost": summarize(gross),
        "always_long_crack": summarize(package),
        "gates": {},
    }
    g = result["gates"]
    g["month_gt_5"] = traded and stats.get("geo_month_pct", 0) > 5
    g["sharpe_gt_2"] = traded and stats.get("sharpe", 0) > 2
    g["dd_lt_10"] = traded and stats.get("max_dd", -1) > -0.10
    g["win_gt_60"] = traded and stats.get("win", 0) > 0.60
    g["payoff_gt_2"] = traded and stats.get("payoff", 0) > 2
    g["joint"] = all(g.values())
    result["p1"] = {
        "month_gt_1_5": traded and stats.get("geo_month_pct", 0) > 1.5,
        "sharpe_gt_1": traded and stats.get("sharpe", 0) > 1.0,
        "dd_lt_12": traded and stats.get("max_dd", -1) > -0.12,
        "win_gt_52": traded and stats.get("win", 0) > 0.52,
        "excess_month_positive": False,
        "fits_room": result["fits_drawdown_room"],
    }
    result["p1"]["joint"] = all(result["p1"].values())
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({
        "days": result["days"],
        "start": result["start"],
        "end": result["end"],
        "frac_negative": result["frac_negative"],
        "median_crack": result["median_crack"],
        "in_market": result["in_market"],
        "geo_month_pct": result["geo_month_pct"],
        "sharpe": result["sharpe"],
        "max_dd": result["max_dd"],
        "win": result["win"],
        "payoff": result["payoff"],
        "gross_month": result["gross_before_cost"].get("geo_month_pct"),
        "always_long_month": result["always_long_crack"].get("geo_month_pct"),
        "package_2sigma_usd": result["package_2sigma_usd"],
        "fits_drawdown_room": result["fits_drawdown_room"],
        "p1": result["p1"],
        "joint": g["joint"],
    }, indent=2))


if __name__ == "__main__":
    main()
