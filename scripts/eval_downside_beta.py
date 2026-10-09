"""Downside beta on the 15 mains. Sign frozen before the result.

At each month end, downside beta is the slope of the name on the equal-weight
market using only the prior 252 sessions where that market return was
negative. High downside beta is long, low downside beta is short. Top and
bottom 30%, dollar neutral, gross 1. The month-end weight earns the next
month. A name needs 40 down sessions. Roll gaps above 15% are dropped.
Per-contract one-way bps. One window.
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
OUT = Path(__file__).resolve().parents[1] / "models/downside_beta.json"
SYMS = list(COST_BPS)
WIN = 252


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
    return ret.where(ret.abs() <= 0.15)


def downside_row(window, market):
    m = market.reindex(window.index).to_numpy(dtype=float)
    out = {}
    for sym in window.columns:
        y = window[sym].to_numpy(dtype=float)
        mask = np.isfinite(y) & np.isfinite(m) & (m < 0)
        if int(mask.sum()) < 40:
            out[sym] = np.nan
            continue
        yy, mm = y[mask], m[mask]
        var = float(np.var(mm))
        if var <= 0:
            out[sym] = np.nan
            continue
        out[sym] = float(np.cov(yy, mm, ddof=0)[0, 1] / var)
    return out


def month_end_scores(ret):
    market = ret.mean(axis=1)
    month = ret.index.tz_convert(None).to_period("M")
    rows = []
    for _, block in ret.groupby(month):
        day = block.index[-1]
        window = ret.loc[:day].tail(WIN)
        if len(window) < 126:
            continue
        row = downside_row(window, market)
        row["day"] = day
        rows.append(row)
    return pd.DataFrame(rows).set_index("day").reindex(columns=ret.columns).sort_index()


def tail_weights(score):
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
    ret = panel()
    score = month_end_scores(ret)
    held = tail_weights(score)
    month = ret.index.tz_convert(None).to_period("M")
    score_month = held.groupby(held.index.tz_convert(None).to_period("M")).last()
    pos = score_month.shift(1).reindex(month).set_axis(ret.index).fillna(0.0)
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
    result = {
        "rule": "15 mains. Month-end downside beta over the prior 252 sessions, using only days the equal-weight market fell. Long the 30% with the highest downside beta, short the 30% with the lowest, dollar neutral, gross 1. That weight earns the next month. Drop |return|>15%. Per-contract one-way bps.",
        "sign": "long_high_downside_beta",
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
