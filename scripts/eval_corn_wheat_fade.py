#!/usr/bin/env python3
"""Corn minus wheat, one contract each. Sign frozen before the result.

Corn and wheat are feed substitutes, so yesterday's close-to-close gap is
faded. The next session is short the one that outperformed and long the other,
from the open to the close. No z-score. A leg that moves more than 15% is
dropped. Cost is the panel's one-way rate, 6.7bp corn and 5.5bp wheat, paid
on the way in and the way out. One lot is the position this account can hold.
Do not reverse the fade after seeing the sample.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
WIDE = Path.home() / "trading_data/kline/1d_wide"
OUT = ROOT / "models" / "corn_wheat_fade.json"
EQUITY = 50884.01
CORN_BPS = 6.7e-4
WHEAT_BPS = 5.5e-4
BUSHELS = 5000.0


def load(sym):
    frame = pd.read_csv(WIDE / f"{sym}main.csv", usecols=["time", "open", "close"])
    frame["day"] = pd.to_datetime(frame["time"], utc=True).dt.strftime("%Y-%m-%d")
    return frame.drop_duplicates("day", keep="last").set_index("day").sort_index()


def summarize(dollar):
    dollar = dollar.dropna()
    ret = dollar / EQUITY
    eq = (1.0 + ret).cumprod()
    peak = eq.cummax()
    months = ret.resample("ME").sum() if isinstance(ret.index, pd.DatetimeIndex) else None
    up = dollar[dollar > 0]
    down = dollar[dollar < 0]
    out = {
        "days": int(len(dollar)),
        "mean_usd": float(dollar.mean()),
        "sharpe": float(ret.mean() / ret.std() * np.sqrt(252)) if ret.std() > 0 else 0.0,
        "max_dd": float((eq / peak - 1.0).min()),
        "max_dd_usd": float((eq - peak).min() * EQUITY),
        "win": float((dollar > 0).mean()),
        "payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
    }
    if months is not None:
        out["start"] = str(pd.Timestamp(dollar.index.min()).date())
        out["end"] = str(pd.Timestamp(dollar.index.max()).date())
        out["geo_month_pct"] = float(eq.iloc[-1] ** (1.0 / max(1, len(months))) - 1.0) * 100.0
    return out


def _check_sign():
    # Corn outperformed yesterday, so today is short corn and long wheat.
    gap = (110.0 / 100.0 - 1.0) - (100.0 / 100.0 - 1.0)
    if not (gap > 0):
        raise RuntimeError("synthetic corn outperformance was not positive")
    fade = -1.0
    gross = fade * BUSHELS * ((100.0 - 110.0) - (110.0 - 100.0))
    if not (gross > 0):
        raise RuntimeError("fading the richer grain was not a profit on the synthetic path")


def main():
    _check_sign()
    corn = load("ZC").add_suffix("_c")
    wheat = load("ZW").add_suffix("_w")
    both = corn.join(wheat, how="inner")
    both = both[(both["open_c"] > 0) & (both["open_w"] > 0) & (both["close_c"] > 0) & (both["close_w"] > 0)]
    both.index = pd.to_datetime(both.index)
    gap = both["close_c"].pct_change() - both["close_w"].pct_change()
    fade = -np.sign(gap).shift(1)
    oc_c = both["close_c"] - both["open_c"]
    oc_w = both["close_w"] - both["open_w"]
    bad = (oc_c.abs() / both["open_c"] > 0.15) | (oc_w.abs() / both["open_w"] > 0.15)
    fade = fade.where(~bad, 0.0).fillna(0.0)
    gross = fade * BUSHELS * (oc_c - oc_w)
    cost = (fade.abs() > 0).astype(float) * BUSHELS * (
        both["open_c"] * CORN_BPS * 2.0 + both["open_w"] * WHEAT_BPS * 2.0
    )
    net = (gross - cost).dropna()
    stats = summarize(net)
    result = {
        "rule": "One corn contract versus one wheat contract. Fade yesterday's close-to-close gap. Next session open to close. 6.7bp corn and 5.5bp wheat, in and out. No z-score. Scaled to the 50884 dollar commodity baseline.",
        "sign": "fade_the_grain_that_outperformed",
        **stats,
        "gross_before_round_trip": summarize(gross.reindex(net.index)),
        "in_market": float((fade.reindex(net.index).abs() > 0).mean()),
        "gates": {},
    }
    g = result["gates"]
    g["month_gt_5"] = stats.get("geo_month_pct", 0) > 5
    g["sharpe_gt_2"] = stats.get("sharpe", 0) > 2
    g["dd_lt_10"] = stats.get("max_dd", -1) > -0.10
    g["win_gt_60"] = stats.get("win", 0) > 0.60
    g["payoff_gt_2"] = stats.get("payoff", 0) > 2
    g["joint"] = all(g.values())
    result["p1"] = {
        "month_gt_1_5": stats.get("geo_month_pct", 0) > 1.5,
        "sharpe_gt_1": stats.get("sharpe", 0) > 1.0,
        "dd_lt_12": stats.get("max_dd", -1) > -0.12,
        "win_gt_52": stats.get("win", 0) > 0.52,
    }
    result["p1"]["joint"] = all(result["p1"].values())
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: result[k] for k in (
        "days", "start", "end", "geo_month_pct", "sharpe", "max_dd", "max_dd_usd",
        "win", "payoff", "mean_usd", "in_market", "p1", "gates")}, indent=2))


if __name__ == "__main__":
    main()
