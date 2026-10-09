"""12-minus-1 month time-series momentum on the 15 mains.

The sign is the published one: long when the return from 12 months ago to
1 month ago is positive, short when it is negative. Rebalance at month end,
and that weight earns the next month. Equal weight, gross 1, no volatility
scaling. Roll days are dropped. Cost is the existing one-way bps. One window.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ml_panel_walkforward import COST_BPS, load_rolls  # noqa: E402
from tf_edge_scaling import load_ohlc  # noqa: E402

DATA = Path.home() / "trading_data/kline/1d"
OUT = Path(__file__).resolve().parents[1] / "models/tsmom_12_1.json"
SYMS = list(COST_BPS)


def panel():
    frames = []
    for sym in SYMS:
        path = DATA / f"{sym}.csv"
        if not path.exists():
            continue
        df = load_ohlc(str(path), load_rolls(str(DATA / "rolls"), sym))
        df = df.copy()
        df["day"] = df.index.tz_convert("UTC").normalize()
        df["sym"] = sym
        frames.append(df.reset_index(drop=True)[["day", "sym", "close"]])
    px = pd.concat(frames, ignore_index=True)
    close = px.pivot(index="day", columns="sym", values="close").sort_index()
    ret = close.pct_change(fill_method=None)
    ret = ret.where(ret.abs() <= 0.15)
    return close, ret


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
    close, ret = panel()
    mom = close.shift(21) / close.shift(21 + 252) - 1.0
    signal = np.sign(mom).replace(0, np.nan)
    month = signal.index.tz_convert(None).to_period("M")
    month_end = signal.groupby(month).last()
    # The month-end signal earns the following month, not the month that produced it.
    held_month = month_end.shift(1)
    pos = held_month.reindex(month).set_axis(signal.index)
    gross = pos.abs().sum(axis=1).replace(0, np.nan)
    w = pos.div(gross, axis=0).fillna(0.0)
    cost_bps = pd.Series({s: COST_BPS.get(s, 3.0) for s in w.columns})
    turn = w.diff().abs().fillna(w.abs())
    cost = (turn * cost_bps * 1e-4).sum(axis=1)
    net = ((w * ret.fillna(0.0)).sum(axis=1) - cost).dropna()
    net = net[net.index >= "2011-01-01"]
    basket = ret.mean(axis=1).reindex(net.index)
    cov = net.rolling(252, min_periods=126).cov(basket).shift(1)
    var = basket.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var).replace([np.inf, -np.inf], np.nan)
    excess = (net - beta * basket).dropna()
    stats = summarize(net)
    result = {
        "rule": "15 mains. Sign of the return from 12 months ago to 1 month ago. Month-end signal earns the next month. Equal weight, gross 1, no volatility scaling. Drop |return|>15%. Per-contract one-way bps.",
        "sign": "follow_12_1",
        **stats,
        "in_market": float((w.reindex(net.index).abs().sum(axis=1) > 0).mean()),
        "names": int(close.shape[1]),
        "corr_with_equal_weight": float(net.corr(basket)),
        "equal_weight": summarize(basket.dropna()),
        "excess_vs_lagged_beta": summarize(excess),
        "halves": {
            "through_2017": summarize(net[net.index < "2018-01-01"]),
            "from_2018": summarize(net[net.index >= "2018-01-01"]),
        },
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
        "days", "start", "end", "names", "geo_month_pct", "sharpe", "max_dd",
        "win", "payoff", "in_market", "corr_with_equal_weight", "equal_weight",
        "excess_vs_lagged_beta", "halves", "gates")}, indent=2))


if __name__ == "__main__":
    main()
