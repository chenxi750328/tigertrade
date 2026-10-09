"""Swap-dealer and asset-manager pressure. Sign frozen before the result.

The column is (swap or asset-manager long - short) / open interest. Commodity
files spell the short side with two underscores, so it was parsed and then
dropped. The position is the opposite of that ratio, the same rule as the
producer book, with no z-score. A report older than 12 calendar days is flat.
What remains is shifted four trading days. Equal weight, gross 1.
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
COT = Path.home() / "trading_data/alt/cot_features.csv"
OUT = Path(__file__).resolve().parents[1] / "models/sw_hedge.json"
SYMS = list(COST_BPS)
LAG = 4
MAX_AGE_DAYS = 12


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


def hedge_weights(ret, cot, kind):
    idx = ret.index.tz_convert(None)
    raw = pd.DataFrame(index=idx, columns=ret.columns, dtype=float)
    for sym in ret.columns:
        col = f"cot_{sym.replace('main', '')}_{kind}"
        if col not in cot.columns:
            continue
        series = cot[col].copy()
        series.index = pd.to_datetime(series.index)
        known = series.dropna()
        spine = known.index.union(idx)
        values = known.reindex(spine).sort_index().ffill().reindex(idx)
        origin = pd.Series(known.index, index=known.index).reindex(spine).sort_index().ffill().reindex(idx)
        age = (pd.DatetimeIndex(idx) - pd.DatetimeIndex(pd.to_datetime(origin.to_numpy()))).days
        values = values.where(pd.Series(age, index=idx) <= MAX_AGE_DAYS)
        values = values.shift(LAG)
        raw[sym] = -np.sign(values.to_numpy(dtype=float))
        raw.loc[values.isna(), sym] = np.nan
    raw = raw.fillna(0.0)
    gross = raw.abs().sum(axis=1).replace(0, np.nan)
    weights = raw.div(gross, axis=0).fillna(0.0)
    weights.index = ret.index
    return weights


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


def _check_sign():
    idx = pd.bdate_range("2020-01-01", periods=30)
    ret = pd.DataFrame({"SILmain": np.zeros(len(idx))}, index=idx.tz_localize("UTC"))
    cot = pd.DataFrame({"cot_SIL_sw_ratio": [-0.2]}, index=pd.to_datetime(["2020-01-02"]))
    w = hedge_weights(ret, cot, "sw_ratio")
    used = w["SILmain"].replace(0, np.nan).dropna()
    if used.empty or not (used.iloc[0] > 0):
        raise RuntimeError("swap net short was not a long")
    cot_long = pd.DataFrame({"cot_SIL_sw_ratio": [0.3]}, index=pd.to_datetime(["2020-01-02"]))
    short = hedge_weights(ret, cot_long, "sw_ratio")["SILmain"].replace(0, np.nan).dropna()
    if short.empty or not (short.iloc[0] < 0):
        raise RuntimeError("swap net long was not a short")


def main():
    _check_sign()
    ret = panel()
    cot = pd.read_csv(COT, index_col=0, parse_dates=True)
    pos = hedge_weights(ret, cot, "sw_ratio")
    producer = hedge_weights(ret, cot, "pm_ratio")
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
    prod = producer.reindex(aligned.index)
    result = {
        "rule": "15 mains. Position is the opposite of swap-dealer or asset-manager net length over open interest. A report older than 12 calendar days is flat. What remains is shifted four trading days. Equal weight, gross 1. No z-score. Drop |return|>15%. Per-contract one-way bps.",
        "sign": "long_when_swaps_short",
        **stats,
        "in_market": float((aligned.abs().sum(axis=1) > 0).mean()),
        "corr_with_equal_weight": float(net.corr(basket)),
        "corr_with_producer_book": float(aligned.stack().corr(prod.stack())),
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
        "payoff", "in_market", "corr_with_equal_weight", "corr_with_producer_book",
        "equal_weight", "excess_vs_lagged_beta", "gates")}, indent=2))


if __name__ == "__main__":
    main()
