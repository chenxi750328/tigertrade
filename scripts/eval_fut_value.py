"""Cross-sectional commodity value. Sign frozen before the result.

Asness, Moskowitz, Pedersen: the commodity value score is the negative of the
return from 60 months ago to 12 months ago. The recent year is left out so
this is not 12-1 momentum. High past return is short, low past return is
long. Top and bottom 30%, dollar neutral, gross 1. The month-end weight
earns the next month. Roll gaps above 15% add nothing to the long-window
return and are dropped from the daily book. Per-contract one-way bps.
One window. A better half is not a new rule.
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
OUT = Path(__file__).resolve().parents[1] / "models/fut_value.json"
SYMS = list(COST_BPS)
FAR = 60
NEAR = 12


def panel_close():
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
    return px.pivot(index="day", columns="sym", values="close").sort_index()


def long_window_return(close):
    """Return from 60 months back to 12 months back. Rolls do not count."""
    log_ret = np.log(close).diff()
    log_ret = log_ret.where(log_ret.abs() <= np.log(1.15))
    alive = close.notna()
    cump = log_ret.fillna(0.0).cumsum().where(alive)
    month = close.index.tz_convert(None).to_period("M")
    cump_m = cump.groupby(month).last()
    alive_m = alive.groupby(month).last()
    long_ret = cump_m.shift(NEAR) - cump_m.shift(FAR)
    ok = alive_m.shift(FAR).astype("boolean") & alive_m.shift(NEAR).astype("boolean")
    return long_ret.where(ok.fillna(False))


def tail_weights(score):
    held = pd.DataFrame(0.0, index=score.index, columns=score.columns)
    for day, row in score.iterrows():
        if int(row.notna().sum()) < 8:
            continue
        rank = (-row).rank(pct=True)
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


def _check_sign():
    """A name that rose over the far window must be short versus one that fell."""
    idx = pd.date_range("2000-01-03", periods=80 * 21, freq="B", tz="UTC")
    rose = pd.Series(np.linspace(100, 200, len(idx)), index=idx)
    fell = pd.Series(np.linspace(200, 100, len(idx)), index=idx)
    flat = pd.Series(100.0, index=idx)
    close = pd.DataFrame({"rose": rose, "fell": fell, **{f"f{i}": flat for i in range(6)}})
    score = long_window_return(close)
    last = score.dropna(how="any").iloc[-1]
    if not (last["rose"] > last["fell"]):
        raise RuntimeError("value window signed the wrong way")
    w = tail_weights(score.dropna(how="any"))
    if not (w.iloc[-1]["rose"] < 0 and w.iloc[-1]["fell"] > 0):
        raise RuntimeError("value book is not long the past loser")


def main():
    _check_sign()
    close = panel_close()
    ret = close.pct_change(fill_method=None)
    ret = ret.where(ret.abs() <= 0.15)
    score = long_window_return(close)
    held = tail_weights(score)
    month = ret.index.tz_convert(None).to_period("M")
    pos = held.shift(1).reindex(month).set_axis(ret.index).fillna(0.0)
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
        "rule": "15 mains. Month-end return from 60 months ago to 12 months ago, roll gaps excluded. Short the 30% with the highest past return, long the 30% with the lowest, dollar neutral, gross 1. That weight earns the next month. Drop |return|>15%. Per-contract one-way bps.",
        "sign": "long_past_loser",
        **stats,
        "in_market": float((pos.reindex(net.index).abs().sum(axis=1) > 0).mean()),
        "corr_with_equal_weight": float(net.corr(basket)),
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
        "payoff", "in_market", "corr_with_equal_weight", "equal_weight",
        "excess_vs_lagged_beta", "gates")}, indent=2))


if __name__ == "__main__":
    main()
