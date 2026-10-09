"""Lottery book on the 15 mains. Sign frozen before the result: fade the maximum day.

Same rule as the HK book. The score is the negative of the maximum daily
return over the last 21 sessions. Wednesday, top and bottom 30%, dollar
neutral, gross 1, earn the next session. Roll gaps already removed by
load_ohlc, and a remaining move above 15% is dropped. Per-contract one-way
bps. No other window.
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
OUT = Path(__file__).resolve().parents[1] / "models/fut_max.json"
START = "2011-01-01"


def load_symbol(sym):
    path = DATA / f"{sym}.csv"
    df = load_ohlc(str(path), load_rolls(str(DATA / "rolls"), sym))
    df = df.copy()
    df["day"] = df.index.tz_convert("UTC").normalize()
    return df.drop_duplicates("day").set_index("day").sort_index()["close"]


def wednesday_weights(score):
    held = pd.DataFrame(0.0, index=score.index, columns=score.columns)
    last = None
    for day, row in score.iterrows():
        if int(row.notna().sum()) >= 8 and int(day.dayofweek) == 2:
            rank = row.rank(pct=True)
            w = (rank - 0.5) * 2.0
            w = w.where(w.abs() >= 0.4)
            w = w - w.mean()
            gross = float(w.abs().sum())
            if gross and np.isfinite(gross):
                last = (w / gross).reindex(score.columns)
        if last is not None:
            held.loc[day] = last.fillna(0.0).to_numpy()
    return held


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
    close = pd.DataFrame({sym: load_symbol(sym) for sym in COST_BPS}).sort_index()
    raw = close.pct_change(fill_method=None)
    ret = raw.where(raw.abs() <= 0.15)
    score = -raw.clip(upper=0.50).rolling(21, min_periods=15).max()
    idx = score.index[score.index >= START]
    score = score.reindex(idx)
    ret = ret.reindex(idx)
    held = wednesday_weights(score)
    pos = held.shift(1).fillna(0.0)
    cost_bps = pd.Series({s: COST_BPS.get(s, 3.0) for s in pos.columns})
    turn = pos.diff().abs().fillna(pos.abs())
    cost = (turn * cost_bps * 1e-4).sum(axis=1)
    net = ((pos * ret).sum(axis=1) - cost).dropna()
    net = net[net.index >= START]
    basket = ret.mean(axis=1).reindex(net.index)
    cov = net.rolling(252, min_periods=126).cov(basket).shift(1)
    var = basket.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var).replace([np.inf, -np.inf], np.nan)
    excess = (net - beta * basket).dropna()
    stats = summarize(net)
    result = {
        "rule": "15 mains. Wednesday, short the 30% with the highest 21-session maximum daily return and long the 30% with the lowest, dollar neutral, gross 1, next session. Roll gaps dropped. Per-contract one-way bps. Sign fades the lottery day.",
        "sign": "fade_max",
        **stats,
        "in_market": float((pos.reindex(net.index).abs().sum(axis=1) > 0).mean()),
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
        "days", "start", "end", "geo_month_pct", "sharpe", "max_dd", "win",
        "payoff", "in_market", "corr_with_equal_weight", "equal_weight",
        "excess_vs_lagged_beta", "halves", "gates")}, indent=2))


if __name__ == "__main__":
    main()
