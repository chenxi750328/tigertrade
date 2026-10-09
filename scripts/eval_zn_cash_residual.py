#!/usr/bin/env python3
"""ZN versus the cash 10-year. Sign frozen before the result.

A modified duration of 7 is the textbook 10-year approximation, not a fit.
The surprise on day t is the futures close-to-close return minus -7 times the
cash yield change. It is known at the close. The next session is short when
the futures outran the cash yield, long when they lagged, from the open to
the close. No yield that day means flat. Do not fill a missing yield. Do not
change 7 after seeing the sample. 1.6bp to enter and 1.6bp to exit.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
ZN = Path.home() / "trading_data/kline/1d/ZNmain.csv"
YIELD = Path.home() / "trading_data/alt/DGS10.csv"
OUT = ROOT / "models/zn_cash_residual.json"
DURATION = 7.0
ONE_WAY = 1.6e-4


def summarize(net):
    net = net.dropna()
    if len(net) < 2:
        return {"days": int(len(net))}
    eq = (1.0 + net).cumprod()
    peak = eq.cummax()
    months = net.resample("ME").sum()
    up = net[net > 0]
    down = net[net < 0]
    return {
        "days": int(len(net)),
        "start": str(net.index.min().date()),
        "end": str(net.index.max().date()),
        "geo_month_pct": float(eq.iloc[-1] ** (1.0 / max(1, len(months))) - 1.0) * 100.0,
        "sharpe": float(net.mean() / net.std() * np.sqrt(252)) if net.std() > 0 else 0.0,
        "max_dd": float((eq / peak - 1.0).min()),
        "win": float((net > 0).mean()),
        "payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
    }


def _check_sign():
    # Yield unchanged, futures up 1 point, so the futures outran cash. Next day they fall.
    surprise = (101.0 / 100.0 - 1.0) - (-DURATION * 0.0)
    if not (surprise > 0):
        raise RuntimeError("an unchanged yield and a higher futures price was not a rich futures")
    earn = 99.0 / 101.0 - 1.0
    if not ((-1.0) * earn > 0):
        raise RuntimeError("shorting the rich futures was not a profit on the synthetic path")


def main():
    _check_sign()
    zn = pd.read_csv(ZN, usecols=["time", "open", "close"])
    zn["day"] = pd.to_datetime(zn["time"], utc=True).dt.normalize()
    zn = zn.drop_duplicates("day").set_index("day").sort_index()
    yld = pd.read_csv(YIELD, na_values=["."])
    yld["day"] = pd.to_datetime(yld["observation_date"], utc=True).dt.normalize()
    yld = yld.dropna(subset=["DGS10"]).drop_duplicates("day").set_index("day").sort_index()
    # Keep futures days that have no cash yield. An inner join would drop them
    # and let Monday's signal earn Wednesday, which the rule calls flat.
    both = zn.join(yld[["DGS10"]], how="left")
    both = both[(both["close"] > 0) & (both["open"] > 0)]
    actual = both["close"].pct_change()
    dy = both["DGS10"].diff() / 100.0
    surprise = actual - (-DURATION * dy)
    surprise = surprise.where(both["DGS10"].notna() & both["DGS10"].shift(1).notna())
    pos = -np.sign(surprise).shift(1)
    oc = both["close"] / both["open"] - 1.0
    pos = pos.where(oc.abs() <= 0.15, 0.0).fillna(0.0)
    gross = pos * oc
    cost = ONE_WAY * 2.0 * (pos.abs() > 0).astype(float)
    net = (gross - cost).dropna()
    gross = gross.reindex(net.index)
    basket = oc.reindex(net.index).fillna(0.0)
    cov = net.rolling(252, min_periods=126).cov(basket).shift(1)
    var = basket.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan)
    excess = (net - beta * basket).dropna()
    stats = summarize(net)
    result = {
        "rule": "Short ZN next session when yesterday's close-to-close outran a duration-7 cash 10-year move, else long. Open to close. Flat if that yield is missing. 1.6bp each side. Duration stays 7.",
        "sign": "fade_futures_that_outran_cash",
        "duration": DURATION,
        **stats,
        "gross_before_round_trip": summarize(gross),
        "in_market": float((pos.reindex(net.index).abs() > 0).mean()),
        "frac_short": float((pos.reindex(net.index) < 0).mean()),
        "buyhold_open_to_close": summarize(basket),
        "excess": summarize(excess),
        "corr_with_buyhold": float(net.corr(basket)) if net.std() > 0 else 0.0,
        "gates": {},
    }
    g = result["gates"]
    g["month_gt_5"] = stats.get("geo_month_pct", 0) > 5
    g["sharpe_gt_2"] = stats.get("sharpe", 0) > 2
    g["dd_lt_10"] = stats.get("max_dd", -1) > -0.10
    g["win_gt_60"] = stats.get("win", 0) > 0.60
    g["payoff_gt_2"] = stats.get("payoff", 0) > 2
    g["joint"] = all(g.values())
    ex = result["excess"]
    result["p1"] = {
        "month_gt_1_5": stats.get("geo_month_pct", 0) > 1.5,
        "sharpe_gt_1": stats.get("sharpe", 0) > 1.0,
        "dd_lt_12": stats.get("max_dd", -1) > -0.12,
        "win_gt_52": stats.get("win", 0) > 0.52,
        "excess_month_positive": ex.get("geo_month_pct", 0) > 0,
    }
    result["p1"]["joint"] = all(result["p1"].values())
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({
        "days": result["days"], "geo_month_pct": result["geo_month_pct"],
        "sharpe": result["sharpe"], "max_dd": result["max_dd"],
        "win": result["win"], "payoff": result["payoff"],
        "in_market": result["in_market"], "frac_short": result["frac_short"],
        "corr_with_buyhold": result["corr_with_buyhold"],
        "excess_month": ex.get("geo_month_pct"), "excess_sharpe": ex.get("sharpe"),
        "p1": result["p1"], "joint": g["joint"],
    }, indent=2))


if __name__ == "__main__":
    main()
