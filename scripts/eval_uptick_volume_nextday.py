"""Next-day follow of intraday uptick volume. Sign frozen before the result.

On each COMEX/CBOT session, volume on 1-minute bars that close above their
open is buy volume, and volume on bars that close below is sell volume.
The next session takes that sign. GC and ZN only, because those are the
1-minute files on disk. Equal weight, gross 1. A daily move above 15% is
dropped. Cost is the existing one-way bps. This is not a 30-minute flip
and not a clock window.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ml_panel_walkforward import COST_BPS, load_rolls  # noqa: E402
from tf_edge_scaling import load_ohlc  # noqa: E402

PARTS = Path.home() / "trading_data/kline/1m/parts"
DATA = Path.home() / "trading_data/kline/1d"
OUT = Path(__file__).resolve().parents[1] / "models/uptick_volume_nextday.json"
NAMES = {"GCmain": "GC", "ZNmain": "ZN"}


def session_day(ts):
    """Bars after 21:00 UTC belong to the next session close."""
    day = ts.dt.normalize()
    late = (ts.dt.hour > 21) | ((ts.dt.hour == 21) & (ts.dt.minute > 0))
    return day + pd.to_timedelta(late.astype(int), unit="D")


def imbalance(prefix):
    rows = []
    for path in sorted(PARTS.glob(f"{prefix}_*.csv")):
        df = pd.read_csv(path, usecols=["time", "open", "close", "volume"])
        ts = pd.to_datetime(df["time"], utc=True)
        vol = df["volume"].astype(float)
        up = df["close"] > df["open"]
        down = df["close"] < df["open"]
        grouped = pd.DataFrame({
            "day": session_day(ts),
            "buy": vol.where(up, 0.0),
            "sell": vol.where(down, 0.0),
        }).groupby("day").sum()
        rows.append(grouped)
    total = pd.concat(rows).groupby(level=0).sum()
    denom = total["buy"] + total["sell"]
    return ((total["buy"] - total["sell"]) / denom.where(denom > 0)).dropna()


def daily_return(sym):
    df = load_ohlc(str(DATA / f"{sym}.csv"), load_rolls(str(DATA / "rolls"), sym))
    df = df.copy()
    df["day"] = df.index.tz_convert("UTC").normalize()
    close = df.drop_duplicates("day").set_index("day").sort_index()["close"].astype(float)
    ret = close.pct_change(fill_method=None)
    return ret.where(ret.abs() <= 0.15)


def summarize(net):
    net = net.dropna()
    if len(net) < 2:
        return {"days": int(len(net))}
    eq = (1.0 + net).cumprod()
    peak = eq.cummax()
    months = net.resample("ME").sum()
    up, down = net[net > 0], net[net < 0]
    return {
        "days": int(len(net)),
        "start": str(net.index.min().date()),
        "end": str(net.index.max().date()),
        "geo_month_pct": float(eq.iloc[-1] ** (1.0 / max(1, len(months))) - 1.0) * 100.0,
        "sharpe": float(net.mean() / net.std() * np.sqrt(252)) if net.std() > 0 else 0.0,
        "max_dd": float((eq / peak - 1.0).min()),
        "win": float((net > 0).mean()),
        "payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
    }


def main():
    signals = {}
    returns = {}
    for sym, short in NAMES.items():
        signals[short] = np.sign(imbalance(sym)).replace(0, np.nan)
        returns[short] = daily_return(sym)
    sig = pd.DataFrame(signals).sort_index()
    ret = pd.DataFrame(returns).sort_index()
    pos = sig.shift(1).reindex(ret.index)
    gross_w = pos.abs().sum(axis=1).replace(0, np.nan)
    w = pos.div(gross_w, axis=0).fillna(0.0)
    cost_bps = pd.Series({"GC": COST_BPS["GCmain"], "ZN": COST_BPS["ZNmain"]})
    turn = w.diff().abs().fillna(w.abs())
    cost = (turn * cost_bps * 1e-4).sum(axis=1)
    net = ((w * ret.fillna(0.0)).sum(axis=1) - cost).dropna()
    net = net[net.index >= "2020-07-01"]
    basket = ret.mean(axis=1).reindex(net.index)
    cov = net.rolling(252, min_periods=126).cov(basket).shift(1)
    var = basket.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var).replace([np.inf, -np.inf], np.nan)
    excess = (net - beta * basket).dropna()
    stats = summarize(net)
    result = {
        "rule": "GC and ZN. Sign of the session's 1-minute up-bar volume minus down-bar volume. That sign earns the next session close-to-close. Equal weight, gross 1. Drop |move|>15%. Per-contract one-way bps. Bars after 21:00 UTC belong to the next session.",
        "sign": "follow_uptick_volume",
        **stats,
        "in_market": float((w.reindex(net.index).abs().sum(axis=1) > 0).mean()),
        "corr_with_equal_weight": float(net.corr(basket)),
        "excess_vs_lagged_beta": summarize(excess),
        "gates": {},
    }
    g = result["gates"]
    g["month_gt_5"] = stats.get("geo_month_pct", 0) > 5
    g["sharpe_gt_2"] = stats.get("sharpe", 0) > 2
    g["dd_lt_10"] = stats.get("max_dd", -1) > -0.10
    g["win_gt_60"] = stats.get("win", 0) > 0.60
    g["payoff_gt_2"] = stats.get("payoff", 0) > 2
    g["joint"] = all(g.values())
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: result[k] for k in (
        "days", "start", "end", "geo_month_pct", "sharpe", "max_dd", "win",
        "payoff", "in_market", "corr_with_equal_weight", "excess_vs_lagged_beta",
        "gates")}, indent=2))


if __name__ == "__main__":
    main()
