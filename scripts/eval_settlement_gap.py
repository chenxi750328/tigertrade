"""Fade the close-versus-settlement gap. Sign frozen before the result.

Settlement is the clearing price. If the close is above settlement, the next
session is short; if the close is below settlement, the next session is long.
A zero gap is flat. Equal weight, gross 1, across the 15 mains whose open
interest files already contain settlement. A close-to-close move larger than
15% is not a return and not a signal. Cost is the existing one-way bps.
No cutoff on the size of the gap.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ml_panel_walkforward import COST_BPS  # noqa: E402

OI_DIR = Path.home() / "trading_data/kline/oi"
OUT = Path(__file__).resolve().parents[1] / "models/settlement_gap.json"
SYMS = list(COST_BPS)


def load_panel():
    closes, settles, opens = {}, {}, {}
    daily = Path.home() / "trading_data/kline/1d"
    for sym in SYMS:
        path = OI_DIR / f"{sym}.csv"
        if not path.exists():
            continue
        df = pd.read_csv(path)
        df["day"] = pd.to_datetime(df["time"], unit="ms", utc=True).dt.normalize()
        df = df.drop_duplicates("day").set_index("day").sort_index()
        closes[sym] = df["close"]
        settles[sym] = df["settlement"]
        bar = daily / f"{sym}.csv"
        if bar.exists():
            src = pd.read_csv(bar, usecols=["time", "open"])
            src["day"] = pd.to_datetime(src["time"], utc=True).dt.normalize()
            src = src.drop_duplicates("day").set_index("day").sort_index()
            opens[sym] = src["open"]
    close = pd.DataFrame(closes).sort_index()
    settle = pd.DataFrame(settles).reindex(close.index)
    opn = pd.DataFrame(opens).reindex(close.index)
    ret = close.pct_change(fill_method=None)
    ret = ret.where(ret.abs() <= 0.15)
    return close, settle, opn, ret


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


def weights(pos):
    gross_w = pos.abs().sum(axis=1).replace(0, np.nan)
    return pos.div(gross_w, axis=0).fillna(0.0)


def main():
    close, settle, opn, ret = load_panel()
    gap = (close - settle) / settle.replace(0, np.nan)
    gap = gap.where(ret.notna())
    signal = -np.sign(gap).replace(0, np.nan)
    cost_bps = pd.Series({s: COST_BPS.get(s, 3.0) for s in close.columns})
    # Settlement is known after the close. The position already on keeps the
    # overnight gap. The new weight is set at the next open and earns that session.
    session = (close / opn - 1.0)
    session = session.where(session.abs() <= 0.15)
    overnight = (opn / close.shift(1) - 1.0)
    overnight = overnight.where(overnight.abs() <= 0.15)
    w_old = weights(signal.shift(2))
    w = weights(signal.shift(1))
    turn = (w - w_old).abs()
    cost = (turn * cost_bps * 1e-4).sum(axis=1)
    gross = (w_old * overnight.fillna(0.0)).sum(axis=1) + (w * session.fillna(0.0)).sum(axis=1)
    tradable = session.notna().any(axis=1)
    net = (gross - cost)[tradable].dropna()
    w_unfill = weights(signal.shift(1))
    cost_u = (w_unfill.diff().abs().fillna(w_unfill.abs()) * cost_bps * 1e-4).sum(axis=1)
    net_unfillable = ((w_unfill * ret.fillna(0.0)).sum(axis=1) - cost_u).dropna()
    basket = ret.mean(axis=1).reindex(net.index)
    cov = net.rolling(252, min_periods=126).cov(basket).shift(1)
    var = basket.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var).replace([np.inf, -np.inf], np.nan)
    excess = (net - beta * basket).dropna()
    flat = gap.abs().stack().dropna()
    stats = summarize(net)
    result = {
        "rule": "15 mains. Fade the close versus settlement. The new weight starts at the next open; the overnight gap stays with the weight already on. Equal weight, gross 1. Drop |return|>15%. Per-contract one-way bps. No gap cutoff.",
        "sign": "fade_close_vs_settlement",
        "gap_abs_median": float(flat.median()) if len(flat) else None,
        "gap_zero_frac": float((flat == 0).mean()) if len(flat) else None,
        "close_to_close_if_filled_at_settlement": summarize(net_unfillable),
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
        "gap_abs_median", "gap_zero_frac", "days", "start", "end", "names",
        "geo_month_pct", "sharpe", "max_dd", "win", "payoff", "in_market",
        "corr_with_equal_weight", "excess_vs_lagged_beta", "halves", "gates")}, indent=2))


if __name__ == "__main__":
    main()
