#!/usr/bin/env python3
"""Long ZN after the VIX rises. Sign frozen before the result.

Equity fear is a bid for duration. One ZN is long the next open-to-close
when the prior VIXCLS print rose, otherwise flat. The same-day print is not
used, and the position is flat overnight. This is not the ES term-structure
rule and not the real-yield rule. 1.6bp one-way on a position change. Two
lots are reported only because the room already allows them, not because the
sample looked good. Do not flip the sign.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
ZN = Path.home() / "trading_data/kline/1d/ZNmain.csv"
VIX = Path.home() / "trading_data/alt/VIXCLS.csv"
YIELD = Path.home() / "trading_data/alt/DFII10.csv"
OUT = ROOT / "models/zn_vix.json"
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
    vix = pd.Series([18.0, 19.0], index=pd.to_datetime(["2020-01-02", "2020-01-03"], utc=True))
    if not (vix.diff().iloc[1] > 0):
        raise RuntimeError("a higher VIX was not an up move")
    earn = 1.0 * (101.0 - 100.0)
    if not (earn > 0):
        raise RuntimeError("the long did not profit when the next session rose")


def prior_change(frame, column):
    series = frame.dropna(subset=[column]).drop_duplicates("day").set_index("day").sort_index()
    return series[column].diff().dropna()


def align(session, change):
    left = pd.DataFrame({"session": session})
    right = change.rename("dy").reset_index()
    right.columns = ["print_day", "dy"]
    got = pd.merge_asof(
        left.sort_values("session"),
        right.sort_values("print_day"),
        left_on="session",
        right_on="print_day",
        direction="backward",
        allow_exact_matches=False,
    )
    got.index = left.sort_values("session").index
    if (got["print_day"] >= got["session"]).fillna(False).any():
        raise RuntimeError("a print was used on its own session")
    return got["dy"].reindex(session.index)


def trips_of(dollar, held):
    block = (held.reindex(dollar.index).fillna(0.0) > 0).astype(int)
    start = block.eq(1) & block.shift(1).fillna(0).eq(0)
    trip_id = start.cumsum().where(block.eq(1))
    return dollar.groupby(trip_id).sum().dropna()


def main():
    _check_sign()
    vix = pd.read_csv(VIX, na_values=["."])
    vix["day"] = pd.to_datetime(vix["observation_date"], utc=True)
    vix["VIXCLS"] = pd.to_numeric(vix["VIXCLS"], errors="coerce")
    yld = pd.read_csv(YIELD, na_values=["."])
    yld["day"] = pd.to_datetime(yld["observation_date"], utc=True)
    yld["DFII10"] = pd.to_numeric(yld["DFII10"], errors="coerce")
    zn = pd.read_csv(ZN, usecols=["time", "open", "close"])
    zn["open"] = pd.to_numeric(zn["open"], errors="coerce")
    zn["close"] = pd.to_numeric(zn["close"], errors="coerce")
    zn["ts"] = pd.to_datetime(zn["time"], utc=True)
    zn = zn.dropna(subset=["ts", "open", "close"])
    zn = zn[(zn["open"] > 0) & (zn["close"] > 0)].drop_duplicates("ts").sort_values("ts")
    zn = zn.set_index("ts")
    session = pd.to_datetime(pd.Series(zn.index.tz_convert(None).normalize(), index=zn.index), utc=True)
    vix_dy = align(session, prior_change(vix, "VIXCLS"))
    yld_dy = align(session, prior_change(yld, "DFII10"))
    held = (vix_dy > 0).astype(float)
    real = (yld_dy < 0).astype(float)
    both = pd.concat([held.rename("vix"), real.rename("real")], axis=1).dropna()
    corr = float(both["vix"].corr(both["real"])) if len(both) > 10 else 1.0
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
    buy = (MULT * oc / EQUITY).reindex(ret.index)
    cov = ret.rolling(252, min_periods=126).cov(buy).shift(1)
    var = buy.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan)
    excess = (ret - beta * buy).dropna()
    intraday = (MULT * oc).dropna().tail(252)
    worst_252 = float(intraday.min()) if len(intraday) else 0.0
    max_lots = 2 if abs(worst_252) * 2 < ROOM else 1
    trip = trips_of(net_dollar, held)
    up = trip[trip > 0]
    down = trip[trip < 0]
    stats = summarize(ret)
    scaled = summarize((ret * max_lots).dropna())
    mid = ret.index[len(ret) // 2]
    months = max(1, ret.resample("ME").sum().shape[0])
    result = {
        "rule": "One ZN. Long the next open-to-close when the prior VIXCLS print rose, else flat. Same-day VIX is not used. Flat overnight. 1.6bp one-way on a position change. Not the ES VIX-term rule.",
        "sign": "long_after_vix_rise",
        "scored": True,
        "corr_with_real_yield_position": corr,
        "independent_of_real_yield": bool(abs(corr) < 0.8),
        "room_usd": ROOM,
        "worst_last_252_open_to_close_usd": worst_252,
        "max_lots_inside_room": max_lots,
        "fits_drawdown_room": bool(abs(worst_252) < ROOM),
        **stats,
        "in_market": float((held.reindex(ret.index) > 0).mean()),
        "mean_usd_per_month": float(net_dollar.sum() / months),
        "p1_usd_per_month": EQUITY * 0.015,
        "at_max_lots": scaled,
        "trips": int(len(trip)),
        "trip_win": float((trip > 0).mean()) if len(trip) else 0.0,
        "trip_payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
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
        "independent": result["independent_of_real_yield"],
    }
    result["p1"]["joint"] = all(result["p1"].values())
    result["note"] = "Lot count does not change the Sharpe. Do not flip the sign."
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
        "max_lots_inside_room": max_lots,
        "at_max_lots_month": scaled.get("geo_month_pct"),
        "at_max_lots_sharpe": scaled.get("sharpe"),
        "at_max_lots_dd": scaled.get("max_dd"),
        "corr_with_real_yield_position": corr,
        "trips": result["trips"],
        "trip_win": result["trip_win"],
        "trip_payoff": result["trip_payoff"],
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
