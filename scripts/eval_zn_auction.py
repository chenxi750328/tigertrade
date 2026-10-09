#!/usr/bin/env python3
"""Long ZN after a 10-year note auction. Sign frozen before the result.

Dealers cheapen the sector into the auction. The rebound is the two sessions
after the auction date. The auction-day bar is not held, because that bar
still contains the pre-auction move. One ZN, close to close, flat otherwise.
1.6bp one-way on a position change. Dates are Treasury 10-year notes, not
TIPS. Do not add the pre-auction short after seeing this sample.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
ZN = Path.home() / "trading_data/kline/1d/ZNmain.csv"
AUCTIONS = Path.home() / "trading_data/alt/treasury_10y_note_auctions.csv"
OUT = ROOT / "models/zn_auction.json"
EQUITY = 50884.01
MULT = 1000.0
COST = 1.6e-4
ROOM = 2753.0
MARGIN = 2165.625


def summarize(ret):
    ret = ret.dropna()
    if len(ret) < 2:
        return {"days": int(len(ret))}
    eq = (1.0 + ret).cumprod()
    peak = eq.cummax()
    months = ret.resample("ME").sum()
    up, down = ret[ret > 0], ret[ret < 0]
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


def _check_sign():
    sessions = pd.to_datetime(["2020-01-07", "2020-01-08", "2020-01-09", "2020-01-10", "2020-01-13"], utc=True)
    auction = pd.Timestamp("2020-01-08", tz="UTC")
    later = sessions[sessions > auction][:2]
    held = pd.Series(0.0, index=sessions)
    held.loc[later] = 1.0
    if not (held.tolist() == [0.0, 0.0, 1.0, 1.0, 0.0]):
        raise RuntimeError("the long was not the two sessions after the auction")
    earn = 1.0 * (101.0 - 100.0)
    if not (earn > 0):
        raise RuntimeError("a rising rebound was not a profit")


def main():
    _check_sign()
    if not (MARGIN < ROOM):
        raise RuntimeError("one ZN margin no longer fits the room")
    auctions = pd.read_csv(AUCTIONS)
    auctions["auction"] = pd.to_datetime(auctions["auction_date"], utc=True)
    zn = pd.read_csv(ZN, usecols=["time", "close"])
    zn["close"] = pd.to_numeric(zn["close"], errors="coerce")
    zn["ts"] = pd.to_datetime(zn["time"], utc=True)
    zn = zn.dropna(subset=["ts", "close"])
    zn = zn[zn["close"] > 0].drop_duplicates("ts").sort_values("ts").set_index("ts")
    session = pd.to_datetime(pd.Series(zn.index.tz_convert(None).normalize(), index=zn.index), utc=True)
    held = pd.Series(0.0, index=zn.index)
    used = 0
    for auction in auctions["auction"]:
        later = session[session > auction]
        if later.empty:
            continue
        # A 1979 auction is not "the next two sessions" of a 2017 file.
        if (later.iloc[0] - auction).days > 7:
            continue
        pick = later.iloc[:2].index
        held.loc[pick] = 1.0
        used += 1
    cc = zn["close"].diff()
    held = held.mask((cc.abs() / zn["close"].shift(1)) > 0.15, 0.0)
    turn = held.diff().abs()
    if len(turn):
        turn.iloc[0] = abs(held.iloc[0])
    gross_dollar = held * MULT * cc
    cost_dollar = turn * zn["close"].shift(1) * MULT * COST
    net_dollar = (gross_dollar - cost_dollar).dropna()
    ret = (net_dollar / EQUITY).replace([np.inf, -np.inf], np.nan).dropna()
    buy = (MULT * cc / EQUITY).reindex(ret.index)
    cov = ret.rolling(252, min_periods=126).cov(buy).shift(1)
    var = buy.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan)
    excess = (ret - beta * buy).dropna()
    worst_252 = float((MULT * cc).dropna().tail(252).min())
    block = held.reindex(net_dollar.index).fillna(0.0)
    trip_id = block.ne(block.shift(1).fillna(0.0)).cumsum().where(block != 0)
    trip_pnl = net_dollar.groupby(trip_id).sum().dropna()
    up, down = trip_pnl[trip_pnl > 0], trip_pnl[trip_pnl < 0]
    stats = summarize(ret)
    mid = ret.index[len(ret) // 2]
    months = max(1, ret.resample("ME").sum().shape[0])
    result = {
        "rule": "One ZN. Long the two sessions after a Treasury 10-year note auction. The auction-day session is flat. Close to close. 1.6bp one-way on a position change. Not the pre-auction short.",
        "sign": "long_two_sessions_after_10y_auction",
        "scored": True,
        "auctions_in_file": int(len(auctions)),
        "auctions_with_a_following_session": used,
        "lots": 1,
        "margin_usd": MARGIN,
        "room_usd": ROOM,
        "worst_last_252_usd": worst_252,
        "fits_drawdown_room": bool(abs(worst_252) < ROOM and MARGIN < ROOM),
        **stats,
        "in_market": float((held.reindex(ret.index) > 0).mean()),
        "mean_usd_per_month": float(net_dollar.sum() / months),
        "p1_usd_per_month": EQUITY * 0.015,
        "trips": int(len(trip_pnl)),
        "trip_win": float((trip_pnl > 0).mean()) if len(trip_pnl) else 0.0,
        "trip_payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
        "trip_mean_usd": float(trip_pnl.mean()) if len(trip_pnl) else 0.0,
        "buyhold": summarize(buy.replace(0.0, np.nan).dropna()),
        "excess_vs_lagged_beta": summarize(excess),
        "first_half": summarize(ret.loc[:mid]),
        "second_half": summarize(ret.loc[mid:]),
        "gates": {},
    }
    g = result["gates"]
    g["month_gt_5"] = stats.get("geo_month_pct", 0) > 5
    g["sharpe_gt_2"] = stats.get("sharpe", 0) > 2
    g["dd_lt_10"] = stats.get("max_dd", -1) > -0.10
    g["win_gt_60"] = result["trip_win"] > 0.60
    g["payoff_gt_2"] = result["trip_payoff"] > 2
    g["joint"] = all(g.values())
    ex = result["excess_vs_lagged_beta"]
    result["p1"] = {
        "month_gt_1_5": stats.get("geo_month_pct", 0) > 1.5,
        "sharpe_gt_1": stats.get("sharpe", 0) > 1.0,
        "dd_lt_12": stats.get("max_dd", -1) > -0.12,
        "win_gt_52": result["trip_win"] > 0.52,
        "excess_month_positive": ex.get("geo_month_pct", 0) > 0,
        "fits_room": result["fits_drawdown_room"],
    }
    result["p1"]["joint"] = all(result["p1"].values())
    result["note"] = "Do not add a pre-auction short after this result. One lot only."
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({
        "days": result["days"],
        "start": result["start"],
        "end": result["end"],
        "auctions_with_a_following_session": used,
        "geo_month_pct": result["geo_month_pct"],
        "sharpe": result["sharpe"],
        "max_dd": result["max_dd"],
        "in_market": result["in_market"],
        "mean_usd_per_month": result["mean_usd_per_month"],
        "trips": result["trips"],
        "trip_win": result["trip_win"],
        "trip_payoff": result["trip_payoff"],
        "trip_mean_usd": result["trip_mean_usd"],
        "buyhold_month": result["buyhold"].get("geo_month_pct"),
        "excess_month": ex.get("geo_month_pct"),
        "excess_sharpe": ex.get("sharpe"),
        "first_half_sharpe": result["first_half"].get("sharpe"),
        "second_half_sharpe": result["second_half"].get("sharpe"),
        "p1": result["p1"],
        "joint": g["joint"],
    }, indent=2))


if __name__ == "__main__":
    main()
