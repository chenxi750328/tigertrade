"""Weekly HK lottery book. Sign frozen before the result: fade the maximum day.

The score is the worst of the last 21 sessions' daily returns, minus that maximum.
High maximum is short, low maximum is long. Top and bottom 30%, dollar neutral,
gross 1, Wednesday rebalance, earn the next session. Liquid names only
(20-day turnover >= 50m HKD). 13bp per side. This is not low-volatility and
not a z-score. One script run, no window search.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

BARS = Path.home() / "trading_data/hk/1d"
OUT = Path(__file__).resolve().parents[1] / "models/hk_max.json"
MIN_AMOUNT = 50_000_000.0
COST = 13e-4
START = "2015-01-01"


def load_prices():
    frames = []
    for path in sorted(BARS.glob("*.csv")):
        df = pd.read_csv(path, usecols=["time", "close", "amount"])
        df["time"] = pd.to_datetime(df["time"], utc=True).dt.tz_localize(None).dt.normalize()
        df["code"] = path.stem.zfill(5)
        frames.append(df)
    px = pd.concat(frames, ignore_index=True)
    px = px.drop_duplicates(["time", "code"], keep="last")
    close = px.pivot(index="time", columns="code", values="close").sort_index()
    amount = px.pivot(index="time", columns="code", values="amount").sort_index()
    raw = close.pct_change(fill_method=None)
    ret = raw.where(raw.abs() <= 0.15)
    liq = amount.rolling(20, min_periods=10).mean() >= MIN_AMOUNT
    return raw, ret, liq


def wednesday_weights(score, liq):
    held = pd.DataFrame(0.0, index=score.index, columns=score.columns)
    last = None
    for day, row in score.iterrows():
        tradable = row.where(liq.loc[day].reindex(row.index).fillna(False))
        if int(tradable.notna().sum()) >= 8 and int(day.dayofweek) == 2:
            rank = tradable.rank(pct=True)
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


def book(raw, ret, liq):
    score = -raw.clip(upper=0.50).rolling(21, min_periods=15).max()
    idx = score.index[score.index >= pd.Timestamp(START)]
    score = score.reindex(idx)
    ret = ret.reindex(index=idx, columns=score.columns)
    liq = liq.reindex(index=idx, columns=score.columns).fillna(False)
    held = wednesday_weights(score, liq)
    pos = held.shift(1).fillna(0.0)
    gross_pnl = (pos * ret).sum(axis=1)
    cost = (pos.diff().abs().fillna(pos.abs()) * COST).sum(axis=1)
    net = (gross_pnl - cost).dropna()
    basket = ret.where(liq).mean(axis=1).reindex(net.index)
    return net, pos, basket


def main():
    raw, ret, liq = load_prices()
    net, pos, basket = book(raw, ret, liq)
    stats = summarize(net)
    result = {
        "rule": "Wednesday, liquid names (20-day turnover >= 50m HKD), short the 30% with the highest 21-day maximum daily return and long the 30% with the lowest, dollar neutral, gross 1, earn the next day, 13bp per side. Sign fades the lottery day.",
        "sign": "fade_max",
        "sample_note": "Research book on the liquid HK universe. Confirmed short estimates exist for 12 names only, and cash quantity was 0. Not a Tiger NAV test and not an order.",
        **stats,
        "in_market": float((pos.reindex(net.index).abs().sum(axis=1) > 0).mean()),
        "corr_with_liquid_basket": float(net.corr(basket)),
        "liquid_basket": summarize(basket.dropna()),
        "names": int(ret.shape[1]),
        "halves": {
            "through_2019": summarize(net[net.index < "2020-01-01"]),
            "from_2020": summarize(net[net.index >= "2020-01-01"]),
        },
        "gates": {},
    }
    g = result["gates"]
    g["month_gt_5"] = result["geo_month_pct"] > 5
    g["month_gt_1_5"] = result["geo_month_pct"] > 1.5
    g["sharpe_gt_2"] = result["sharpe"] > 2
    g["dd_lt_10"] = result["max_dd"] > -0.10
    g["win_gt_60"] = result["win"] > 0.60
    g["payoff_gt_2"] = result["payoff"] > 2
    g["joint"] = all(g.values())
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: result[k] for k in (
        "days", "start", "end", "names", "geo_month_pct", "sharpe", "max_dd",
        "win", "payoff", "in_market", "corr_with_liquid_basket", "halves", "gates")}, indent=2))


if __name__ == "__main__":
    main()
