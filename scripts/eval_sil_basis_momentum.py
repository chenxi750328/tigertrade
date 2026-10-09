"""Silver basis momentum. Sign frozen before this history was scored.

Carry level is a different rule and was already scored. This one follows
Boons and Prado: at each month end, compare the compounded same-contract
return of the front month with the second month over the prior 252 sessions.
If the front won, the next month is long the front and short the second.
If the front lost, the legs flip. Each leg is half of gross 1. Returns stay
on the same contract, so a roll gap is not a profit. A leg move above 15%
is dropped. Cost is 2 bp on the gross weight change, and a contract roll
while the position is open pays a full round trip of both legs. No z-score.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
CURVE = Path.home() / "trading_data/kline/curve"
OUT = ROOT / "models/sil_basis_momentum.json"
ONE_WAY = 2e-4
WIN = 252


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


def leg_return(frames, code, day, prev_day):
    series = frames.get(code)
    if series is None or day not in series.index or prev_day not in series.index:
        return None
    p0, p1 = float(series.loc[prev_day]), float(series.loc[day])
    if p0 <= 0:
        return None
    ret = p1 / p0 - 1.0
    if abs(ret) > 0.15:
        return None
    return ret


def main():
    frames = load_contracts()
    codes = sorted(frames)
    days = sorted(set().union(*[set(s.index) for s in frames.values()]))
    chosen = []
    for day in days:
        alive = [c for c in codes if day in frames[c].index and np.isfinite(frames[c].loc[day])]
        if len(alive) < 2:
            continue
        chosen.append((day, alive[0], alive[1]))
    curve = pd.DataFrame(chosen, columns=["day", "front", "nxt"]).set_index("day").sort_index()
    front_ret, next_ret = [], []
    prev_day = None
    for day, row in curve.iterrows():
        if prev_day is None:
            front_ret.append(np.nan)
            next_ret.append(np.nan)
        else:
            prev = curve.loc[prev_day]
            front_ret.append(leg_return(frames, prev["front"], day, prev_day))
            next_ret.append(leg_return(frames, prev["nxt"], day, prev_day))
        prev_day = day
    curve["front_ret"] = front_ret
    curve["next_ret"] = next_ret
    # A missing print must not erase the whole window. Each leg's momentum
    # is its own last 252 valid same-contract sessions.
    mom_f = np.log1p(curve["front_ret"]).dropna().rolling(WIN, min_periods=WIN).sum()
    mom_n = np.log1p(curve["next_ret"]).dropna().rolling(WIN, min_periods=WIN).sum()
    both = pd.concat([mom_f.rename("f"), mom_n.rename("n")], axis=1).dropna()
    curve["signal"] = np.sign(both["f"] - both["n"]).replace(0, np.nan)
    month = curve.index.tz_convert(None).to_period("M")
    month_end = curve.groupby(month)["signal"].last()
    held = month_end.shift(1)
    curve["pos"] = held.reindex(month).set_axis(curve.index)
    pos = curve["pos"]
    pair = curve["front"] + ">" + curve["nxt"]
    w_front = 0.5 * pos
    w_next = -0.5 * pos
    rolled = pair != pair.shift(1)
    turn = w_front.diff().abs().fillna(w_front.abs()) + w_next.diff().abs().fillna(w_next.abs())
    turn = turn.where(~(rolled & pos.notna()), 2.0)
    gross = w_front * curve["front_ret"] + w_next * curve["next_ret"]
    net = (gross - ONE_WAY * turn).dropna()
    net = net[pos.reindex(net.index).abs() > 0]
    stats = summarize(net)
    result = {
        "rule": "SIL listed months already on disk. Month-end sign of the prior 252 same-contract compounded returns: front minus second month. Positive is long the front and short the second month for the next month, half gross each. Roll gaps are not profits. 2 bp on the weight change; an open roll pays 4 bp. Drop |leg|>15%. No z-score.",
        "sign": "follow_basis_momentum",
        "window": WIN,
        "contracts": codes,
        **stats,
        "in_market": float((pos.reindex(net.index).abs() > 0).mean()) if len(net) else 0.0,
        "gates": {},
    }
    g = result["gates"]
    g["month_gt_5"] = stats.get("geo_month_pct", 0) > 5
    g["sharpe_gt_2"] = stats.get("sharpe", 0) > 2
    g["dd_lt_10"] = stats.get("max_dd", -1) > -0.10
    g["win_gt_60"] = stats.get("win", 0) > 0.60
    g["payoff_gt_2"] = stats.get("payoff", 0) > 2
    g["joint"] = all(bool(v) for v in g.values())
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: result[k] for k in (
        "days", "start", "end", "geo_month_pct", "sharpe", "max_dd", "win",
        "payoff", "in_market", "gates")}, indent=2))


if __name__ == "__main__":
    main()
