#!/usr/bin/env python3
"""Long yesterday's busiest Treasury future, short the quietest. Sign frozen first.

The four contracts are ZN, ZB, TN, and UB. Yesterday's volume picks the pair.
A tie is flat. The next session is open to close, one contract each side.
Costs are the 10-year and bond one-way bps already on the books: 1.6 for ZN
and TN, 3.0 for ZB and UB. If one contract is the volume leader on more than
half the days, this is a static long and it is not scored.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "models/tsy_volume_leader.json"
DAILY = Path.home() / "trading_data/kline/1d"
WIDE = Path.home() / "trading_data/kline/1d_wide"
EQUITY = 50884.01
ROOM = 2753.0
MULT = 1000.0
COST = {"ZN": 1.6e-4, "TN": 1.6e-4, "ZB": 3.0e-4, "UB": 3.0e-4}
NAMES = list(COST)


def _check_sign():
    volumes = pd.Series({"ZN": 10.0, "ZB": 3.0, "TN": 2.0, "UB": 1.0})
    leader, laggard = _pick(volumes)
    if leader != "ZN" or laggard != "UB":
        raise RuntimeError("the busiest and quietest contracts were not picked")
    # Leader rises one point, laggard is unchanged. The long profits.
    gross = MULT * (1.0 - 0.0)
    if not (gross > 0):
        raise RuntimeError("longing the busy contract was not a profit")


def _pick(volumes):
    kept = volumes.dropna()
    if len(kept) < 2:
        return None, None
    if int((kept == kept.max()).sum()) != 1 or int((kept == kept.min()).sum()) != 1:
        return None, None
    return str(kept.idxmax()), str(kept.idxmin())


def load(sym):
    path = DAILY / f"{sym}main.csv"
    if not path.exists():
        path = WIDE / f"{sym}main.csv"
    frame = pd.read_csv(path, usecols=["time", "open", "close", "volume"])
    for col in ("open", "close", "volume"):
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
    frame["day"] = pd.to_datetime(frame["time"], utc=True).dt.strftime("%Y-%m-%d")
    frame = frame.drop(columns=["time"]).dropna()
    return frame.drop_duplicates("day", keep="last").set_index("day").sort_index()


def summarize(ret):
    ret = ret.dropna()
    if len(ret) < 2:
        return {"days": int(len(ret))}
    eq = (1.0 + ret).cumprod()
    peak = eq.cummax()
    months = ret.resample("ME").sum()
    up = ret[ret > 0]
    down = ret[ret < 0]
    return {
        "days": int(len(ret)),
        "start": str(pd.Timestamp(ret.index.min()).date()),
        "end": str(pd.Timestamp(ret.index.max()).date()),
        "geo_month_pct": float(eq.iloc[-1] ** (1.0 / max(1, len(months))) - 1.0) * 100.0,
        "sharpe": float(ret.mean() / ret.std() * np.sqrt(252)) if ret.std() > 0 else 0.0,
        "max_dd": float((eq / peak - 1.0).min()),
        "win": float((ret > 0).mean()),
        "payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
    }


def main():
    _check_sign()
    opens, closes, volumes = {}, {}, {}
    for sym in NAMES:
        frame = load(sym)
        opens[sym] = frame["open"]
        closes[sym] = frame["close"]
        volumes[sym] = frame["volume"]
    op = pd.DataFrame(opens).sort_index()
    cl = pd.DataFrame(closes).sort_index()
    vol = pd.DataFrame(volumes).sort_index()
    both = op.join(cl, lsuffix="_o", rsuffix="_c").join(vol, rsuffix="_v")
    both = both.dropna()
    if any(not (80.0 < float(cl[sym].median()) < 180.0) for sym in NAMES):
        result = {
            "rule": "Treasury volume leader. Not scored: a price is not a percent of par.",
            "sign": "long_yesterdays_volume_leader",
            "scored": False,
        }
        OUT.write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result, indent=2))
        return
    yvol = vol.reindex(both.index).shift(1)
    picks = yvol.apply(_pick, axis=1, result_type="expand")
    picks.columns = ["leader", "laggard"]
    known = picks["leader"].dropna()
    counts = known.value_counts(normalize=True)
    modal = float(counts.max()) if len(counts) else 1.0
    if modal > 0.5:
        result = {
            "rule": "Long yesterday's busiest of ZN, ZB, TN, UB and short the quietest. Not scored: one contract leads on more than half the days.",
            "sign": "long_yesterdays_volume_leader",
            "scored": False,
            "modal_leader": str(counts.index[0]),
            "modal_leader_frac": modal,
        }
        OUT.write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result, indent=2))
        return
    pos = pd.DataFrame(0.0, index=both.index, columns=NAMES)
    for day, row in picks.iterrows():
        if row["leader"] is None or (isinstance(row["leader"], float) and np.isnan(row["leader"])):
            continue
        if row["leader"] == row["laggard"]:
            continue
        pos.at[day, row["leader"]] = 1.0
        pos.at[day, row["laggard"]] = -1.0
    move = cl.reindex(both.index) - op.reindex(both.index)
    ret_oc = move / op.reindex(both.index)
    bad = (ret_oc.abs() > 0.15).any(axis=1)
    pos = pos.mask(bad, 0.0)
    gross = (pos * move * MULT).sum(axis=1)
    turn = pos.diff().abs()
    turn.iloc[0] = pos.iloc[0].abs()
    cost = (turn * op.reindex(both.index) * MULT * pd.Series(COST)).sum(axis=1)
    net = (gross - cost) / EQUITY
    active = pos.abs().sum(axis=1) > 0
    if len(known):
        net = net.loc[known.index.min():]
    gross_ret = (gross / EQUITY).reindex(net.index)
    basket = ret_oc.mean(axis=1).reindex(net.index)
    cov = net.rolling(252, min_periods=126).cov(basket).shift(1)
    var = basket.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan)
    excess = (net - beta * basket).dropna()
    sigma2 = float(gross.reindex(net.index).std() * 2.0)
    scored_active = active.loc[net.index]
    net.index = pd.to_datetime(net.index)
    gross_ret.index = pd.to_datetime(gross_ret.index)
    basket.index = pd.to_datetime(basket.index)
    excess.index = pd.to_datetime(excess.index)
    stats = summarize(net)
    result = {
        "rule": "ZN, ZB, TN, UB. Long yesterday's volume leader and short the quietest, one contract each, next open to close. Ties are flat. 1.6bp on ZN and TN, 3.0bp on ZB and UB, paid on the position change.",
        "sign": "long_yesterdays_volume_leader",
        "scored": True,
        "modal_leader": str(counts.index[0]),
        "modal_leader_frac": modal,
        "leader_frac": {str(k): float(v) for k, v in counts.items()},
        "package_2sigma_usd": sigma2,
        "fits_drawdown_room": bool(sigma2 < ROOM),
        "room_usd": ROOM,
        **stats,
        "in_market": float(scored_active.mean()),
        "gross_before_cost": summarize(gross_ret),
        "buyhold": summarize(basket.dropna()),
        "excess_vs_buyhold": summarize(excess),
        "gates": {},
    }
    g = result["gates"]
    g["month_gt_5"] = stats.get("geo_month_pct", 0) > 5
    g["sharpe_gt_2"] = stats.get("sharpe", 0) > 2
    g["dd_lt_10"] = stats.get("max_dd", -1) > -0.10
    g["win_gt_60"] = stats.get("win", 0) > 0.60
    g["payoff_gt_2"] = stats.get("payoff", 0) > 2
    g["joint"] = all(g.values())
    ex = result["excess_vs_buyhold"]
    result["p1"] = {
        "month_gt_1_5": stats.get("geo_month_pct", 0) > 1.5,
        "sharpe_gt_1": stats.get("sharpe", 0) > 1.0,
        "dd_lt_12": stats.get("max_dd", -1) > -0.12,
        "win_gt_52": stats.get("win", 0) > 0.52,
        "excess_month_positive": ex.get("geo_month_pct", 0) > 0,
        "fits_room": result["fits_drawdown_room"],
    }
    result["p1"]["joint"] = all(result["p1"].values())
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({
        "days": result.get("days"),
        "start": result.get("start"),
        "end": result.get("end"),
        "modal_leader": result["modal_leader"],
        "modal_leader_frac": result["modal_leader_frac"],
        "leader_frac": result["leader_frac"],
        "geo_month_pct": result.get("geo_month_pct"),
        "sharpe": result.get("sharpe"),
        "max_dd": result.get("max_dd"),
        "win": result.get("win"),
        "payoff": result.get("payoff"),
        "in_market": result.get("in_market"),
        "gross_month": result["gross_before_cost"].get("geo_month_pct"),
        "package_2sigma_usd": result["package_2sigma_usd"],
        "fits_drawdown_room": result["fits_drawdown_room"],
        "excess_month": ex.get("geo_month_pct"),
        "p1": result["p1"],
        "joint": g["joint"],
    }, indent=2))


if __name__ == "__main__":
    main()
