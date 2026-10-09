"""Cross-sectional fade of the daily close location. Sign frozen before the result.

IBS = (close - low) / (high - low). A close near the high is short, a close near
the low is long. Top and bottom 30%, dollar neutral, gross 1, known at the close
and earned on the next close-to-close. The 15 mains already on disk. Roll days
dropped. Cost is the existing per-contract one-way bps on the weight change.
No threshold and no lookback search.
"""
import json
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ml_panel_walkforward import COST_BPS, load_rolls  # noqa: E402
from tf_edge_scaling import load_ohlc  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DATA = Path.home() / "trading_data/kline/1d"
OUT = ROOT / "models/ibs_fade.json"
SYMS = list(COST_BPS)
START = "2011-01-01"


def panel():
    frames = []
    for sym in SYMS:
        path = DATA / f"{sym}.csv"
        if not path.exists():
            continue
        df = load_ohlc(str(path), load_rolls(str(DATA / "rolls"), sym))
        df = df.copy()
        df["day"] = df.index.tz_convert("UTC").normalize()
        span = df["high"] - df["low"]
        df["ibs"] = np.where(span > 0, (df["close"] - df["low"]) / span, np.nan)
        df["ret"] = df["close"].pct_change()
        df["sym"] = sym
        frames.append(df.reset_index(drop=True)[["day", "sym", "ibs", "ret"]])
    px = pd.concat(frames, ignore_index=True)
    ibs = px.pivot(index="day", columns="sym", values="ibs").sort_index()
    ret = px.pivot(index="day", columns="sym", values="ret").sort_index()
    ret = ret.where(ret.abs() <= 0.15)
    return ibs, ret


def daily_weights(score):
    held = pd.DataFrame(0.0, index=score.index, columns=score.columns)
    for day, row in score.iterrows():
        if int(row.notna().sum()) < 8:
            continue
        rank = row.rank(pct=True)
        w = (rank - 0.5) * 2.0
        w = w.where(w.abs() >= 0.4)
        w = w - w.mean()
        gross = float(w.abs().sum())
        if gross and np.isfinite(gross):
            held.loc[day] = (w / gross).fillna(0.0).to_numpy()
    return held


def summarize(net):
    net = net.dropna()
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
    ibs, ret = panel()
    score = (-ibs).loc[lambda s: s.index >= pd.Timestamp(START, tz="UTC")]
    ret = ret.reindex(index=score.index, columns=score.columns)
    held = daily_weights(score)
    pos = held.shift(1).fillna(0.0)
    gross = (pos * ret).sum(axis=1)
    cost_bps = pd.Series({s: COST_BPS.get(s, 3.0) for s in pos.columns})
    turn = pos.diff().abs().fillna(pos.abs())
    cost = (turn * cost_bps * 1e-4).sum(axis=1)
    net = (gross - cost).dropna()
    basket = ret.mean(axis=1).reindex(net.index)
    cov = net.rolling(252, min_periods=126).cov(basket).shift(1)
    var = basket.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var).replace([np.inf, -np.inf], np.nan)
    excess = (net - beta * basket).dropna()
    stats = summarize(net)
    result = {
        "rule": "15 mains, fade IBS each day: short the 30% that closed nearest the high, long the 30% that closed nearest the low, dollar neutral, gross 1, next close-to-close, per-contract one-way bps. Roll days dropped.",
        "sign": "fade_ibs",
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
    g["month_gt_5"] = result["geo_month_pct"] > 5
    g["sharpe_gt_2"] = result["sharpe"] > 2
    g["dd_lt_10"] = result["max_dd"] > -0.10
    g["win_gt_60"] = result["win"] > 0.60
    g["payoff_gt_2"] = result["payoff"] > 2
    g["joint"] = all(g.values())
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: result[k] for k in (
        "days", "start", "end", "geo_month_pct", "sharpe", "max_dd", "win", "payoff",
        "in_market", "corr_with_equal_weight", "excess_vs_lagged_beta", "halves", "gates")}, indent=2))


if __name__ == "__main__":
    main()
