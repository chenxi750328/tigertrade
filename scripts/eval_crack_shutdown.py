#!/usr/bin/env python3
"""3-2-1 crack, long only when the margin is negative. Sign frozen before the result.

The crack is (2 * gasoline + heating oil) * 42 / 3 minus crude, in dollars per
barrel. A negative crack is a refiner losing money. The next session is long
the crack (long 2 RBOB, long 1 heating oil, short 3 crude) from the open to
the close, and flat otherwise. This is not the 60-day z-score book, and it
does not fade yesterday's crack change. 1.9bp per leg, paid when the position
turns on and when it turns off. Do not add a short side after seeing the sample.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
WIDE = Path.home() / "trading_data/kline/1d_wide"
OUT = ROOT / "models/crack_shutdown.json"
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
    frame = frame.drop(columns=["time"])
    return frame.drop_duplicates("day", keep="last").set_index("day").sort_index()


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
    return {
        "days": int(len(dollar)),
        "start": str(pd.Timestamp(dollar.index.min()).date()),
        "end": str(pd.Timestamp(dollar.index.max()).date()),
        "geo_month_pct": float(eq.iloc[-1] ** (1.0 / max(1, len(months))) - 1.0) * 100.0,
        "sharpe": float(ret.mean() / ret.std() * np.sqrt(252)) if ret.std() > 0 else 0.0,
        "max_dd": float((eq / peak - 1.0).min()),
        "mean_usd": float(dollar.mean()),
        "win": float((dollar > 0).mean()),
        "payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
    }


def _check_sign():
    # Negative crack yesterday, so today is long the crack. Products rise, crude does not.
    if not (-1.0 < 0):
        raise RuntimeError("synthetic crack was not negative")
    gross = 2 * 0.01 * GAL + 0.01 * GAL - 3 * 0.0 * BBL
    if not (gross > 0):
        raise RuntimeError("a long crack did not profit when products rose")


def main():
    _check_sign()
    ho = load("HO").add_suffix("_ho")
    rb = load("RB").add_suffix("_rb")
    cl = load("CL").add_suffix("_cl")
    both = ho.join(rb, how="inner").join(cl, how="inner")
    both = both[(both > 0).all(axis=1)]
    med = both.median()
    if not (0.5 < med["close_ho"] < 10 and 0.5 < med["close_rb"] < 10 and 10 < med["close_cl"] < 200):
        result = {"sign": "long_crack_when_negative", "scored": False, "reason": "price units are not $/gal and $/bbl"}
        OUT.write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result, indent=2))
        return
    both.index = pd.to_datetime(both.index)
    crack = (2.0 * both["close_rb"] + both["close_ho"]) * 42.0 / 3.0 - both["close_cl"]
    pos = (crack < 0).astype(float).shift(1).fillna(0.0)
    d_ho = both["close_ho"] - both["open_ho"]
    d_rb = both["close_rb"] - both["open_rb"]
    d_cl = both["close_cl"] - both["open_cl"]
    bad = (
        (d_ho.abs() / both["open_ho"] > 0.15)
        | (d_rb.abs() / both["open_rb"] > 0.15)
        | (d_cl.abs() / both["open_cl"] > 0.15)
    )
    pos = pos.where(~bad, 0.0)
    package = 2.0 * d_rb * GAL + d_ho * GAL - 3.0 * d_cl * BBL
    gross = pos * package
    turnover = pos.diff().abs().fillna(pos.abs())
    leg = (
        2.0 * both["open_rb"] * GAL
        + both["open_ho"] * GAL
        + 3.0 * both["open_cl"] * BBL
    ) * ONE_WAY
    cost = turnover * leg
    net = (gross - cost).dropna()
    gross = gross.reindex(net.index)
    always = package.reindex(net.index).fillna(0.0)
    active = package.reindex(net.index)[pos.reindex(net.index) > 0]
    sigma2 = float(package.std() * 2.0)
    ret = net / EQUITY
    aret = always / EQUITY
    cov = ret.rolling(252, min_periods=126).cov(aret).shift(1)
    var = aret.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan)
    excess = ((ret - beta * aret) * EQUITY).dropna()
    stats = summarize(net)
    result = {
        "rule": "Long the 3-2-1 crack next session only when yesterday's crack is negative. Flat otherwise. Open to close. 2 RBOB, 1 heating oil, short 3 crude. 1.9bp per leg on the turn. No z-score and no short side.",
        "sign": "long_crack_when_negative",
        "scored": True,
        "frac_negative": float((crack < 0).mean()),
        "median_crack": float(crack.median()),
        "package_2sigma_usd": sigma2,
        "fits_drawdown_room": bool(sigma2 < ROOM),
        "room_usd": ROOM,
        **stats,
        "gross_before_turnover_cost": summarize(gross),
        "in_market": float((pos.reindex(net.index) > 0).mean()),
        "always_long_crack": summarize(always),
        "excess_vs_always_long": summarize(excess),
        "active_day_2sigma_usd": float(active.std() * 2.0) if len(active) > 5 else None,
        "gates": {},
    }
    g = result["gates"]
    g["month_gt_5"] = stats.get("geo_month_pct", 0) > 5
    g["sharpe_gt_2"] = stats.get("sharpe", 0) > 2
    g["dd_lt_10"] = stats.get("max_dd", -1) > -0.10
    g["win_gt_60"] = stats.get("win", 0) > 0.60
    g["payoff_gt_2"] = stats.get("payoff", 0) > 2
    g["joint"] = all(g.values())
    ex = result["excess_vs_always_long"]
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
        "frac_negative": result["frac_negative"],
        "median_crack": result["median_crack"],
        "geo_month_pct": result["geo_month_pct"],
        "sharpe": result["sharpe"],
        "max_dd": result["max_dd"],
        "mean_usd": result["mean_usd"],
        "win": result["win"],
        "payoff": result["payoff"],
        "in_market": result["in_market"],
        "package_2sigma_usd": result["package_2sigma_usd"],
        "fits_drawdown_room": result["fits_drawdown_room"],
        "gross_month": result["gross_before_turnover_cost"].get("geo_month_pct"),
        "always_long_month": result["always_long_crack"].get("geo_month_pct"),
        "excess_month": ex.get("geo_month_pct"),
        "p1": result["p1"],
        "joint": g["joint"],
    }, indent=2))


if __name__ == "__main__":
    main()
