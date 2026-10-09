#!/usr/bin/env python3
"""Fade crowded asset-manager positioning in ZN. Sign frozen before the result.

Asset managers are the real-money longs in the financial COT file (the swap
column on a financial future). A 156-week z above +1 means they are crowded:
the next week is short one ZN. A z below -1 is long one ZN. Otherwise flat.
The Tuesday report is released Friday, so a print is usable only on sessions
at least 7 days later. This is not the leveraged-money fade already scored,
and the sign is not flipped after the sample. 1.6bp one-way on a position
change. One contract. Do not change the z window after seeing the result.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
ZN = Path.home() / "trading_data/kline/1d/ZNmain.csv"
COT = Path.home() / "trading_data/alt/cot_features.csv"
OUT = ROOT / "models/zn_asset_mgr.json"
EQUITY = 50884.01
MULT = 1000.0
COST = 1.6e-4
ROOM = 2753.0
Z_WIN = 156
Z_MIN = 52
Z_ENTER = 1.0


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
    # Asset managers extremely long. Next close is lower. The short must profit.
    z = pd.Series([2.0], index=pd.to_datetime(["2020-01-07"], utc=True))
    pos = pd.Series(np.where(z > Z_ENTER, -1.0, np.where(z < -Z_ENTER, 1.0, 0.0)), index=z.index)
    if not (pos.iloc[0] == -1.0):
        raise RuntimeError("a crowded asset-manager long was not a short")
    earn = pos.iloc[0] * (99.0 - 100.0)
    if not (earn > 0):
        raise RuntimeError("shorting the crowded long did not profit when price fell")


def asset_mgr_z(cot, column="cot_ZN_sw_ratio"):
    sw = pd.to_numeric(cot[column], errors="coerce")
    mm = pd.to_numeric(cot["cot_ZN_mm_ratio"], errors="coerce")
    idx = pd.to_datetime(cot.iloc[:, 0], utc=True)
    sw.index = idx
    mm.index = idx
    sw = sw[~sw.index.duplicated(keep="last")].sort_index()
    mm = mm.reindex(sw.index)
    # Filled Tuesdays repeat the last print. The z window should see reports, not copies.
    changed = sw.ne(sw.shift(1))
    reports = sw.where(changed).dropna()
    mu = reports.rolling(Z_WIN, min_periods=Z_MIN).mean()
    sd = reports.rolling(Z_WIN, min_periods=Z_MIN).std()
    z = ((reports - mu) / sd.replace(0.0, np.nan)).dropna()
    return z, sw, mm


def main():
    import sys
    column = sys.argv[1] if len(sys.argv) > 1 else "cot_ZN_sw_ratio"
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else OUT
    sign = sys.argv[3] if len(sys.argv) > 3 else "fade_asset_manager_crowding"
    _check_sign()
    cot = pd.read_csv(COT)
    z, sw, mm = asset_mgr_z(cot, column)
    both = pd.concat([sw.rename("sw"), mm.rename("mm")], axis=1).dropna()
    corr = float(both["sw"].corr(both["mm"])) if len(both) > 10 else 1.0
    if corr > 0.98:
        result = {
            "rule": "Fade ZN asset-manager z. Not scored: the series matches leveraged money.",
            "sign": "fade_asset_manager_crowding",
            "scored": False,
            "corr_with_leveraged_money": corr,
        }
        out.write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result, indent=2))
        return
    # Usable only 7 days after the Tuesday report.
    usable = z.copy()
    usable.index = usable.index + pd.Timedelta(days=7)
    zn = pd.read_csv(ZN, usecols=["time", "open", "close"])
    zn["open"] = pd.to_numeric(zn["open"], errors="coerce")
    zn["close"] = pd.to_numeric(zn["close"], errors="coerce")
    zn["ts"] = pd.to_datetime(zn["time"], utc=True)
    zn = zn.dropna(subset=["ts", "open", "close"])
    zn = zn[(zn["open"] > 0) & (zn["close"] > 0)].drop_duplicates("ts").sort_values("ts")
    zn = zn.set_index("ts")
    known = usable.reindex(zn.index.union(usable.index)).sort_index().ffill()
    known = known.reindex(zn.index)
    # The fill must not use a report that is still inside the 7-day blackout.
    if known.notna().any():
        first = known.first_valid_index()
        earliest_ok = z.index.min() + pd.Timedelta(days=7)
        if first < earliest_ok:
            raise RuntimeError("a report was used inside the 7-day blackout")
    pos = pd.Series(np.where(known > Z_ENTER, -1.0, np.where(known < -Z_ENTER, 1.0, 0.0)), index=zn.index)
    pos = pos.where(known.notna(), 0.0)
    cc = zn["close"].diff()
    bad = (cc.abs() / zn["close"].shift(1)) > 0.15
    pos = pos.mask(bad, 0.0)
    held = pos.shift(1).fillna(0.0)
    turn = held.diff().abs()
    if len(turn):
        turn.iloc[0] = abs(held.iloc[0])
    gross_dollar = held * MULT * cc
    cost_dollar = turn * zn["close"].shift(1) * MULT * COST
    net_dollar = (gross_dollar - cost_dollar).dropna()
    ret = net_dollar / EQUITY
    gross_ret = (gross_dollar / EQUITY).reindex(ret.index)
    buy = (MULT * cc / EQUITY).reindex(ret.index).fillna(0.0)
    cov = ret.rolling(252, min_periods=126).cov(buy).shift(1)
    var = buy.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan)
    excess = (ret - beta * buy).dropna()
    daily_dollar = (MULT * cc).dropna()
    sigma2 = float(daily_dollar.std() * 2.0) if daily_dollar.std() > 0 else 0.0
    worst = float(daily_dollar.min()) if len(daily_dollar) else 0.0
    last252 = daily_dollar.tail(252)
    worst_252 = float(last252.min()) if len(last252) else 0.0
    stats = summarize(ret)
    mid = ret.index[len(ret) // 2]
    result = {
        "rule": f"One ZN. Short when {column} 156-week z is above +1, long when below -1, else flat. The Tuesday print is used only on sessions at least 7 days later. Close to close. 1.6bp one-way when the position changes.",
        "sign": sign,
        "column": column,
        "scored": True,
        "corr_with_leveraged_money": corr,
        "z_window": Z_WIN,
        "z_enter": Z_ENTER,
        "room_usd": ROOM,
        "package_2sigma_usd": sigma2,
        "worst_close_to_close_usd": worst,
        "worst_last_252_usd": worst_252,
        "fits_drawdown_room": bool(abs(worst_252) < ROOM),
        "note": (
            f"{column} correlates {corr:+.2f} with leveraged money. "
            + (
                "This is the mirror of the fade already scored in cot_es_zn, not a new sign. Do not flip it. "
                if abs(corr) >= 0.8
                else "This series is not the leveraged-money fade. "
            )
            + "Last-252 worst day is the room test. Do not change the z window."
        ),
        **stats,
        "in_market": float((held.reindex(ret.index).abs() > 0).mean()),
        "frac_short": float((held.reindex(ret.index) < 0).mean()),
        "gross_before_cost": summarize(gross_ret.dropna()),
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
    g["win_gt_60"] = stats.get("win", 0) > 0.60
    g["payoff_gt_2"] = stats.get("payoff", 0) > 2
    g["joint"] = all(g.values())
    ex = result["excess_vs_lagged_beta"]
    result["p1"] = {
        "month_gt_1_5": stats.get("geo_month_pct", 0) > 1.5,
        "sharpe_gt_1": stats.get("sharpe", 0) > 1.0,
        "dd_lt_12": stats.get("max_dd", -1) > -0.12,
        "win_gt_52": stats.get("win", 0) > 0.52,
        "excess_month_positive": ex.get("geo_month_pct", 0) > 0,
        "fits_room": result["fits_drawdown_room"],
    }
    result["p1"]["joint"] = all(result["p1"].values())
    out.write_text(json.dumps(result, indent=2) + "\n")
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
        "frac_short": result["frac_short"],
        "corr_with_leveraged_money": corr,
        "fits_drawdown_room": result["fits_drawdown_room"],
        "worst_close_to_close_usd": worst,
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
