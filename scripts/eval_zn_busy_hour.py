#!/usr/bin/env python3
"""Follow the busiest hour inside the ZN session. Sign frozen before the result.

The session is the 60-minute bars after the previous daily timestamp and at
or before this one. Grouping by the UTC calendar date is the wrong session.
The hour with the most volume sets the sign of its own open-to-close. A tie
takes the earlier hour. That sign is known at the session close and earns
the next session open-to-close, one contract. Cost is 1.6bp one-way on the
position change. This is not the 14:00 clock bar and not uptick volume.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "models/zn_busy_hour.json"
DAILY = Path.home() / "trading_data/kline/1d/ZNmain.csv"
HOUR = Path.home() / "trading_data/kline/60m/ZNmain.csv"
EQUITY = 50884.01
MULT = 1000.0
COST = 1.6e-4
ROOM = 2753.0


def _check_sign():
    # Two hours. The later one has more volume and closes above its open.
    hours = pd.DataFrame({
        "ts": pd.to_datetime(["2020-01-01 18:00:00+00:00", "2020-01-01 19:00:00+00:00"], utc=True),
        "open": [100.0, 100.0],
        "close": [99.0, 101.0],
        "volume": [1.0, 5.0],
    })
    sign = _busy_sign(hours)
    if sign != 1.0:
        raise RuntimeError("the busier up hour was not a long")


def _busy_sign(hours):
    if len(hours) == 0:
        return np.nan
    pick = hours.sort_values(["volume", "ts"], ascending=[False, True]).iloc[0]
    return float(np.sign(float(pick["close"]) - float(pick["open"])))


def session_signs(daily, hours):
    """One sign per daily timestamp. The bar stamped on the previous close is excluded."""
    hts = hours["ts"].astype("int64").to_numpy()
    rows = []
    hour_of = []
    for prev, ts, op, cl in zip(
        daily["ts"].shift(1), daily["ts"], daily["open"], daily["close"]
    ):
        if pd.isna(prev):
            continue
        i = int(np.searchsorted(hts, int(prev.value), side="right"))
        j = int(np.searchsorted(hts, int(ts.value), side="right"))
        if j <= i:
            continue
        window = hours.iloc[i:j]
        sign = _busy_sign(window)
        rows.append({
            "day": ts,
            "open": float(op),
            "close": float(cl),
            "sign": sign,
        })
        pick = window.sort_values(["volume", "ts"], ascending=[False, True]).iloc[0]
        hour_of.append(int(pd.Timestamp(pick["ts"]).hour))
    return pd.DataFrame(rows).set_index("day"), hour_of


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
    daily = pd.read_csv(DAILY, usecols=["time", "open", "close"])
    daily["open"] = pd.to_numeric(daily["open"], errors="coerce")
    daily["close"] = pd.to_numeric(daily["close"], errors="coerce")
    daily["ts"] = pd.to_datetime(daily["time"], utc=True)
    daily = daily.dropna(subset=["ts", "open", "close"]).drop_duplicates("ts").sort_values("ts")
    hours = pd.read_csv(HOUR, usecols=["time", "open", "close", "volume"])
    hours["open"] = pd.to_numeric(hours["open"], errors="coerce")
    hours["close"] = pd.to_numeric(hours["close"], errors="coerce")
    hours["volume"] = pd.to_numeric(hours["volume"], errors="coerce")
    hours["ts"] = pd.to_datetime(hours["time"], utc=True)
    hours = hours.dropna(subset=["ts", "open", "close", "volume"]).drop_duplicates("ts").sort_values("ts")
    frame, hour_of = session_signs(daily, hours)
    counts = pd.Series(hour_of).value_counts(normalize=True)
    modal = float(counts.max()) if len(counts) else 1.0
    # A single clock hour would be the rule already scored on ES. Do not keep going.
    if modal > 0.5:
        result = {
            "rule": "Busiest ZN hour. Not scored: one clock hour is more than half the sessions.",
            "sign": "follow_the_busiest_hour",
            "scored": False,
            "modal_hour_frac": modal,
        }
        OUT.write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result, indent=2))
        return
    oc = frame["close"] - frame["open"]
    pos = frame["sign"].shift(1)
    bad = (oc.abs() / frame["open"]) > 0.15
    pos = pos.mask(bad)
    turn = pos.diff().abs()
    if len(turn):
        turn.iloc[0] = abs(pos.iloc[0]) if pd.notna(pos.iloc[0]) else np.nan
    gross_dollar = pos * MULT * oc
    cost_dollar = turn * frame["open"] * MULT * COST
    net_dollar = gross_dollar - cost_dollar
    ret = (net_dollar / EQUITY).dropna()
    gross_ret = (gross_dollar / EQUITY).reindex(ret.index)
    buy = (MULT * oc / EQUITY).reindex(ret.index)
    cov = ret.rolling(252, min_periods=126).cov(buy).shift(1)
    var = buy.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan)
    excess = (ret - beta * buy).dropna()
    sigma2 = float(oc.std() * 2.0 * MULT)
    stats = summarize(ret)
    result = {
        "rule": "ZN only. The 60-minute bar with the most volume inside the daily session sets the sign of that bar's open-to-close. A tie takes the earlier bar. The next session open-to-close earns that sign, one contract. 1.6bp one-way on the position change. Sessions are bounded by the daily timestamps.",
        "sign": "follow_the_busiest_hour",
        "scored": True,
        "modal_hour_utc": int(counts.index[0]),
        "modal_hour_frac": float(modal),
        "package_2sigma_usd": sigma2,
        "fits_drawdown_room": bool(sigma2 < ROOM),
        "room_usd": ROOM,
        **stats,
        "in_market": float((pos.reindex(ret.index).abs() > 0).mean()),
        "gross_before_cost": summarize(gross_ret),
        "buyhold": summarize(buy.dropna()),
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
        "days": result["days"],
        "start": result["start"],
        "end": result["end"],
        "geo_month_pct": result["geo_month_pct"],
        "sharpe": result["sharpe"],
        "max_dd": result["max_dd"],
        "win": result["win"],
        "payoff": result["payoff"],
        "in_market": result["in_market"],
        "gross_month": result["gross_before_cost"].get("geo_month_pct"),
        "modal_hour_utc": result["modal_hour_utc"],
        "modal_hour_frac": result["modal_hour_frac"],
        "package_2sigma_usd": result["package_2sigma_usd"],
        "fits_drawdown_room": result["fits_drawdown_room"],
        "buyhold_month": result["buyhold"].get("geo_month_pct"),
        "excess_month": ex.get("geo_month_pct"),
        "p1": result["p1"],
        "joint": g["joint"],
    }, indent=2))


if __name__ == "__main__":
    main()
