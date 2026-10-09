"""Micro gold versus the full contract. Sign frozen before the result.

Both quotes are dollars per ounce. Long the cheaper one and short the richer
one, half of gross 1 each. The signal is the close; it earns the next
close-to-close. No z-score and no minimum gap. A move above 15% is dropped.
GC costs 0.4 bp per unit weight change. MGC costs 2 bp. One rule.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

WIDE = Path.home() / "trading_data/kline/1d_wide"
OUT = Path(__file__).resolve().parents[1] / "models/mgc_gc_basis.json"
COST = {"GC": 0.4e-4, "MGC": 2.0e-4}


def load(sym):
    df = pd.read_csv(WIDE / f"{sym}.csv")
    df["day"] = pd.to_datetime(df["time"], utc=True).dt.normalize()
    return df.drop_duplicates("day").set_index("day").sort_index()["close"].astype(float)


def summarize(net):
    net = net.dropna()
    if len(net) < 2:
        return {"days": int(len(net))}
    eq = (1.0 + net).cumprod()
    peak = eq.cummax()
    months = net.resample("ME").sum()
    up, down = net[net > 0], net[net < 0]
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


def main():
    gc, mgc = load("GCmain"), load("MGCmain")
    close = pd.DataFrame({"GC": gc, "MGC": mgc}).dropna()
    ret = close.pct_change(fill_method=None)
    ret = ret.where(ret.abs() <= 0.15)
    basis = close["MGC"] / close["GC"] - 1.0
    sign = np.sign(basis).replace(0, np.nan)
    # Positive basis means the micro is richer, so short the micro.
    w_mgc = (-0.5 * sign).shift(1)
    w_gc = -w_mgc
    w = pd.DataFrame({"GC": w_gc, "MGC": w_mgc})
    turn = w.diff().abs().fillna(w.abs())
    cost = turn["GC"] * COST["GC"] + turn["MGC"] * COST["MGC"]
    net = (w["GC"] * ret["GC"] + w["MGC"] * ret["MGC"] - cost).dropna()
    net = net[net.index >= "2017-01-01"]
    stats = summarize(net)
    result = {
        "rule": "MGC versus GC, both per ounce. Long the cheaper close and short the richer close, half gross each, next session. No z-score and no minimum gap. Drop |move|>15%. GC 0.4 bp, MGC 2 bp, per unit weight change.",
        "sign": "long_cheap_ounce",
        "basis_abs_median": float(basis.reindex(net.index).abs().median()),
        **stats,
        "in_market": float((w["GC"].reindex(net.index).abs() > 0).mean()),
        "gates": {},
    }
    g = result["gates"]
    g["month_gt_5"] = stats.get("geo_month_pct", 0) > 5
    g["sharpe_gt_2"] = stats.get("sharpe", 0) > 2
    g["dd_lt_10"] = stats.get("max_dd", -1) > -0.10
    g["win_gt_60"] = stats.get("win", 0) > 0.60
    g["payoff_gt_2"] = stats.get("payoff", 0) > 2
    g["joint"] = all(g.values())
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: result[k] for k in (
        "days", "start", "end", "basis_abs_median", "geo_month_pct", "sharpe",
        "max_dd", "win", "payoff", "in_market", "gates")}, indent=2))


if __name__ == "__main__":
    main()
