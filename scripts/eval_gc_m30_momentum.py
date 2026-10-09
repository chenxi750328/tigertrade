"""GC 30-minute momentum. Sign frozen before the result: follow the last bar.

The position is the sign of the previous completed 30-minute return. It earns the
next 30-minute close-to-close only when that bar starts 30 minutes later, so a
halt or a roll gap is not a fill. Cost is 0.4 bp one way on the position change,
the same GC cost used elsewhere. One horizon, no threshold. Minute bars with a
1% jump are dropped before the bars are built.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

PARTS = Path.home() / "trading_data/kline/1m/parts"
OUT = Path(__file__).resolve().parents[1] / "models/gc_m30_momentum.json"
COST = 0.4e-4


def load():
    frames = []
    for path in sorted(PARTS.glob("GCmain_*.csv")):
        df = pd.read_csv(path, usecols=["time", "close"])
        df["time"] = pd.to_datetime(df["time"], utc=True)
        frames.append(df)
    px = pd.concat(frames, ignore_index=True).drop_duplicates("time").sort_values("time")
    px = px[px["close"] > 0].set_index("time")
    jump = px["close"].pct_change().abs() > 0.01
    px = px.loc[~jump.fillna(False)]
    bars = px["close"].resample("30min").last().dropna()
    ret = bars.pct_change()
    step = bars.index.to_series().diff()
    ret = ret.where(step == pd.Timedelta(minutes=30))
    ret = ret.where(ret.abs() <= 0.02)
    return ret


def summarize(net):
    daily = net.groupby(net.index.tz_convert("UTC").normalize()).sum().dropna()
    eq = (1.0 + daily).cumprod()
    peak = eq.cummax()
    months = daily.resample("ME").sum()
    up, down = daily[daily > 0], daily[daily < 0]
    return {
        "days": int(len(daily)),
        "start": str(daily.index.min().date()),
        "end": str(daily.index.max().date()),
        "geo_month_pct": float(eq.iloc[-1] ** (1.0 / max(1, len(months))) - 1.0) * 100.0,
        "sharpe": float(daily.mean() / daily.std() * np.sqrt(252)) if daily.std() > 0 else 0.0,
        "max_dd": float((eq / peak - 1.0).min()),
        "win": float((daily > 0).mean()),
        "payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
    }


def main():
    ret = load()
    pos = np.sign(ret).shift(1).fillna(0.0)
    pos = pos.where(ret.notna(), 0.0)
    cost = pos.diff().abs().fillna(pos.abs()) * COST
    net = (pos * ret.fillna(0.0) - cost).dropna()
    active = pos.reindex(net.index).abs() > 0
    stats = summarize(net)
    result = {
        "rule": "Follow the sign of the previous 30-minute GC return. Earn the next close-to-close only if it starts 30 minutes later. 0.4 bp one way on the position change. Flat across halts.",
        "sign": "follow",
        "bars": int(len(net)),
        "in_market": float(active.mean()),
        **stats,
        "halves": {
            "through_2022": summarize(net[net.index < "2023-01-01"]),
            "from_2023": summarize(net[net.index >= "2023-01-01"]),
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
        "bars", "days", "start", "end", "in_market", "geo_month_pct", "sharpe",
        "max_dd", "win", "payoff", "halves", "gates")}, indent=2))


if __name__ == "__main__":
    main()
