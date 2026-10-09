"""Weekly HK short-ratio book. Sign frozen before the result: follow the shorts.

High short ratio is short, low short ratio is long, top and bottom 30%, dollar neutral,
gross exposure 1. Rebalance Wednesday. The ratio and the 20-day turnover filter are
known at the close and earn the next session. 13bp per side (26bp round trip).
No z-score, no vol scaling, no threshold on the ratio itself.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

BARS = Path.home() / "trading_data/hk/1d"
SHORT = Path.home() / "trading_data/hk/short_ratio.csv"
OUT = Path(__file__).resolve().parents[1] / "models/hk_short_ratio.json"
MIN_AMOUNT = 50_000_000.0
COST = 13e-4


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
    ret = close.pct_change(fill_method=None)
    ret = ret.where(ret.abs() <= 0.15)
    liq = amount.rolling(20, min_periods=10).mean() >= MIN_AMOUNT
    return ret, liq


def wednesday_weights(score, liq):
    weights = []
    last = None
    for day, row in score.iterrows():
        tradable = row.where(liq.loc[day].reindex(row.index).fillna(False))
        if int(tradable.notna().sum()) >= 8 and day.dayofweek == 2:
            rank = tradable.rank(pct=True)
            w = (rank - 0.5) * 2.0
            w = w.where(w.abs() >= 0.4)
            w = w - w.mean()
            gross = w.abs().sum()
            last = (w / gross) if gross and np.isfinite(gross) else last
        weights.append(None if last is None else last.rename(day))
    if not any(w is not None for w in weights):
        return pd.DataFrame(0.0, index=score.index, columns=score.columns)
    held = pd.DataFrame(weights)
    return held.reindex(columns=score.columns).fillna(0.0)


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
        "net_bps": float(net.mean() * 1e4),
        "geo_month_pct": float(eq.iloc[-1] ** (1.0 / max(1, len(months))) - 1.0) * 100.0,
        "sharpe": float(net.mean() / net.std() * np.sqrt(252)) if net.std() > 0 else 0.0,
        "max_dd": float((eq / peak - 1.0).min()),
        "win": float((net > 0).mean()),
        "payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
    }


def main():
    ret, liq = load_prices()
    short = pd.read_csv(SHORT, dtype={"code": str}, parse_dates=["date"])
    short["code"] = short["code"].str.zfill(5)
    ratio = short.pivot(index="date", columns="code", values="short_ratio").sort_index()
    ratio.index = pd.to_datetime(ratio.index)
    cols = [c for c in ratio.columns if c in ret.columns]
    idx = ret.index.intersection(ratio.index)
    # High short ratio is a short. score = -ratio, so the rank book follows the shorts.
    score = -ratio.reindex(index=idx, columns=cols)
    ret = ret.reindex(index=idx, columns=cols)
    liq = liq.reindex(index=idx, columns=cols).fillna(False)
    held = wednesday_weights(score, liq)
    pos = held.shift(1).fillna(0.0)
    gross_pnl = (pos * ret).sum(axis=1)
    cost = (pos.diff().abs().fillna(pos.abs()) * COST).sum(axis=1)
    net = (gross_pnl - cost).dropna()
    active = net[pos.reindex(net.index).abs().sum(axis=1) > 0]
    basket = ret.where(liq).mean(axis=1).reindex(net.index)
    stats = summarize(net)
    result = {
        "rule": "Wednesday, liquid names (20-day turnover >= 50m HKD), short the top 30% short ratio and long the bottom 30%, dollar neutral, gross 1, earn the next day, 13bp per side. Sign follows the shorts.",
        "sign": "follow_shorts",
        "sample_note": "Eastmoney only publishes about one year of short ratios. This is not a three-month Tiger NAV test and is not a reason to place orders.",
        **stats,
        "in_market": float((pos.reindex(net.index).abs().sum(axis=1) > 0).mean()),
        "active_win": float((active > 0).mean()) if len(active) else None,
        "corr_with_liquid_basket": float(net.corr(basket)),
        "liquid_basket": summarize(basket.dropna()),
        "names": int(len(cols)),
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
        "win", "payoff", "in_market", "active_win", "corr_with_liquid_basket", "gates")}, indent=2))


if __name__ == "__main__":
    main()
