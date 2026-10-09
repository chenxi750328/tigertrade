"""Turtle system 1 on the 15 mains. Parameters fixed before the result.

Enter long when the close breaks the prior 20-session high, short when it
breaks the prior 20-session low. Exit a long under the prior 10-session low,
and a short above the prior 10-session high. The new position starts at the
next open. The overnight gap stays with the position already on. Equal weight
across names that have a position, gross 1, no volatility scaling. Roll gaps
above 15% are dropped. Per-contract one-way bps. No other entry window.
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
OUT = Path(__file__).resolve().parents[1] / "models/turtle_20_10.json"


def load_symbol(sym):
    path = DATA / f"{sym}.csv"
    df = load_ohlc(str(path), load_rolls(str(DATA / "rolls"), sym))
    df = df.copy()
    df["day"] = df.index.tz_convert("UTC").normalize()
    df = df.drop_duplicates("day").set_index("day").sort_index()
    return df


def state_frame(df):
    close = df["close"]
    hi20 = df["high"].rolling(20).max().shift(1)
    lo20 = df["low"].rolling(20).min().shift(1)
    hi10 = df["high"].rolling(10).max().shift(1)
    lo10 = df["low"].rolling(10).min().shift(1)
    state = np.zeros(len(df))
    cur = 0.0
    c = close.to_numpy()
    a, b, d, e = hi20.to_numpy(), lo20.to_numpy(), hi10.to_numpy(), lo10.to_numpy()
    for i in range(len(df)):
        if not np.isfinite(c[i]) or not np.isfinite(a[i]):
            state[i] = cur
            continue
        if cur <= 0 and c[i] > a[i]:
            cur = 1.0
        elif cur >= 0 and c[i] < b[i]:
            cur = -1.0
        elif cur > 0 and c[i] < e[i]:
            cur = 0.0
        elif cur < 0 and c[i] > d[i]:
            cur = 0.0
        state[i] = cur
    return pd.Series(state, index=df.index)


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


def weights(pos):
    gross = pos.abs().sum(axis=1).replace(0, np.nan)
    return pos.div(gross, axis=0).fillna(0.0)


def main():
    frames = {sym: load_symbol(sym) for sym in COST_BPS if (DATA / f"{sym}.csv").exists()}
    state = pd.DataFrame({sym: state_frame(df) for sym, df in frames.items()}).sort_index()
    close = pd.DataFrame({sym: df["close"] for sym, df in frames.items()}).reindex(state.index)
    opn = pd.DataFrame({sym: df["open"] for sym, df in frames.items()}).reindex(state.index)
    ret = close.pct_change(fill_method=None)
    ret = ret.where(ret.abs() <= 0.15)
    session = (close / opn - 1.0).where(ret.notna())
    overnight = (opn / close.shift(1) - 1.0)
    overnight = overnight.where(overnight.abs() <= 0.15)
    # state_t is known at the close. It is put on at the next open.
    w_old = weights(state.shift(2))
    w = weights(state.shift(1))
    cost_bps = pd.Series({s: COST_BPS.get(s, 3.0) for s in w.columns})
    turn = (w - w_old).abs()
    cost = (turn * cost_bps * 1e-4).sum(axis=1)
    gross = (w_old * overnight.fillna(0.0)).sum(axis=1) + (w * session.fillna(0.0)).sum(axis=1)
    net = (gross - cost).dropna()
    net = net[net.index >= "2011-01-01"]
    basket = ret.mean(axis=1).reindex(net.index)
    cov = net.rolling(252, min_periods=126).cov(basket).shift(1)
    var = basket.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var).replace([np.inf, -np.inf], np.nan)
    excess = (net - beta * basket).dropna()
    stats = summarize(net)
    result = {
        "rule": "15 mains. Turtle system 1: 20-session breakout entry, 10-session breakout exit. New weight at the next open; overnight gap stays with the weight already on. Equal weight, gross 1, no volatility scaling. Drop |move|>15%. Per-contract one-way bps.",
        "sign": "follow_breakout",
        **stats,
        "in_market": float((w.reindex(net.index).abs().sum(axis=1) > 0).mean()),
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
