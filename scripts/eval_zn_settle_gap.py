#!/usr/bin/env python3
"""ZN close versus its own settlement. Sign frozen before the result.

This is not the two-month silver settlement spread. One continuous contract.
The gap is that session's close minus its settlement, known when the daily
bar is published. The next session is short if the close was above the
settlement, long if it was below, from the open to the close. Equal means
flat. No minimum gap. 1.6bp to enter and 1.6bp to exit. One lot.
Do not reverse the fade after seeing the sample.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DAILY = Path.home() / "trading_data/kline/1d/ZNmain.csv"
OI = Path.home() / "trading_data/kline/oi/ZNmain.csv"
OUT = ROOT / "models/zn_settle_gap.json"
EQUITY = 50884.01
MULT = 1000.0
ONE_WAY = 1.6e-4
TICK = 1.0 / 64.0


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
    # Close 101, settlement 100: the close is rich. Next session 101 to 99.
    gap = 101.0 - 100.0
    if not (gap > 0):
        raise RuntimeError("synthetic close was not above settlement")
    pos = -1.0
    gross = pos * (99.0 - 101.0) * MULT
    if not (gross > 0):
        raise RuntimeError("shorting a rich close was not a profit on the synthetic path")


def main():
    _check_sign()
    daily = pd.read_csv(DAILY, usecols=["time", "open", "close"])
    daily["day"] = pd.to_datetime(daily["time"], utc=True).dt.strftime("%Y-%m-%d")
    daily = daily.drop_duplicates("day", keep="last").set_index("day").sort_index()
    oi = pd.read_csv(OI, usecols=["time", "close", "settlement"])
    oi["day"] = pd.to_datetime(oi["time"], unit="ms", utc=True).dt.strftime("%Y-%m-%d")
    oi = oi.drop_duplicates("day", keep="last").set_index("day").sort_index()
    both = daily.join(oi[["close", "settlement"]].rename(columns={"close": "oi_close"}), how="inner")
    both = both[(both["open"] > 0) & (both["close"] > 0) & (both["settlement"] > 0)]
    disagree = (both["close"] - both["oi_close"]).abs() > TICK + 1e-9
    if float(disagree.mean()) > 0.01:
        result = {
            "rule": "aborted: daily close and the open-interest file close disagree",
            "sign": "fade_close_above_settlement",
            "scored": False,
            "frac_close_disagrees": float(disagree.mean()),
        }
        OUT.write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result, indent=2))
        return
    both.index = pd.to_datetime(both.index)
    gap = both["close"] - both["settlement"]
    pos = -np.sign(gap).shift(1)
    oc = both["close"] - both["open"]
    bad = (oc.abs() / both["open"]) > 0.15
    pos = pos.where(~bad, 0.0).fillna(0.0)
    gross = pos * oc * MULT
    cost = (pos.abs() > 0).astype(float) * both["open"] * MULT * ONE_WAY * 2.0
    net = (gross - cost).dropna()
    gross = gross.reindex(net.index)
    basket = (oc * MULT).reindex(net.index).fillna(0.0)
    ret = net / EQUITY
    bret = basket / EQUITY
    cov = ret.rolling(252, min_periods=126).cov(bret).shift(1)
    var = bret.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan)
    excess = ((ret - beta * bret) * EQUITY).dropna()
    stats = summarize(net)
    result = {
        "rule": "Short one ZN next session when yesterday's close was above its settlement, else long. Open to close. Equal gap is flat. No minimum gap. 1.6bp each side.",
        "sign": "fade_close_above_settlement",
        "scored": True,
        "frac_close_disagrees": float(disagree.mean()),
        "frac_nonzero_gap": float((gap.abs() > 0).mean()),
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
        "days": result["days"],
        "geo_month_pct": result["geo_month_pct"],
        "sharpe": result["sharpe"],
        "max_dd": result["max_dd"],
        "mean_usd": result["mean_usd"],
        "win": result["win"],
        "payoff": result["payoff"],
        "in_market": result["in_market"],
        "frac_short": result["frac_short"],
        "frac_nonzero_gap": result["frac_nonzero_gap"],
        "gross_month": result["gross_before_round_trip"].get("geo_month_pct"),
        "excess_month": ex.get("geo_month_pct"),
        "excess_sharpe": ex.get("sharpe"),
        "p1": result["p1"],
        "joint": g["joint"],
    }, indent=2))


if __name__ == "__main__":
    main()
