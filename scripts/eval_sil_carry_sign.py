"""Classic silver carry. Sign frozen before this history was scored.

Each day the front month is the nearest listed contract that has a close, and
the next month is the following one. Carry is front/next - 1. The next session
is long the front contract when carry is positive and short it when carry is
negative. The return is that same contract's next close-to-close, so a roll
does not book the jump between two months. A move larger than 15% is dropped.
Cost is 2 bp per unit of position change, plus a 4 bp round trip on a roll
that keeps the same sign. No z-score and no cutoff on how wide the basis is.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
CURVE = Path.home() / "trading_data/kline/curve"
OUT = ROOT / "models/sil_carry_sign.json"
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
        rows.append((day, front, fc / nc - 1.0))
    sig = pd.DataFrame(rows, columns=["day", "front", "carry"]).set_index("day").sort_index()
    sig["pos"] = np.sign(sig["carry"])
    earn = []
    for day, row in sig.iterrows():
        series = frames[row["front"]]
        later = series.index[series.index > day]
        if len(later) == 0:
            continue
        nxt_day = later[0]
        prev = float(series.loc[day])
        new = float(series.loc[nxt_day])
        if prev <= 0:
            continue
        ret = new / prev - 1.0
        if abs(ret) > 0.15:
            continue
        earn.append((nxt_day, float(row["pos"]), ret, row["front"]))
    book = pd.DataFrame(earn, columns=["day", "pos", "ret", "front"]).set_index("day").sort_index()
    book = book[~book.index.duplicated(keep="last")]
    pos = book["pos"]
    roll = book["front"] != book["front"].shift(1)
    turn = pos.diff().abs().fillna(pos.abs())
    cost = ONE_WAY * turn
    cost = cost.where(~(roll & (turn == 0)), 4e-4)
    gross = pos * book["ret"]
    net = (gross - cost).dropna()
    basket = book["ret"].reindex(net.index)
    cov = net.rolling(252, min_periods=60).cov(basket).shift(1)
    var = basket.rolling(252, min_periods=60).var().shift(1)
    beta = (cov / var).replace([np.inf, -np.inf], np.nan)
    excess = (net - beta * basket).dropna()
    stats = summarize(net)
    result = {
        "rule": "SIL listed months already on disk. Long the front next session when front close > next month, short the front when front close < next month. Same-contract return, so the roll gap is not a profit. 2 bp per unit position change; a same-sign roll pays 4 bp. Drop |move|>15%. No z-score.",
        "sign": "follow_carry",
        "contracts": codes,
        "frac_backwardation": float((sig["carry"] > 0).mean()),
        **stats,
        "in_market": float((pos.reindex(net.index).abs() > 0).mean()),
        "corr_with_front": float(net.corr(basket)),
        "front_buyhold": summarize(basket.dropna()),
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
        "payoff", "in_market", "frac_backwardation", "corr_with_front",
        "front_buyhold", "excess_vs_lagged_beta", "gates")}, indent=2))


if __name__ == "__main__":
    main()
