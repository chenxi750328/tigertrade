"""Cross-sectional illiquidity on the 15 mains. Sign frozen before the result.

Amihud is the 20-day mean of |return| / (volume * close * contract multiplier).
High Amihud is long, low Amihud is short. Wednesday rebalance, top and bottom
30%, dollar neutral, gross 1, earn the next session. Roll days dropped.
Per-contract one-way bps. No cutoff search and no volatility scaling.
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
OUT = Path(__file__).resolve().parents[1] / "models/amihud.json"
# Contract specs, not fitted. SILmain volume matches the micro (1,000 oz) contract.
MULT = {
    "ESmain": 50, "NQmain": 20, "YMmain": 5, "RTYmain": 50,
    "GCmain": 100, "SILmain": 1000, "HGmain": 25000, "PLmain": 50,
    "CLmain": 1000, "NGmain": 10000, "ZNmain": 1000, "ZBmain": 1000,
    # Quotes are dollars per bushel, contract is 5,000 bushels. 50 would be
    # the point value only if the file stored cents.
    "ZCmain": 5000, "ZSmain": 5000, "ZWmain": 5000,
}


def panel():
    closes, vols = {}, {}
    for sym in COST_BPS:
        path = DATA / f"{sym}.csv"
        if not path.exists():
            continue
        df = load_ohlc(str(path), load_rolls(str(DATA / "rolls"), sym))
        df = df.copy()
        df["day"] = df.index.tz_convert("UTC").normalize()
        df = df[~df.index.duplicated()]
        df = df.drop_duplicates("day").set_index("day")
        closes[sym] = df["close"]
        vols[sym] = df["volume"]
    close = pd.DataFrame(closes).sort_index()
    vol = pd.DataFrame(vols).reindex(close.index)
    ret = close.pct_change(fill_method=None)
    ret = ret.where(ret.abs() <= 0.15)
    dollar = vol * close
    for sym, mult in MULT.items():
        if sym in dollar.columns:
            dollar[sym] = dollar[sym] * mult
    impact = ret.abs() / dollar.where(dollar > 0)
    score = impact.rolling(20, min_periods=10).mean()
    return score, ret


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
    score, ret = panel()
    score = score[score.index >= "2011-01-01"]
    ret = ret.reindex(score.index)
    held = wednesday_weights(score)
    pos = held.shift(1).fillna(0.0)
    cost_bps = pd.Series({s: COST_BPS.get(s, 3.0) for s in pos.columns})
    turn = pos.diff().abs().fillna(pos.abs())
    cost = (turn * cost_bps * 1e-4).sum(axis=1)
    net = ((pos * ret.fillna(0.0)).sum(axis=1) - cost).dropna()
    basket = ret.mean(axis=1).reindex(net.index)
    cov = net.rolling(252, min_periods=126).cov(basket).shift(1)
    var = basket.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var).replace([np.inf, -np.inf], np.nan)
    excess = (net - beta * basket).dropna()
    stats = summarize(net)
    result = {
        "rule": "15 mains. Long the 30% with the highest 20-day Amihud impact, short the 30% with the lowest. Wednesday, dollar neutral, gross 1, next session. Multipliers are contract specs. Per-contract one-way bps.",
        "sign": "long_illiquid",
        **stats,
        "in_market": float((pos.reindex(net.index).abs().sum(axis=1) > 0).mean()),
        "corr_with_equal_weight": float(net.corr(basket)),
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
        "payoff", "in_market", "corr_with_equal_weight", "excess_vs_lagged_beta",
        "halves", "gates")}, indent=2))


if __name__ == "__main__":
    main()
