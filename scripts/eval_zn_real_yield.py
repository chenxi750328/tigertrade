#!/usr/bin/env python3
"""Long ZN after the 10-year real yield falls. Sign frozen before this sample.

The same rule was already scored on GC and SIL: long the next session when
yesterday's DFII10 fell, otherwise flat. Those contracts do not fit the
drawdown room. This run keeps that sign and moves it onto one ZN, which does.
The yield print is used only on a later session. Open to close, so the
position is flat overnight. 1.6bp one-way when the position changes. Do not
flip the sign after seeing the sample.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
ZN = Path.home() / "trading_data/kline/1d/ZNmain.csv"
YIELD = Path.home() / "trading_data/alt/DFII10.csv"
OUT = ROOT / "models/zn_real_yield.json"
EQUITY = 50884.01
MULT = 1000.0
COST = 1.6e-4
ROOM = 2753.0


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


def _check_sign():
    # Yield falls. The next open-to-close rises. The long must take that day only.
    y = pd.Series([2.0, 1.9], index=pd.to_datetime(["2020-01-02", "2020-01-03"], utc=True))
    dy = y.diff()
    if not (dy.iloc[1] < 0):
        raise RuntimeError("a lower real yield was not a down move")
    pos = pd.Series([0.0, 1.0])
    earn = pos.iloc[1] * (101.0 - 100.0)
    if not (earn > 0 and pos.iloc[0] == 0.0):
        raise RuntimeError("the long did not earn the session after the yield fall")


def trips_of(dollar, held):
    block = (held.reindex(dollar.index).fillna(0.0) > 0).astype(int)
    start = block.eq(1) & block.shift(1).fillna(0).eq(0)
    trip_id = start.cumsum().where(block.eq(1))
    pnl = dollar.groupby(trip_id).sum().dropna()
    return pnl


def main():
    _check_sign()
    yld = pd.read_csv(YIELD, na_values=["."])
    yld["day"] = pd.to_datetime(yld["observation_date"], utc=True)
    yld["DFII10"] = pd.to_numeric(yld["DFII10"], errors="coerce")
    yld = yld.dropna(subset=["DFII10"]).drop_duplicates("day").set_index("day").sort_index()
    dy = yld["DFII10"].diff().dropna()
    zn = pd.read_csv(ZN, usecols=["time", "open", "close"])
    zn["open"] = pd.to_numeric(zn["open"], errors="coerce")
    zn["close"] = pd.to_numeric(zn["close"], errors="coerce")
    zn["ts"] = pd.to_datetime(zn["time"], utc=True)
    zn = zn.dropna(subset=["ts", "open", "close"])
    zn = zn[(zn["open"] > 0) & (zn["close"] > 0)].drop_duplicates("ts").sort_values("ts")
    zn = zn.set_index("ts")
    session = pd.Series(zn.index.tz_convert(None).normalize(), index=zn.index)
    session = pd.to_datetime(session, utc=True)
    left = pd.DataFrame({"session": session})
    right = dy.rename("dy").reset_index().rename(columns={"day": "yield_day"})
    got = pd.merge_asof(
        left.sort_values("session"),
        right.sort_values("yield_day"),
        left_on="session",
        right_on="yield_day",
        direction="backward",
        allow_exact_matches=False,
    )
    got.index = left.sort_values("session").index
    if (got["yield_day"] >= got["session"]).any():
        raise RuntimeError("a yield print was used on its own session")
    held = (got["dy"] < 0).astype(float).reindex(zn.index).fillna(0.0)
    oc = zn["close"] - zn["open"]
    bad = (oc.abs() / zn["open"]) > 0.15
    held = held.mask(bad, 0.0)
    turn = held.diff().abs()
    if len(turn):
        turn.iloc[0] = abs(held.iloc[0])
    gross_dollar = held * MULT * oc
    cost_dollar = turn * zn["open"] * MULT * COST
    net_dollar = (gross_dollar - cost_dollar).dropna()
    ret = net_dollar / EQUITY
    gross_ret = (gross_dollar / EQUITY).reindex(ret.index)
    buy = (MULT * oc / EQUITY).reindex(ret.index)
    cov = ret.rolling(252, min_periods=126).cov(buy).shift(1)
    var = buy.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan)
    excess = (ret - beta * buy).dropna()
    intraday = (MULT * oc).dropna().tail(252)
    worst_252 = float(intraday.min()) if len(intraday) else 0.0
    trip = trips_of(net_dollar, held)
    up = trip[trip > 0]
    down = trip[trip < 0]
    stats = summarize(ret)
    mid = ret.index[len(ret) // 2]
    months = max(1, ret.resample("ME").sum().shape[0])
    result = {
        "rule": "One ZN. Long the next open-to-close when the prior DFII10 print fell, else flat. Same-day yield is not used. Flat overnight. 1.6bp one-way on a position change. Same sign as the GC/SIL real-yield rule.",
        "sign": "long_after_real_yield_fall",
        "scored": True,
        "room_usd": ROOM,
        "worst_last_252_open_to_close_usd": worst_252,
        "fits_drawdown_room": bool(abs(worst_252) < ROOM),
        **stats,
        "in_market": float((held.reindex(ret.index) > 0).mean()),
        "mean_usd_per_month": float(net_dollar.sum() / months),
        "p1_usd_per_month": EQUITY * 0.015,
        "trips": int(len(trip)),
        "trip_win": float((trip > 0).mean()) if len(trip) else 0.0,
        "trip_payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
        "gross_before_cost": summarize(gross_ret.dropna()),
        "buyhold_open_to_close": summarize(buy.dropna()),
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
    result["note"] = "Sign is the one already used on GC and SIL. Do not flip it. Dollar pace is compared with 1.5% of the 2026-10-06 equity."
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({
        "days": result["days"],
        "start": result["start"],
        "end": result["end"],
        "geo_month_pct": result["geo_month_pct"],
        "sharpe": result["sharpe"],
        "max_dd": result["max_dd"],
        "in_market": result["in_market"],
        "mean_usd_per_month": result["mean_usd_per_month"],
        "p1_usd_per_month": result["p1_usd_per_month"],
        "trips": result["trips"],
        "trip_win": result["trip_win"],
        "trip_payoff": result["trip_payoff"],
        "fits_drawdown_room": result["fits_drawdown_room"],
        "buyhold_month": result["buyhold_open_to_close"].get("geo_month_pct"),
        "excess_month": ex.get("geo_month_pct"),
        "excess_sharpe": ex.get("sharpe"),
        "first_half_sharpe": result["first_half"].get("sharpe"),
        "second_half_sharpe": result["second_half"].get("sharpe"),
        "p1": result["p1"],
        "joint": g["joint"],
    }, indent=2))


if __name__ == "__main__":
    main()
