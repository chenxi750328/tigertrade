#!/usr/bin/env python3
"""Heating oil versus soybean oil at a physical parity. Sign frozen first.

Soybean oil specific gravity 0.922, one US gallon is 3785.411784 ml, and one
pound is 453.59237 g. Those fix pounds per gallon. They are not fit to prices.
Short one heating-oil contract and long the matching soybean-oil contracts
when heating oil is richer than that parity; the opposite when it is cheaper.
Next session is open to close. 1.9bp on heating oil and 2.9bp on soybean oil,
paid on a position change. The parity is not moved after the result.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "models/boho_parity.json"
WIDE = Path.home() / "trading_data/kline/1d_wide"
EQUITY = 50884.01
ROOM = 2753.0
# Physical constants, fixed before any price is read.
SG = 0.922
ML_PER_GAL = 3785.411784
G_PER_LB = 453.59237
LB_PER_GAL = SG * ML_PER_GAL / G_PER_LB
HO_GAL = 42000.0
ZL_LB = 60000.0
N_ZL = int(round(HO_GAL * LB_PER_GAL / ZL_LB))
HO_BPS = 1.9e-4
ZL_BPS = 2.9e-4


def _check_sign():
    # Heating oil at $5/gal, soybean oil at $0.50/lb. Oil is richer, so short it.
    gallon = 0.50 * LB_PER_GAL
    if not (5.0 > gallon):
        raise RuntimeError("the synthetic heating-oil quote was not the rich one")
    # pos is -1 when heating oil is rich. It then falls $1. The short profits.
    pos = -1.0
    gross = pos * (HO_GAL * (4.0 - 5.0) - N_ZL * ZL_LB * 0.0)
    if not (gross > 0):
        raise RuntimeError("shorting the rich heating oil was not a profit")
    if not (7.0 < LB_PER_GAL < 8.0):
        raise RuntimeError("pounds per gallon left the physical range")
    if N_ZL < 1:
        raise RuntimeError("the matched soybean-oil size rounded to zero")


def load(name):
    frame = pd.read_csv(WIDE / name, usecols=["time", "open", "close"])
    frame["open"] = pd.to_numeric(frame["open"], errors="coerce")
    frame["close"] = pd.to_numeric(frame["close"], errors="coerce")
    frame["day"] = pd.to_datetime(frame["time"], utc=True).dt.strftime("%Y-%m-%d")
    frame = frame.drop(columns=["time"]).dropna()
    return frame.drop_duplicates("day", keep="last").set_index("day").sort_index()


def summarize(ret):
    ret = ret.dropna()
    if len(ret) < 2:
        return {"days": int(len(ret))}
    eq = (1.0 + ret).cumprod()
    peak = eq.cummax()
    months = ret.resample("ME").sum()
    up = ret[ret > 0]
    down = ret[ret < 0]
    return {
        "days": int(len(ret)),
        "start": str(pd.Timestamp(ret.index.min()).date()),
        "end": str(pd.Timestamp(ret.index.max()).date()),
        "geo_month_pct": float(eq.iloc[-1] ** (1.0 / max(1, len(months))) - 1.0) * 100.0,
        "sharpe": float(ret.mean() / ret.std() * np.sqrt(252)) if ret.std() > 0 else 0.0,
        "max_dd": float((eq / peak - 1.0).min()),
        "win": float((ret > 0).mean()),
        "payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
    }


def main():
    _check_sign()
    ho = load("HOmain.csv").rename(columns={"open": "o_ho", "close": "c_ho"})
    zl = load("ZLmain.csv").rename(columns={"open": "o_zl", "close": "c_zl"})
    both = ho.join(zl, how="inner")
    if not (0.5 < float(both["c_ho"].median()) < 10.0 and 0.2 < float(both["c_zl"].median()) < 2.0):
        result = {
            "rule": "Heating oil versus soybean oil parity. Not scored: the price units are not $/gal and $/lb.",
            "sign": "short_heating_oil_when_rich_to_soy",
            "scored": False,
            "lb_per_gal": LB_PER_GAL,
            "soy_contracts": N_ZL,
        }
        OUT.write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result, indent=2))
        return
    both.index = pd.to_datetime(both.index)
    parity = both["c_zl"] * LB_PER_GAL
    # Positive when heating oil is the rich gallon.
    rich = np.sign(both["c_ho"] - parity).replace(0, np.nan)
    pos = (-rich).shift(1)
    d_ho = both["c_ho"] - both["o_ho"]
    d_zl = both["c_zl"] - both["o_zl"]
    bad = (d_ho.abs() / both["o_ho"] > 0.15) | (d_zl.abs() / both["o_zl"] > 0.15)
    pos = pos.mask(bad)
    gross = pos * (HO_GAL * d_ho - N_ZL * ZL_LB * d_zl)
    turn = pos.diff().abs()
    if len(turn):
        turn.iloc[0] = abs(pos.iloc[0]) if pd.notna(pos.iloc[0]) else np.nan
    cost = turn * (both["o_ho"] * HO_GAL * HO_BPS + both["o_zl"] * N_ZL * ZL_LB * ZL_BPS)
    net = ((gross - cost) / EQUITY).dropna()
    gross_ret = (gross / EQUITY).reindex(net.index)
    # Equal-weight of the two open-to-close returns. Not a leg chosen after the result.
    leg = pd.concat([
        (d_ho / both["o_ho"]).rename("ho"),
        (d_zl / both["o_zl"]).rename("zl"),
    ], axis=1).mean(axis=1).reindex(net.index)
    cov = net.rolling(252, min_periods=126).cov(leg).shift(1)
    var = leg.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan)
    excess = (net - beta * leg).dropna()
    package = ((-HO_GAL) * d_ho + (N_ZL * ZL_LB) * d_zl).dropna()
    sigma2 = float(package.std() * 2.0)
    active = pos.reindex(net.index)
    stats = summarize(net)
    result = {
        "rule": "One heating-oil contract versus the soybean-oil contracts that match its gallons at 0.922 specific gravity. Short heating oil when its close is above that gallon parity, else long it. Next session open to close. 1.9bp and 2.9bp on a position change. The density is not refit.",
        "sign": "short_heating_oil_when_rich_to_soy",
        "scored": True,
        "lb_per_gal": LB_PER_GAL,
        "soy_contracts": N_ZL,
        "frac_heating_oil_rich": float((both["c_ho"] > parity).mean()),
        "package_2sigma_usd": sigma2,
        "fits_drawdown_room": bool(sigma2 < ROOM),
        "room_usd": ROOM,
        **stats,
        "in_market": float((active.abs() > 0).mean()),
        "frac_short_heating_oil": float((active < 0).mean()),
        "gross_before_cost": summarize(gross_ret),
        "buyhold_legs": summarize(leg.dropna()),
        "excess_vs_buyhold": summarize(excess),
        "gates": {},
    }
    g = result["gates"]
    g["month_gt_5"] = stats.get("geo_month_pct", 0) > 5
    g["sharpe_gt_2"] = stats.get("sharpe", 0) > 2
    g["dd_lt_10"] = stats.get("max_dd", -1) > -0.10
    g["win_gt_60"] = stats.get("win", 0) > 0.60
    g["payoff_gt_2"] = stats.get("payoff", 0) > 2
    g["joint"] = all(g.values())
    ex = result["excess_vs_buyhold"]
    result["p1"] = {
        "month_gt_1_5": stats.get("geo_month_pct", 0) > 1.5,
        "sharpe_gt_1": stats.get("sharpe", 0) > 1.0,
        "dd_lt_12": stats.get("max_dd", -1) > -0.12,
        "win_gt_52": stats.get("win", 0) > 0.52,
        "excess_month_positive": ex.get("geo_month_pct", 0) > 0,
        "fits_room": result["fits_drawdown_room"],
    }
    result["p1"]["joint"] = all(result["p1"].values())
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({
        "days": result["days"],
        "start": result["start"],
        "end": result["end"],
        "lb_per_gal": result["lb_per_gal"],
        "soy_contracts": result["soy_contracts"],
        "frac_heating_oil_rich": result["frac_heating_oil_rich"],
        "frac_short_heating_oil": result["frac_short_heating_oil"],
        "geo_month_pct": result["geo_month_pct"],
        "sharpe": result["sharpe"],
        "max_dd": result["max_dd"],
        "win": result["win"],
        "payoff": result["payoff"],
        "in_market": result["in_market"],
        "gross_month": result["gross_before_cost"].get("geo_month_pct"),
        "package_2sigma_usd": result["package_2sigma_usd"],
        "fits_drawdown_room": result["fits_drawdown_room"],
        "excess_month": ex.get("geo_month_pct"),
        "p1": result["p1"],
        "joint": g["joint"],
    }, indent=2))


if __name__ == "__main__":
    main()
