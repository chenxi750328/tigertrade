#!/usr/bin/env python3
"""Follow the first half of ZN session volume. Sign frozen before the result.

The session is the 60-minute bars after the previous daily timestamp and at
or before this one. The bar where cumulative volume reaches half the session
sets the sign of the move from the session open to that bar's close. The
position earns the move from that close to the session close, one contract,
and is flat overnight. A round trip is 3.2bp. If that midpoint bar falls in
one clock hour on more than half the days, this is a clock rule and it is
not scored.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "models/zn_volume_half.json"
DAILY = Path.home() / "trading_data/kline/1d/ZNmain.csv"
HOUR = Path.home() / "trading_data/kline/60m/ZNmain.csv"
EQUITY = 50884.01
MULT = 1000.0
TICK = 1.0 / 64.0
ROUND_TRIP = 3.2e-4
ROOM = 2753.0


def _check_sign():
    # First bar has all the volume and closes up. The later bar rises. Follow profits.
    hours = pd.DataFrame({
        "open": [100.0, 101.0],
        "close": [101.0, 102.0],
        "volume": [10.0, 1.0],
    })
    sign, earned, _hour = _half(hours)
    if sign != 1.0 or not (earned > 0):
        raise RuntimeError("following the first half of volume was not a profit")


def _half(hours):
    """Return sign, second-half price change, and the midpoint hour."""
    if len(hours) < 2 or float(hours["volume"].sum()) <= 0:
        return np.nan, np.nan, None
    cum = hours["volume"].cumsum()
    total = float(cum.iloc[-1])
    hit = cum >= total / 2.0
    k = int(hit.values.argmax())
    if k >= len(hours) - 1:
        return np.nan, np.nan, None
    sign = float(np.sign(float(hours["close"].iloc[k]) - float(hours["open"].iloc[0])))
    earned = float(hours["close"].iloc[-1]) - float(hours["close"].iloc[k])
    hour = int(pd.Timestamp(hours["ts"].iloc[k]).hour) if "ts" in hours.columns else 0
    return sign, earned, hour


def summarize(ret):
    ret = ret.dropna()
    if len(ret) < 2:
        return {"days": int(len(ret))}
    eq = (1.0 + ret).cumprod()
    peak = eq.cummax()
    months = ret.resample("ME").sum()
    up = ret[ret > 0]
    down = ret[ret < 0]
    std = float(ret.std())
    return {
        "days": int(len(ret)),
        "start": str(pd.Timestamp(ret.index.min()).date()),
        "end": str(pd.Timestamp(ret.index.max()).date()),
        "geo_month_pct": float(eq.iloc[-1] ** (1.0 / max(1, len(months))) - 1.0) * 100.0,
        "sharpe": float(ret.mean() / std * np.sqrt(252)) if std > 0 else 0.0,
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
    daily = daily.dropna().drop_duplicates("ts").sort_values("ts")
    hours = pd.read_csv(HOUR, usecols=["time", "open", "close", "volume"])
    for col in ("open", "close", "volume"):
        hours[col] = pd.to_numeric(hours[col], errors="coerce")
    hours["ts"] = pd.to_datetime(hours["time"], utc=True)
    hours = hours.dropna().drop_duplicates("ts").sort_values("ts")
    hts = hours["ts"].astype("int64").to_numpy()
    rows = []
    for prev, ts, op, cl in zip(daily["ts"].shift(1), daily["ts"], daily["open"], daily["close"]):
        if pd.isna(prev):
            continue
        i = int(np.searchsorted(hts, int(prev.value), side="right"))
        j = int(np.searchsorted(hts, int(ts.value), side="right"))
        if j - i < 2:
            continue
        window = hours.iloc[i:j]
        sign, earned, hour = _half(window)
        if hour is None or not np.isfinite(sign):
            continue
        rows.append({
            "day": ts,
            "open": float(op),
            "close": float(cl),
            "entry": float(window["close"].iloc[int((window["volume"].cumsum() >= window["volume"].sum() / 2.0).values.argmax())]),
            "sign": sign,
            "earned": earned,
            "hour": hour,
        })
    frame = pd.DataFrame(rows).set_index("day")
    counts = frame["hour"].value_counts(normalize=True)
    modal = float(counts.max()) if len(counts) else 1.0
    if modal > 0.5:
        result = {
            "rule": "First half of ZN session volume. Not scored: the midpoint falls in one clock hour on more than half the days.",
            "sign": "follow_the_first_volume_half",
            "scored": False,
            "modal_hour_utc": int(counts.index[0]),
            "modal_hour_frac": modal,
        }
        OUT.write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result, indent=2))
        return
    pos = frame["sign"].where(frame["sign"] != 0, np.nan)
    bad = (frame["close"] / frame["open"] - 1.0).abs() > 0.15
    pos = pos.mask(bad)
    gross = pos * MULT * frame["earned"]
    cost = pos.abs() * frame["entry"] * MULT * ROUND_TRIP
    net = ((gross - cost) / EQUITY).dropna()
    gross_ret = (gross / EQUITY).reindex(net.index)
    # Always long the second half. Not a direction chosen after the result.
    second = (MULT * frame["earned"] / EQUITY).reindex(net.index)
    cov = net.rolling(252, min_periods=126).cov(second).shift(1)
    var = second.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan)
    excess = (net - beta * second).dropna()
    sigma2 = float((MULT * frame["earned"]).std() * 2.0)
    stats = summarize(net)
    result = {
        "rule": "ZN only. The 60-minute bar where session volume reaches one half sets the sign from the session open to that close. That sign earns the rest of the session, one contract, flat overnight. Round trip 3.2bp. Sessions are bounded by the daily timestamps.",
        "sign": "follow_the_first_volume_half",
        "scored": True,
        "modal_hour_utc": int(counts.index[0]),
        "modal_hour_frac": modal,
        "median_second_half_ticks": float((frame["earned"].abs() / TICK).median()),
        "package_2sigma_usd": sigma2,
        "fits_drawdown_room": bool(sigma2 < ROOM),
        "room_usd": ROOM,
        **stats,
        "in_market": float(pos.reindex(net.index).notna().mean()),
        "gross_before_cost": summarize(gross_ret),
        "always_long_second_half": summarize(second.dropna()),
        "excess_vs_second_half": summarize(excess),
        "gates": {},
    }
    g = result["gates"]
    g["month_gt_5"] = stats.get("geo_month_pct", 0) > 5
    g["sharpe_gt_2"] = stats.get("sharpe", 0) > 2
    g["dd_lt_10"] = stats.get("max_dd", -1) > -0.10
    g["win_gt_60"] = stats.get("win", 0) > 0.60
    g["payoff_gt_2"] = stats.get("payoff", 0) > 2
    g["joint"] = all(g.values())
    ex = result["excess_vs_second_half"]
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
        "modal_hour_utc": result["modal_hour_utc"],
        "modal_hour_frac": result["modal_hour_frac"],
        "median_second_half_ticks": result["median_second_half_ticks"],
        "geo_month_pct": result["geo_month_pct"],
        "sharpe": result["sharpe"],
        "max_dd": result["max_dd"],
        "win": result["win"],
        "payoff": result["payoff"],
        "in_market": result["in_market"],
        "gross_month": result["gross_before_cost"].get("geo_month_pct"),
        "second_half_month": result["always_long_second_half"].get("geo_month_pct"),
        "excess_month": ex.get("geo_month_pct"),
        "package_2sigma_usd": result["package_2sigma_usd"],
        "fits_drawdown_room": result["fits_drawdown_room"],
        "p1": result["p1"],
        "joint": g["joint"],
    }, indent=2))


if __name__ == "__main__":
    main()
