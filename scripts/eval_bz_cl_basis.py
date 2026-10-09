"""Brent versus WTI. Sign frozen before the result.

Long the cheaper close and short the richer close, half of gross 1 each.
The signal is that close; it earns the next close-to-close. No z-score and
no minimum gap. A move above 15% is dropped. CL costs 1.9 bp per unit weight
change. BZ costs 2 bp. One rule.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

WIDE = Path.home() / "trading_data/kline/1d_wide"
OUT = Path(__file__).resolve().parents[1] / "models/bz_cl_basis.json"
COST = {"CL": 1.9e-4, "BZ": 2.0e-4}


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
    cl, bz = load("CLmain"), load("BZmain")
    close = pd.DataFrame({"CL": cl, "BZ": bz}).dropna()
    ret = close.pct_change(fill_method=None)
    ret = ret.where(ret.abs() <= 0.15)
    basis = close["BZ"] / close["CL"] - 1.0
    sign = np.sign(basis).replace(0, np.nan)
    w_bz = (-0.5 * sign).shift(1)
    w_cl = -w_bz
    w = pd.DataFrame({"CL": w_cl, "BZ": w_bz})
    turn = w.diff().abs().fillna(w.abs())
    cost = turn["CL"] * COST["CL"] + turn["BZ"] * COST["BZ"]
    net = (w["CL"] * ret["CL"] + w["BZ"] * ret["BZ"] - cost).dropna()
    basket = ret.mean(axis=1).reindex(net.index)
    cov = net.rolling(252, min_periods=126).cov(basket).shift(1)
    var = basket.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var).replace([np.inf, -np.inf], np.nan)
    excess = (net - beta * basket).dropna()
    stats = summarize(net)
    result = {
        "rule": "BZ versus CL. Long the cheaper close and short the richer close, half gross each, next session. No z-score and no minimum gap. Drop |move|>15%. CL 1.9 bp, BZ 2 bp, per unit weight change.",
        "sign": "long_cheap_barrel",
        "frac_bz_richer": float((basis > 0).mean()),
        "basis_abs_median": float(basis.abs().median()),
        **stats,
        "in_market": float((w["CL"].reindex(net.index).abs() > 0).mean()),
        "corr_with_equal_weight": float(net.corr(basket)),
        "excess_vs_lagged_beta": summarize(excess),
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
        "days", "start", "end", "frac_bz_richer", "basis_abs_median",
        "geo_month_pct", "sharpe", "max_dd", "win", "payoff", "in_market",
        "corr_with_equal_weight", "excess_vs_lagged_beta", "gates")}, indent=2))


if __name__ == "__main__":
    main()
