"""Fade the five-day change in A-share margin financing balance.

Sign is frozen before the result: a rise in 融资余额 is speculative leverage, so
the high end is short and the low end is long. Ten names already on disk,
ETFs excluded. Wednesday rebalance, top and bottom 30%, dollar neutral, gross 1.
The change is known at the close and earns the next session. 5bp per side.
No z-score and no cutoff on the size of the change.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

BARS = Path.home() / "trading_data/cn/1d"
MARGIN = Path.home() / "trading_data/cn/margin_rzye.csv"
OUT = Path(__file__).resolve().parents[1] / "models/cn_margin_fade.json"
COST = 5e-4
CODES = [
    "000333", "000858", "002594", "600036", "600276",
    "600519", "600900", "601318", "601398", "601899",
]


def load_returns():
    frames = []
    for code in CODES:
        path = BARS / f"{code}.csv"
        df = pd.read_csv(path, usecols=["time", "close"])
        df["time"] = pd.to_datetime(df["time"], utc=True).dt.tz_localize(None).dt.normalize()
        df["code"] = code
        frames.append(df)
    px = pd.concat(frames, ignore_index=True).drop_duplicates(["time", "code"], keep="last")
    close = px.pivot(index="time", columns="code", values="close").sort_index()
    ret = close.pct_change(fill_method=None)
    return ret.where(ret.abs() <= 0.15)


def wednesday_weights(score):
    weights = []
    last = None
    for day, row in score.iterrows():
        if int(row.notna().sum()) >= 8 and day.dayofweek == 2:
            rank = row.rank(pct=True)
            w = (rank - 0.5) * 2.0
            w = w.where(w.abs() >= 0.4)
            w = w - w.mean()
            gross = w.abs().sum()
            if gross and np.isfinite(gross):
                last = w / gross
        weights.append(None if last is None else last.rename(day))
    held = pd.DataFrame([w for w in weights if w is not None])
    if held.empty:
        return pd.DataFrame(0.0, index=score.index, columns=score.columns)
    return held.reindex(index=score.index, columns=score.columns).ffill().fillna(0.0)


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
    ret = load_returns()
    margin = pd.read_csv(MARGIN, dtype={"code": str}, parse_dates=["date"])
    margin["code"] = margin["code"].str.zfill(5)
    level = margin.pivot(index="date", columns="code", values="rzye").sort_index()
    level.index = pd.to_datetime(level.index)
    chg = level.pct_change(5, fill_method=None)
    # Fade the buildup: high five-day increase gets a negative weight.
    score = -chg.reindex(columns=CODES)
    idx = ret.index.intersection(score.index)
    score = score.reindex(idx)
    ret = ret.reindex(idx)
    held = wednesday_weights(score)
    pos = held.shift(1).fillna(0.0)
    net = (pos * ret).sum(axis=1) - (pos.diff().abs().fillna(pos.abs()) * COST).sum(axis=1)
    net = net.dropna()
    basket = ret.mean(axis=1).reindex(net.index)
    stats = summarize(net)
    result = {
        "rule": "Wednesday, ten A-share names, short the 30% with the largest five-day rise in margin financing balance and long the 30% with the smallest, dollar neutral, gross 1, next-day return, 5bp per side.",
        "sign": "fade_margin_increase",
        **stats,
        "in_market": float((pos.reindex(net.index).abs().sum(axis=1) > 0).mean()),
        "corr_with_basket": float(net.corr(basket)),
        "basket": summarize(basket.dropna()),
        "gates": {},
    }
    g = result["gates"]
    g["month_gt_5"] = stats["geo_month_pct"] > 5
    g["month_gt_1_5"] = stats["geo_month_pct"] > 1.5
    g["sharpe_gt_2"] = stats["sharpe"] > 2
    g["dd_lt_10"] = stats["max_dd"] > -0.10
    g["win_gt_60"] = stats["win"] > 0.60
    g["payoff_gt_2"] = stats["payoff"] > 2
    g["joint"] = all(g[k] for k in ("month_gt_5", "sharpe_gt_2", "dd_lt_10", "win_gt_60", "payoff_gt_2"))
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: result[k] for k in (
        "days", "start", "end", "geo_month_pct", "sharpe", "max_dd", "win",
        "payoff", "in_market", "corr_with_basket", "gates")}, indent=2))


if __name__ == "__main__":
    main()
