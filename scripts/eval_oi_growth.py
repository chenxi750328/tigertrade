"""Cross-sectional open-interest growth. Sign frozen before the result.

Hong and Yogo: open-interest growth predicts the next return, so the book is
long the high growth and short the low growth. This is not the already-scored
rule that follows today's price only when open interest rose. One window, the
past 252 sessions, at month-end. A one-day open-interest move larger than 50%
adds nothing, because those jumps line up with contract rolls. The latest
1000 daily bars are the whole sample. Do not page further and do not flip.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ml_panel_walkforward import COST_BPS  # noqa: E402

OI_DIR = Path.home() / "trading_data/kline/oi"
OUT = Path(__file__).resolve().parents[1] / "models/oi_growth.json"
SYMS = list(COST_BPS)
LOOK = 252
ROLL = float(np.log(1.5))


def panel():
    closes, ois = {}, {}
    for sym in SYMS:
        path = OI_DIR / f"{sym}.csv"
        if not path.exists():
            continue
        df = pd.read_csv(path)
        df["day"] = pd.to_datetime(df["time"], unit="ms", utc=True).dt.normalize()
        df = df.drop_duplicates("day").set_index("day").sort_index()
        closes[sym] = df["close"]
        ois[sym] = df["open_interest"]
    close = pd.DataFrame(closes).sort_index()
    oi = pd.DataFrame(ois).reindex(close.index)
    return close, oi


def growth(oi):
    clean = oi.where(oi > 0)
    change = np.log(clean).diff()
    change = change.where(change.abs() <= ROLL)
    return change.fillna(0.0).rolling(LOOK, min_periods=LOOK).sum().where(clean.notna())


def long_high(score):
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


def _check_sign():
    idx = pd.date_range("2020-01-01", periods=400, freq="B", tz="UTC")
    rose = pd.Series(np.linspace(1000, 5000, len(idx)), index=idx)
    fell = pd.Series(np.linspace(5000, 1000, len(idx)), index=idx)
    flat = pd.Series(2000.0, index=idx)
    oi = pd.DataFrame({"rose": rose, "fell": fell, **{f"f{i}": flat for i in range(6)}})
    score = growth(oi).dropna(how="any")
    if not (score.iloc[-1]["rose"] > 0 and score.iloc[-1]["fell"] < 0):
        raise RuntimeError("open-interest growth signed the wrong way")
    w = long_high(score)
    if not (w.iloc[-1]["rose"] > 0 and w.iloc[-1]["fell"] < 0):
        raise RuntimeError("book is not long the rising open interest")


def main():
    _check_sign()
    close, oi = panel()
    ret = close.pct_change(fill_method=None).where(lambda s: s.abs() <= 0.15)
    score = growth(oi)
    month = score.index.tz_convert(None).to_period("M")
    month_end = score.groupby(month).last()
    held = long_high(month_end).shift(1)
    pos = held.reindex(month).set_axis(score.index).fillna(0.0)
    cost_bps = pd.Series({s: COST_BPS.get(s, 3.0) for s in pos.columns})
    turn = pos.diff().abs().fillna(pos.abs())
    cost = (turn * cost_bps * 1e-4).sum(axis=1)
    gross = (pos * ret.fillna(0.0)).sum(axis=1)
    net = (gross - cost).dropna()
    active = pos.abs().sum(axis=1) > 0
    if active.any():
        net = net[net.index >= active[active].index[0]]
    basket = ret.mean(axis=1).reindex(net.index)
    cov = net.rolling(252, min_periods=126).cov(basket).shift(1)
    var = basket.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var).replace([np.inf, -np.inf], np.nan)
    excess = (net - beta * basket).dropna()
    stats = summarize(net)
    result = {
        "rule": "15 mains, latest 1000 daily bars only. Month-end open-interest growth over 252 sessions. A one-day move larger than 50% adds nothing. Long the 30% with the highest growth, short the 30% with the lowest, dollar neutral, gross 1. That weight earns the next month. Drop |return|>15%. Per-contract one-way bps.",
        "sign": "long_high_oi_growth",
        **stats,
        "in_market": float((pos.reindex(net.index).abs().sum(axis=1) > 0).mean()) if len(net) else 0.0,
        "corr_with_equal_weight": float(net.corr(basket)) if len(net) > 2 else None,
        "gross": summarize(gross.reindex(net.index)),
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
        "payoff", "in_market", "corr_with_equal_weight", "gross", "equal_weight",
        "excess_vs_lagged_beta", "gates")}, indent=2))


if __name__ == "__main__":
    main()
