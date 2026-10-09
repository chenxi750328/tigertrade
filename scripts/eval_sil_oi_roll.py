"""Silver open-interest roll. Sign frozen before the result.

When the front month's open interest fell and the next month's rose, index
selling is moving out of the front. The next session is short that same front
contract and long that same next month, from the open to the close. Otherwise
flat. Each leg is half of gross 1. A leg move larger than 15% is dropped.
A day in the market pays 2 bp to enter and 2 bp to exit. No z-score and no
calendar window.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
CURVE = Path.home() / "trading_data/kline/curve"
OUT = ROOT / "models/sil_oi_roll.json"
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
        keep = df[["open", "close", "open_interest"]].astype(float)
        frames[yymm] = keep
    return frames


def oi_migrated(front, nxt, day):
    """Front open interest fell and the next month's rose, versus each contract's prior print."""
    prev_f = front.index[front.index < day]
    prev_n = nxt.index[nxt.index < day]
    if len(prev_f) == 0 or len(prev_n) == 0:
        return False
    d_f = float(front.loc[day, "open_interest"]) - float(front.loc[prev_f[-1], "open_interest"])
    d_n = float(nxt.loc[day, "open_interest"]) - float(nxt.loc[prev_n[-1], "open_interest"])
    return bool(d_f < 0 and d_n > 0)


def _check_sign():
    idx = pd.to_datetime(["2024-01-02", "2024-01-03", "2024-01-04"], utc=True)
    front = pd.DataFrame({
        "open": [100.0, 100.0, 100.0],
        "close": [100.0, 100.0, 90.0],
        "open_interest": [100.0, 90.0, 80.0],
    }, index=idx)
    nxt = pd.DataFrame({
        "open": [100.0, 100.0, 100.0],
        "close": [100.0, 100.0, 110.0],
        "open_interest": [50.0, 60.0, 70.0],
    }, index=idx)
    assert oi_migrated(front, nxt, idx[1])
    assert not oi_migrated(front, nxt, idx[0])
    # Next session after the migration: short front, long back, open to close.
    earn_day = idx[2]
    fr = float(front.loc[earn_day, "close"] / front.loc[earn_day, "open"] - 1.0)
    nr = float(nxt.loc[earn_day, "close"] / nxt.loc[earn_day, "open"] - 1.0)
    gross = -0.5 * fr + 0.5 * nr
    if not (gross > 0):
        raise RuntimeError("a falling front and a rising back was not a profit")


def main():
    _check_sign()
    frames = load_contracts()
    codes = sorted(frames)
    days = sorted(set().union(*[set(s.index) for s in frames.values()]))
    curve = []
    for day in days:
        alive = []
        for code in codes:
            if day not in frames[code].index:
                continue
            row = frames[code].loc[day]
            if np.isfinite(row["close"]) and np.isfinite(row["open_interest"]) and row["close"] > 0:
                alive.append(code)
        if len(alive) < 2:
            continue
        curve.append((day, alive[0], alive[1]))
    calendar = pd.DatetimeIndex([day for day, _, _ in curve])
    book = pd.DataFrame(0.0, index=calendar, columns=["gross", "front_ret", "on"])
    for day, front_code, next_code in curve:
        front, nxt = frames[front_code], frames[next_code]
        if not oi_migrated(front, nxt, day):
            continue
        later = front.index.intersection(nxt.index)
        later = later[later > day]
        if len(later) == 0:
            continue
        nxt_day = later[0]
        f_open = float(front.loc[nxt_day, "open"])
        n_open = float(nxt.loc[nxt_day, "open"])
        if min(f_open, n_open) <= 0 or nxt_day not in book.index:
            continue
        fr = float(front.loc[nxt_day, "close"]) / f_open - 1.0
        nr = float(nxt.loc[nxt_day, "close"]) / n_open - 1.0
        if abs(fr) > 0.15 or abs(nr) > 0.15:
            continue
        book.loc[nxt_day, ["gross", "front_ret", "on"]] = (-0.5 * fr + 0.5 * nr, fr, 1.0)
    cost = ONE_WAY * 2.0 * book["on"]
    net = (book["gross"] - cost).dropna()
    front_ret = book["front_ret"].reindex(net.index)
    stats = summarize(net)
    active = net[book.reindex(net.index)["on"] > 0]
    result = {
        "rule": "SIL listed months. When yesterday's front open interest fell and the next month's rose, the next session is short that front and long that next month from the open to the close. Else flat. Each leg is 0.5. Drop |leg|>15%. 2bp to enter and 2bp to exit. No z-score.",
        "sign": "short_front_when_open_interest_rolls_out",
        **stats,
        "in_market": float((book["on"] > 0).mean()) if len(book) else 0.0,
        "corr_with_front_open_to_close": float(net.corr(front_ret)) if len(net) > 2 else None,
        "active_days": int((book["on"] > 0).sum()),
        "active": summarize(active) if len(active) > 2 else {"days": int(len(active))},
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
        "payoff", "in_market", "active_days", "corr_with_front_open_to_close",
        "active", "gates")}, indent=2))


if __name__ == "__main__":
    main()
