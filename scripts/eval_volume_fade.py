"""Fade a high-volume day. Sign frozen before the result.

Today's volume is compared with the previous 20 sessions' median, not including
today. If volume is above that median, the next session takes the opposite of
today's close-to-close return. Otherwise the name is flat. Equal weight, gross
1, 15 mains. A move larger than 15% is dropped. Cost is the existing one-way
bps. The 20-session window is not searched.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ml_panel_walkforward import COST_BPS  # noqa: E402

OI_DIR = Path.home() / "trading_data/kline/oi"
OUT = Path(__file__).resolve().parents[1] / "models/volume_fade.json"
SYMS = list(COST_BPS)


def load_panel():
    closes, vols = {}, {}
    for sym in SYMS:
        path = OI_DIR / f"{sym}.csv"
        if not path.exists():
            continue
        df = pd.read_csv(path)
        df["day"] = pd.to_datetime(df["time"], unit="ms", utc=True).dt.normalize()
        df = df.drop_duplicates("day").set_index("day").sort_index()
        closes[sym] = df["close"]
        vols[sym] = df["volume"]
    close = pd.DataFrame(closes).sort_index()
    vol = pd.DataFrame(vols).reindex(close.index)
    ret = close.pct_change(fill_method=None)
    ret = ret.where(ret.abs() <= 0.15)
    return ret, vol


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
    ret, vol = load_panel()
    baseline = vol.rolling(20, min_periods=10).median().shift(1)
    high = vol > baseline
    signal = (-np.sign(ret)).where(high)
    signal = signal.where(ret.notna())
    pos = signal.shift(1)
    gross_w = pos.abs().sum(axis=1).replace(0, np.nan)
    w = pos.div(gross_w, axis=0).fillna(0.0)
    cost_bps = pd.Series({s: COST_BPS.get(s, 3.0) for s in w.columns})
    turn = w.diff().abs().fillna(w.abs())
    cost = (turn * cost_bps * 1e-4).sum(axis=1)
    net = ((w * ret.fillna(0.0)).sum(axis=1) - cost).dropna()
    basket = ret.mean(axis=1).reindex(net.index)
    cov = net.rolling(252, min_periods=126).cov(basket).shift(1)
    var = basket.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var).replace([np.inf, -np.inf], np.nan)
    excess = (net - beta * basket).dropna()
    stats = summarize(net)
    result = {
        "rule": "15 mains. If today's volume is above the prior 20-session median, take the opposite of today's return next session; else flat. Equal weight, gross 1. Drop |return|>15%. Per-contract one-way bps.",
        "sign": "fade_high_volume",
        **stats,
        "in_market": float((w.reindex(net.index).abs().sum(axis=1) > 0).mean()),
        "names": int(ret.shape[1]),
        "corr_with_equal_weight": float(net.corr(basket)),
        "excess_vs_lagged_beta": summarize(excess),
        "halves": {
            "through_2024": summarize(net[net.index < "2024-07-01"]),
            "from_2024_07": summarize(net[net.index >= "2024-07-01"]),
        },
        "gates": {},
    }
    g = result["gates"]
    g["month_gt_5"] = result["geo_month_pct"] > 5
    g["sharpe_gt_2"] = result["sharpe"] > 2
    g["dd_lt_10"] = result["max_dd"] > -0.10
    g["win_gt_60"] = result["win"] > 0.60
    g["payoff_gt_2"] = result["payoff"] > 2
    g["joint"] = all(g.values())
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: result[k] for k in (
        "days", "start", "end", "names", "geo_month_pct", "sharpe", "max_dd",
        "win", "payoff", "in_market", "corr_with_equal_weight",
        "excess_vs_lagged_beta", "halves", "gates")}, indent=2))


if __name__ == "__main__":
    main()
