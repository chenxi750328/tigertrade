"""Hedged silver curve. Sign frozen before this spread was scored.

The outright carry book is short the front whenever the curve is in contango,
so it mostly tracks the silver price. This one is dollar neutral: long the
front and short the next month when the front is above the next month, and the
opposite when the front is below. Each leg is half of gross 1. The return is
the same two contracts' next close-to-close, so a roll gap is not a profit.
A leg move larger than 15% is dropped. Cost is 2 bp on the sum of absolute
weight changes. No z-score.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
CURVE = Path.home() / "trading_data/kline/curve"
OUT = ROOT / "models/sil_carry_spread.json"
ONE_WAY = 2e-4


def summarize(net):
    net = net.dropna()
    if len(net) < 2:
        return {"days": int(len(net))}
    eq = (1.0 + net).cumprod()
    peak = eq.cummax()
    months = net.resample("ME").sum()
    up = net[net > 0]
    down = net[net < 0]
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


def load_contracts():
    frames = {}
    for path in sorted(CURVE.glob("SIL*.csv")):
        yymm = path.stem[-4:]
        if not yymm.isdigit():
            continue
        df = pd.read_csv(path)
        df["day"] = pd.to_datetime(df["time"], utc=True).dt.normalize()
        df = df.drop_duplicates("day").set_index("day").sort_index()
        frames[yymm] = df["close"].astype(float)
    return frames


def main():
    frames = load_contracts()
    codes = sorted(frames)
    days = sorted(set().union(*[set(s.index) for s in frames.values()]))
    rows = []
    for day in days:
        alive = [c for c in codes if day in frames[c].index and np.isfinite(frames[c].loc[day])]
        if len(alive) < 2:
            continue
        front, nxt = alive[0], alive[1]
        fc, nc = float(frames[front].loc[day]), float(frames[nxt].loc[day])
        if fc <= 0 or nc <= 0:
            continue
        rows.append((day, front, nxt, np.sign(fc - nc)))
    sig = pd.DataFrame(rows, columns=["day", "front", "nxt", "sign"]).set_index("day").sort_index()
    earn = []
    for day, row in sig.iterrows():
        if row["sign"] == 0:
            continue
        front_s, next_s = frames[row["front"]], frames[row["nxt"]]
        later = front_s.index.intersection(next_s.index)
        later = later[later > day]
        if len(later) == 0:
            continue
        nxt_day = later[0]
        f0, f1 = float(front_s.loc[day]), float(front_s.loc[nxt_day])
        n0, n1 = float(next_s.loc[day]), float(next_s.loc[nxt_day])
        if min(f0, n0) <= 0:
            continue
        fr, nr = f1 / f0 - 1.0, n1 / n0 - 1.0
        if abs(fr) > 0.15 or abs(nr) > 0.15:
            continue
        earn.append((nxt_day, float(row["sign"]), fr, nr, row["front"], row["nxt"]))
    book = pd.DataFrame(
        earn, columns=["day", "sign", "front_ret", "next_ret", "front", "nxt"]
    ).set_index("day").sort_index()
    book = book[~book.index.duplicated(keep="last")]
    w_front = 0.5 * book["sign"]
    w_next = -0.5 * book["sign"]
    pair = book["front"] + ">" + book["nxt"]
    rolled = pair != pair.shift(1)
    turn = w_front.diff().abs().fillna(w_front.abs()) + w_next.diff().abs().fillna(w_next.abs())
    turn = turn.where(~rolled, 2.0)
    cost = ONE_WAY * turn
    gross = w_front * book["front_ret"] + w_next * book["next_ret"]
    net = (gross - cost).dropna()
    stats = summarize(net)
    result = {
        "rule": "Dollar-neutral SIL curve. Long the front and short the next month when front close is higher; the opposite when front close is lower. Each leg is 0.5. Same two contracts' next close-to-close. 2 bp on the gross weight change; a roll pays a full round trip of both legs. Drop a day if either leg moves more than 15%. No z-score.",
        "sign": "long_rich_front",
        "contracts": codes,
        **stats,
        "in_market": float((w_front.reindex(net.index).abs() > 0).mean()),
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
        "payoff", "in_market", "gates")}, indent=2))


if __name__ == "__main__":
    main()
