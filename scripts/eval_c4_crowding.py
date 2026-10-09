"""Top-4 trader concentration. Sign frozen before the result.

CFTC reports the share of open interest held by the largest four traders on
the long side and on the short side. The gap is long share minus short share.
The position is the opposite of that gap: when the largest four are more
concentrated on the long side, be short, and the reverse. No z-score and no
cutoff. A report older than 12 calendar days is flat. What remains is shifted
four trading days. Equal weight, gross 1.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_sw_hedge import hedge_weights, panel, summarize  # noqa: E402

COT = Path.home() / "trading_data/alt/cot_features.csv"
OUT = Path(__file__).resolve().parents[1] / "models/c4_crowding.json"


def _check_sign():
    idx = pd.bdate_range("2020-01-01", periods=30)
    ret = pd.DataFrame({"SILmain": np.zeros(len(idx))}, index=idx.tz_localize("UTC"))
    # Short side more concentrated: gap is negative, position is long.
    cot = pd.DataFrame({"cot_SIL_c4_gap": [-10.0]}, index=pd.to_datetime(["2020-01-02"]))
    used = hedge_weights(ret, cot, "c4_gap")["SILmain"].replace(0, np.nan).dropna()
    if used.empty or not (used.iloc[0] > 0):
        raise RuntimeError("crowded shorts were not a long")
    crowded_long = pd.DataFrame({"cot_SIL_c4_gap": [8.0]}, index=pd.to_datetime(["2020-01-02"]))
    short = hedge_weights(ret, crowded_long, "c4_gap")["SILmain"].replace(0, np.nan).dropna()
    if short.empty or not (short.iloc[0] < 0):
        raise RuntimeError("crowded longs were not a short")


def main():
    _check_sign()
    ret = panel()
    cot = pd.read_csv(COT, index_col=0, parse_dates=True)
    pos = hedge_weights(ret, cot, "c4_gap")
    swap = hedge_weights(ret, cot, "sw_ratio")
    from ml_panel_walkforward import COST_BPS  # noqa: E402

    cost_bps = pd.Series({s: COST_BPS.get(s, 3.0) for s in pos.columns})
    turn = pos.diff().abs().fillna(pos.abs())
    cost = (turn * cost_bps * 1e-4).sum(axis=1)
    net = ((pos * ret.fillna(0.0)).sum(axis=1) - cost).dropna()
    net = net[net.index >= "2011-01-01"]
    basket = ret.mean(axis=1).reindex(net.index)
    cov = net.rolling(252, min_periods=126).cov(basket).shift(1)
    var = basket.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var).replace([np.inf, -np.inf], np.nan)
    excess = (net - beta * basket).dropna()
    stats = summarize(net)
    aligned = pos.reindex(net.index)
    sw = swap.reindex(aligned.index)
    result = {
        "rule": "15 mains. Position is the opposite of (top-4 long concentration minus top-4 short concentration). A report older than 12 calendar days is flat. What remains is shifted four trading days. Equal weight, gross 1. No z-score. Drop |return|>15%. Per-contract one-way bps.",
        "sign": "fade_the_more_concentrated_side",
        **stats,
        "in_market": float((aligned.abs().sum(axis=1) > 0).mean()),
        "corr_with_equal_weight": float(net.corr(basket)),
        "corr_with_swap_book": float(aligned.stack().corr(sw.stack())),
        "equal_weight": summarize(basket.dropna()),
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
        "days", "start", "end", "geo_month_pct", "sharpe", "max_dd", "win",
        "payoff", "in_market", "corr_with_equal_weight", "corr_with_swap_book",
        "excess_vs_lagged_beta", "gates")}, indent=2))


if __name__ == "__main__":
    main()
