"""Relative settlement gap on the two busiest silver months. Sign frozen first.

A settlement of zero is missing, not a price. Yesterday's two highest open-interest
months are the legs. The gap is close minus settlement. The next session is short
the leg that closed richer against its own settlement and long the other, from
the open to the close. Equal gaps are flat. Each leg is half of gross 1. A leg
move larger than 15% is dropped. A day in the market pays 2 bp to enter and 2 bp
to exit. No z-score and no minimum gap.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
CURVE = Path.home() / "trading_data/kline/curve"
OUT = ROOT / "models/sil_settle_spread.json"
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
        frames[yymm] = df
    return frames


def two_busiest(frames, day):
    oi = {}
    for code, df in frames.items():
        if day not in df.index:
            continue
        row = df.loc[day]
        settlement = float(row["settlement"])
        close = float(row["close"])
        interest = float(row["open_interest"])
        if settlement > 0 and close > 0 and np.isfinite(interest):
            oi[code] = interest
    if len(oi) < 2:
        return None
    ranked = sorted(oi, key=oi.get, reverse=True)
    return ranked[0], ranked[1]


def _check_sign():
    # A closed richer than its settlement than B did, so the next session is short A.
    gap_a = 100.0 - 99.0
    gap_b = 100.0 - 101.0
    if not (gap_a > gap_b):
        raise RuntimeError("synthetic gaps were not ordered")
    short_a = True
    fr, nr = 90.0 / 100.0 - 1.0, 110.0 / 100.0 - 1.0
    gross = (-0.5 * fr if short_a else 0.5 * fr) + (0.5 * nr if short_a else -0.5 * nr)
    if not (gross > 0):
        raise RuntimeError("fading the richer settlement gap was not a profit on the synthetic path")


def sign_persistence(frames, days):
    """How often the same two months keep the same side. Not a new holding rule."""
    signs = []
    for day in days:
        pair = two_busiest(frames, day)
        if pair is None:
            continue
        a, b = pair
        gap_a = float(frames[a].loc[day, "close"]) - float(frames[a].loc[day, "settlement"])
        gap_b = float(frames[b].loc[day, "close"]) - float(frames[b].loc[day, "settlement"])
        if gap_a == gap_b:
            continue
        signs.append((a, b, 1 if gap_a > gap_b else -1))
    if len(signs) < 2:
        return {"signal_days": len(signs)}
    same = 0
    run = 1
    runs = []
    for i in range(1, len(signs)):
        held = signs[i] == signs[i - 1]
        if held:
            same += 1
            run += 1
        else:
            runs.append(run)
            run = 1
    runs.append(run)
    return {
        "signal_days": len(signs),
        "frac_same_sign_and_same_pair": same / (len(signs) - 1),
        "median_run_days": float(pd.Series(runs).median()),
        "frac_runs_of_one_day": float((pd.Series(runs) == 1).mean()),
    }


def main():
    _check_sign()
    frames = load_contracts()
    days = sorted(set().union(*[set(df.index) for df in frames.values()]))
    calendar = []
    for day in days:
        if two_busiest(frames, day) is not None:
            calendar.append(day)
    book = pd.DataFrame(0.0, index=pd.DatetimeIndex(calendar), columns=["gross", "on"])
    for day in calendar:
        pair = two_busiest(frames, day)
        a, b = pair
        later = frames[a].index.intersection(frames[b].index)
        later = later[later > day]
        if len(later) == 0:
            continue
        nxt = later[0]
        if nxt not in book.index:
            continue
        gap_a = float(frames[a].loc[day, "close"]) - float(frames[a].loc[day, "settlement"])
        gap_b = float(frames[b].loc[day, "close"]) - float(frames[b].loc[day, "settlement"])
        if gap_a == gap_b:
            continue
        oa = float(frames[a].loc[nxt, "open"])
        ob = float(frames[b].loc[nxt, "open"])
        if min(oa, ob) <= 0:
            continue
        ra = float(frames[a].loc[nxt, "close"]) / oa - 1.0
        rb = float(frames[b].loc[nxt, "close"]) / ob - 1.0
        if abs(ra) > 0.15 or abs(rb) > 0.15:
            continue
        # Short the leg that closed richer against its settlement.
        if gap_a > gap_b:
            gross = -0.5 * ra + 0.5 * rb
        else:
            gross = 0.5 * ra - 0.5 * rb
        book.loc[nxt, ["gross", "on"]] = (gross, 1.0)
    cost = ONE_WAY * 2.0 * book["on"]
    net = (book["gross"] - cost).dropna()
    stats = summarize(net)
    gross_stats = summarize(book["gross"].dropna())
    active = net[book["on"] > 0]
    result = {
        "rule": "Two SIL months with the highest open interest yesterday, settlement above zero. Next session is short the leg whose close minus settlement is larger, long the other, open to close. Else flat. Each leg is 0.5. Drop |leg|>15%. 2bp to enter and 2bp to exit. No z-score.",
        "sign": "fade_the_richer_settlement_gap",
        **stats,
        "gross_before_daily_round_trip": gross_stats,
        "sign_lasts": sign_persistence(frames, days),
        "in_market": float((book["on"] > 0).mean()) if len(book) else 0.0,
        "active_days": int((book["on"] > 0).sum()),
        "active_win": float((active > 0).mean()) if len(active) else 0.0,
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
        "payoff", "in_market", "active_days", "active_win", "gates")}, indent=2))


if __name__ == "__main__":
    main()
