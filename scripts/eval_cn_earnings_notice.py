"""Hold the sign of year-on-year profit growth for 20 sessions after the notice.

The notice date is the announcement, not the fiscal period end. Positive growth
is long and negative growth is short. This is not analyst-surprise data.
The position starts the next session. Equal weight, gross exposure 1, 5bp per
side. The book can be net long, so the gate is the excess over the ten-name basket.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

BARS = Path.home() / "trading_data/cn/1d"
EVENTS = Path.home() / "trading_data/cn/earnings_notice.csv"
OUT = Path(__file__).resolve().parents[1] / "models/cn_earnings_notice.json"
HOLD = 20
COST = 5e-4
CODES = [
    "000333", "000858", "002594", "600036", "600276",
    "600519", "600900", "601318", "601398", "601899",
]


def load_returns():
    frames = []
    for code in CODES:
        df = pd.read_csv(BARS / f"{code}.csv", usecols=["time", "close"])
        df["time"] = pd.to_datetime(df["time"], utc=True).dt.tz_localize(None).dt.normalize()
        df["code"] = code
        frames.append(df)
    px = pd.concat(frames, ignore_index=True).drop_duplicates(["time", "code"], keep="last")
    close = px.pivot(index="time", columns="code", values="close").sort_index()
    ret = close.pct_change(fill_method=None)
    return ret.where(ret.abs() <= 0.15)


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
    events = pd.read_csv(EVENTS, dtype={"code": str}, parse_dates=["notice", "report"])
    events["code"] = events["code"].str.zfill(5)
    events = events[events["code"].isin(CODES)].sort_values(["notice", "report"])
    events = events.drop_duplicates(["code", "notice"], keep="last")
    sign = pd.DataFrame(0.0, index=ret.index, columns=ret.columns)
    used = 0
    pos_of = {d: i for i, d in enumerate(ret.index)}
    days = list(ret.index)
    for row in events.itertuples(index=False):
        if row.sjltz == 0 or not np.isfinite(row.sjltz):
            continue
        start = None
        for i, day in enumerate(days):
            if day > row.notice:
                start = i
                break
        if start is None:
            continue
        used += 1
        s = 1.0 if row.sjltz > 0 else -1.0
        col = sign.columns.get_loc(row.code)
        for j in range(start, min(start + HOLD, len(days))):
            sign.iat[j, col] = s
    gross = sign.abs().sum(axis=1).replace(0, np.nan)
    weights = sign.div(gross, axis=0).fillna(0.0)
    pnl = (weights * ret.fillna(0.0)).sum(axis=1)
    cost = (weights.diff().abs().fillna(weights.abs()) * COST).sum(axis=1)
    net = pnl - cost
    basket = ret.mean(axis=1)
    both = pd.DataFrame({"net": net, "basket": basket}).dropna()
    excess = both["net"] - both["basket"]
    stats = summarize(both["net"])
    ex = summarize(excess)
    result = {
        "rule": "After the earnings notice, hold sign(year-on-year profit growth) for the next 20 sessions. Equal weight, gross 1, 5bp per side. Not an analyst surprise.",
        "sign": "follow_profit_growth",
        "events_used": int(used),
        "in_market": float((gross.reindex(both.index).fillna(0) > 0).mean()),
        "strategy": stats,
        "excess_over_basket": ex,
        "basket": summarize(both["basket"]),
        "corr_with_basket": float(both["net"].corr(both["basket"])),
        "gates": {},
    }
    g = result["gates"]
    g["month_gt_5"] = ex["geo_month_pct"] > 5
    g["month_gt_1_5"] = ex["geo_month_pct"] > 1.5
    g["sharpe_gt_2"] = ex["sharpe"] > 2
    g["dd_lt_10"] = ex["max_dd"] > -0.10
    g["win_gt_60"] = ex["win"] > 0.60
    g["payoff_gt_2"] = ex["payoff"] > 2
    g["joint"] = all(g[k] for k in ("month_gt_5", "sharpe_gt_2", "dd_lt_10", "win_gt_60", "payoff_gt_2"))
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"events_used": used, "strategy": stats, "excess": ex, "corr": result["corr_with_basket"], "gates": result["gates"]}, indent=2))


if __name__ == "__main__":
    main()
