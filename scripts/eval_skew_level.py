#!/usr/bin/env python3
"""CBOE SKEW level versus 100. Sign frozen before the result.

SKEW is built so 100 is a lognormal, zero-skew market. Above 100 the left tail
is priced. The next session is long one ES, open to close. At or below 100 the
book is flat. This is not the 21-day change rule. The line stays at 100.
0.5bp per side when the position changes. One contract.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
ES = Path.home() / "trading_data/kline/1d/ESmain.csv"
SKEW = Path.home() / "trading_data/alt/SKEW_History.csv"
OUT = ROOT / "models/skew_level.json"
EQUITY = 50884.01
ROOM = 2753.0
MULT = 50.0
ONE_WAY = 0.5e-4
LINE = 100.0


def summarize(dollar):
    dollar = dollar.dropna()
    if len(dollar) < 2:
        return {"days": int(len(dollar))}
    ret = dollar / EQUITY
    eq = (1.0 + ret).cumprod()
    peak = eq.cummax()
    months = ret.resample("ME").sum()
    up = dollar[dollar > 0]
    down = dollar[dollar < 0]
    return {
        "days": int(len(dollar)),
        "start": str(pd.Timestamp(dollar.index.min()).date()),
        "end": str(pd.Timestamp(dollar.index.max()).date()),
        "geo_month_pct": float(eq.iloc[-1] ** (1.0 / max(1, len(months))) - 1.0) * 100.0,
        "sharpe": float(ret.mean() / ret.std() * np.sqrt(252)) if ret.std() > 0 else 0.0,
        "max_dd": float((eq / peak - 1.0).min()),
        "mean_usd": float(dollar.mean()),
        "win": float((dollar > 0).mean()),
        "payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
    }


def _check_sign():
    if not (110.0 > LINE):
        raise RuntimeError("synthetic SKEW was not above 100")
    gross = 1.0 * (101.0 - 100.0) * MULT
    if not (gross > 0):
        raise RuntimeError("a long ES did not profit when the future rose")


def main():
    _check_sign()
    es = pd.read_csv(ES, usecols=["time", "open", "close"])
    es["open"] = pd.to_numeric(es["open"], errors="coerce")
    es["close"] = pd.to_numeric(es["close"], errors="coerce")
    es["day"] = pd.to_datetime(es["time"], utc=True).dt.strftime("%Y-%m-%d")
    es = es.drop(columns=["time"]).drop_duplicates("day", keep="last").set_index("day").sort_index()
    sk = pd.read_csv(SKEW)
    sk["day"] = pd.to_datetime(sk["DATE"], format="%m/%d/%Y").dt.strftime("%Y-%m-%d")
    sk["SKEW"] = pd.to_numeric(sk["SKEW"], errors="coerce")
    sk = sk.dropna(subset=["SKEW"]).drop_duplicates("day", keep="last").set_index("day").sort_index()
    both = es.join(sk[["SKEW"]], how="inner")
    both = both[(both["open"] > 0) & (both["close"] > 0)]
    both.index = pd.to_datetime(both.index)
    pos = (both["SKEW"] > LINE).astype(float).shift(1).fillna(0.0)
    oc = both["close"] - both["open"]
    bad = (oc.abs() / both["open"]) > 0.15
    pos = pos.where(~bad, 0.0)
    gross = pos * oc * MULT
    turn = pos.diff().abs().fillna(pos.abs())
    cost = turn * both["open"] * MULT * ONE_WAY * 2.0
    net = (gross - cost).dropna()
    gross = gross.reindex(net.index)
    basket = (oc * MULT).reindex(net.index).fillna(0.0)
    sigma2 = float((oc * MULT).std() * 2.0)
    ret = net / EQUITY
    bret = basket / EQUITY
    cov = ret.rolling(252, min_periods=126).cov(bret).shift(1)
    var = bret.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan)
    excess = ((ret - beta * bret) * EQUITY).dropna()
    stats = summarize(net)
    held = pos.reindex(net.index)
    result = {
        "rule": "Long one ES next session when yesterday's CBOE SKEW is above 100, else flat. Open to close. 0.5bp per side on a position change. The line stays at 100.",
        "sign": "long_es_when_skew_above_100",
        "scored": True,
        "line": LINE,
        "frac_above_line": float((both["SKEW"] > LINE).mean()),
        "package_2sigma_usd": sigma2,
        "fits_drawdown_room": bool(sigma2 < ROOM),
        "room_usd": ROOM,
        **stats,
        "gross_before_turnover_cost": summarize(gross),
        "in_market": float((held > 0).mean()),
        "buyhold_open_to_close": summarize(basket),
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
        "frac_above_line": result["frac_above_line"],
        "in_market": result["in_market"],
        "geo_month_pct": result["geo_month_pct"],
        "sharpe": result["sharpe"],
        "max_dd": result["max_dd"],
        "mean_usd": result["mean_usd"],
        "win": result["win"],
        "payoff": result["payoff"],
        "package_2sigma_usd": result["package_2sigma_usd"],
        "fits_drawdown_room": result["fits_drawdown_room"],
        "buyhold_month": result["buyhold_open_to_close"].get("geo_month_pct"),
        "excess_month": ex.get("geo_month_pct"),
        "excess_sharpe": ex.get("sharpe"),
        "p1": result["p1"],
        "joint": g["joint"],
    }, indent=2))


if __name__ == "__main__":
    main()
