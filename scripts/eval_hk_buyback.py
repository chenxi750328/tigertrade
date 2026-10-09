"""Long the next 20 sessions after a HK buyback print.

Sign is frozen before the result: actual repurchases are followed, not faded.
The print is known at that close, so the window starts the next session.
Only names whose 20-day turnover is at least 50 million HKD on the print day.
Equal weight, gross exposure 1, 13bp per side. No size threshold.
The book is long-only, so the gate is the excess over the liquid equal-weight basket.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

BARS = Path.home() / "trading_data/hk/1d"
EVENTS = Path.home() / "trading_data/hk/buyback.csv"
OUT = Path(__file__).resolve().parents[1] / "models/hk_buyback.json"
MIN_AMOUNT = 50_000_000.0
HOLD = 20
COST = 13e-4


def load_prices():
    frames = []
    for path in sorted(BARS.glob("*.csv")):
        df = pd.read_csv(path, usecols=["time", "close", "amount"])
        df["time"] = pd.to_datetime(df["time"], utc=True).dt.tz_localize(None).dt.normalize()
        df["code"] = path.stem.zfill(5)
        frames.append(df)
    px = pd.concat(frames, ignore_index=True).drop_duplicates(["time", "code"], keep="last")
    close = px.pivot(index="time", columns="code", values="close").sort_index()
    amount = px.pivot(index="time", columns="code", values="amount").sort_index()
    ret = close.pct_change(fill_method=None)
    ret = ret.where(ret.abs() <= 0.15)
    liq = amount.rolling(20, min_periods=10).mean() >= MIN_AMOUNT
    return ret, liq


def summarize(net):
    net = net.dropna()
    if len(net) < 5:
        return {"days": int(len(net))}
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
    events = pd.read_csv(EVENTS, dtype={"code": str}, parse_dates=["date"])
    events["code"] = events["code"].str.zfill(5)
    events = events[events["code"].isin(ret.columns)]
    active = pd.DataFrame(False, index=ret.index, columns=ret.columns)
    used = 0
    for code, grp in events.groupby("code"):
        days = ret.index
        pos = {d: i for i, d in enumerate(days)}
        for ev in grp["date"]:
            ev = pd.Timestamp(ev)
            if ev not in pos:
                continue
            i = pos[ev]
            if not bool(liq.at[ev, code]):
                continue
            used += 1
            for j in range(i + 1, min(i + 1 + HOLD, len(days))):
                active.iat[j, active.columns.get_loc(code)] = True
    on = active.sum(axis=1)
    weights = active.div(on.replace(0, np.nan), axis=0).fillna(0.0)
    gross = (weights * ret.fillna(0.0)).sum(axis=1)
    # A name with a missing return contributes 0 that day; its weight still sits in cash.
    cost = (weights.diff().abs().fillna(weights.abs()) * COST).sum(axis=1)
    net = gross - cost
    basket = ret.where(liq).mean(axis=1)
    both = pd.DataFrame({"net": net, "basket": basket}).dropna()
    excess = both["net"] - both["basket"]
    stats = summarize(both["net"])
    ex = summarize(excess)
    result = {
        "rule": "Long for the next 20 sessions after a buyback print. Equal weight, gross 1, 13bp per side. Entry requires 20-day turnover >= 50m HKD on the print day. Sign follows the buyback.",
        "sign": "follow_buyback",
        "events_used": int(used),
        "names_with_events": int(events["code"].nunique()),
        "in_market": float((on.reindex(both.index) > 0).mean()),
        "strategy": stats,
        "excess_over_liquid_basket": ex,
        "liquid_basket": summarize(both["basket"]),
        "corr_with_liquid_basket": float(both["net"].corr(both["basket"])),
        "gates": {},
    }
    g = result["gates"]
    g["month_gt_5"] = ex["geo_month_pct"] > 5
    g["month_gt_1_5"] = ex["geo_month_pct"] > 1.5
    g["sharpe_gt_2"] = ex["sharpe"] > 2
    g["dd_lt_10"] = ex["max_dd"] > -0.10
    g["win_gt_60"] = ex["win"] > 0.60
    g["payoff_gt_2"] = ex["payoff"] > 2
    g["joint"] = all(g[k] for k in list(g))
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({
        "events_used": used,
        "strategy": stats,
        "excess": ex,
        "corr": result["corr_with_liquid_basket"],
        "gates": result["gates"],
    }, indent=2))


if __name__ == "__main__":
    main()
