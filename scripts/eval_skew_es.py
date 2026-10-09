"""SKEW timing on ES. Sign frozen before this file was joined to returns.

CBOE SKEW prices the equity-tail skew. The published direction is that a
richer skew lines up with lower subsequent equity returns. At each month end
the signal is the sign of the SKEW change over the prior 21 SKEW sessions:
SKEW up is short ES, SKEW down is long ES. That weight earns the next month.
No level cutoff and no z-score. ES roll gaps above 15% are dropped. Cost is
0.5 bp per unit position change.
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
SKEW_PATH = Path.home() / "trading_data/alt/SKEW_History.csv"
OUT = Path(__file__).resolve().parents[1] / "models/skew_es.json"
ONE_WAY = COST_BPS["ESmain"] * 1e-4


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


def es_returns():
    df = load_ohlc(str(DATA / "ESmain.csv"), load_rolls(str(DATA / "rolls"), "ESmain"))
    df = df.copy()
    df["day"] = df.index.tz_convert("UTC").normalize().tz_localize(None)
    df = df.drop_duplicates("day").set_index("day").sort_index()
    ret = df["close"].pct_change(fill_method=None)
    return ret.where(ret.abs() <= 0.15)


def skew_signal():
    raw = pd.read_csv(SKEW_PATH)
    raw["day"] = pd.to_datetime(raw["DATE"], format="%m/%d/%Y")
    skew = raw.drop_duplicates("day").set_index("day").sort_index()["SKEW"].astype(float)
    change = skew - skew.shift(21)
    return -np.sign(change).replace(0, np.nan)


def main():
    ret = es_returns()
    signal = skew_signal()
    month = ret.index.to_period("M")
    ends = ret.groupby(month).tail(1).index
    mapped = signal.reindex(ends, method="ffill")
    held = mapped.groupby(mapped.index.to_period("M")).last().shift(1)
    pos = held.reindex(month).set_axis(ret.index).fillna(0.0)
    turn = pos.diff().abs().fillna(pos.abs())
    net = (pos * ret.fillna(0.0) - ONE_WAY * turn).dropna()
    net = net[net.index >= "2011-01-01"]
    basket = ret.reindex(net.index).fillna(0.0)
    cov = net.rolling(252, min_periods=126).cov(basket).shift(1)
    var = basket.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var).replace([np.inf, -np.inf], np.nan)
    excess = (net - beta * basket).dropna()
    stats = summarize(net)
    result = {
        "rule": "Month-end sign of the CBOE SKEW change over the prior 21 SKEW sessions. SKEW up shorts ES, SKEW down longs ES. That weight earns the next month. No level cutoff, no z-score. Drop |ES return|>15%. 0.5 bp per unit position change.",
        "sign": "short_when_skew_rises",
        **stats,
        "in_market": float((pos.reindex(net.index).abs() > 0).mean()),
        "corr_with_es": float(net.corr(basket)),
        "es_buyhold": summarize(basket.replace(0, np.nan).dropna()),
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
        "days", "start", "end", "geo_month_pct", "sharpe", "max_dd", "win",
        "payoff", "in_market", "corr_with_es", "es_buyhold",
        "excess_vs_lagged_beta", "halves", "gates")}, indent=2))


if __name__ == "__main__":
    main()
