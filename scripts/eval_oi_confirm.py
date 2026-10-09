"""Open-interest confirmation. Sign frozen before the history was scored.

If today's open interest is above yesterday's, the next session takes the sign
of today's close-to-close return. If open interest fell or did not change, the
name is flat. Equal weight, gross 1. The 15 mains. A close-to-close move larger
than 15% is dropped as a roll gap. Cost is the existing one-way bps on the
weight change. No cutoff on the size of the open-interest change.
"""
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

from ml_panel_walkforward import COST_BPS

ROOT = Path(__file__).resolve().parents[1]
OI_DIR = Path.home() / "trading_data/kline/oi"
OUT = ROOT / "models/oi_confirm.json"
SYMS = list(COST_BPS)
BEGIN = "2011-01-01"


def fetch_one(qc, sym):
    from tigeropen.common.consts import BarPeriod
    first = qc.get_future_bars([sym], period=BarPeriod.DAY, begin_time=BEGIN, limit=1000)
    if first is None or len(first) == 0:
        return None
    keep = [c for c in ("time", "close", "settlement", "volume", "open_interest") if c in first.columns]
    return first[keep].sort_values("time")


def ensure_files():
    OI_DIR.mkdir(parents=True, exist_ok=True)
    missing = [s for s in SYMS if not (OI_DIR / f"{s}.csv").exists()]
    if not missing:
        return
    from tigeropen.quote.quote_client import QuoteClient
    from tigeropen.tiger_open_config import TigerOpenClientConfig
    qc = QuoteClient(TigerOpenClientConfig(props_path=str(ROOT / "openapicfg_dem")))
    for sym in missing:
        try:
            df = fetch_one(qc, sym)
        except Exception as e:
            print(f"{sym} ERR {str(e)[:120]}", flush=True)
            continue
        if df is None or len(df) == 0 or "open_interest" not in df.columns:
            print(f"{sym} empty", flush=True)
            continue
        df.to_csv(OI_DIR / f"{sym}.csv", index=False)
        print(f"{sym} rows={len(df)}", flush=True)
        time.sleep(0.4)


def load_panel():
    closes, ois = {}, {}
    for sym in SYMS:
        path = OI_DIR / f"{sym}.csv"
        if not path.exists():
            continue
        df = pd.read_csv(path)
        df["day"] = pd.to_datetime(df["time"], unit="ms", utc=True).dt.normalize()
        df = df.drop_duplicates("day").set_index("day").sort_index()
        closes[sym] = df["close"]
        ois[sym] = df["open_interest"]
    close = pd.DataFrame(closes).sort_index()
    oi = pd.DataFrame(ois).reindex(close.index)
    ret = close.pct_change(fill_method=None)
    ret = ret.where(ret.abs() <= 0.15)
    return ret, oi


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
    ensure_files()
    ret, oi = load_panel()
    confirmed = np.sign(ret).where(oi.diff() > 0)
    pos = confirmed.shift(1)
    gross_w = pos.abs().sum(axis=1).replace(0, np.nan)
    w = pos.div(gross_w, axis=0).fillna(0.0)
    cost_bps = pd.Series({s: COST_BPS.get(s, 3.0) for s in w.columns})
    turn = w.diff().abs().fillna(w.abs())
    cost = (turn * cost_bps * 1e-4).sum(axis=1)
    net = ((w * ret.fillna(0.0)).sum(axis=1) - cost).dropna()
    net = net[net.index >= "2011-01-01"]
    basket = ret.mean(axis=1).reindex(net.index)
    cov = net.rolling(252, min_periods=126).cov(basket).shift(1)
    var = basket.rolling(252, min_periods=126).var().shift(1)
    beta = (cov / var).replace([np.inf, -np.inf], np.nan)
    excess = (net - beta * basket).dropna()
    stats = summarize(net)
    result = {
        "rule": "15 mains. If open interest rose today, hold the sign of today's close-to-close return for the next session; otherwise flat. Equal weight, gross 1. Drop |return|>15%. Per-contract one-way bps.",
        "sign": "follow_when_oi_up",
        **stats,
        "in_market": float((w.reindex(net.index).abs().sum(axis=1) > 0).mean()),
        "names": int(ret.shape[1]),
        "corr_with_equal_weight": float(net.corr(basket)),
        "equal_weight": summarize(basket.dropna()),
        "excess_vs_lagged_beta": summarize(excess),
        "halves": {
            "through_2017": summarize(net[net.index < "2018-01-01"]),
            "from_2018": summarize(net[net.index >= "2018-01-01"]),
        },
        "gates": {},
    }
    g = result["gates"]
    g["month_gt_1_5"] = result["geo_month_pct"] > 1.5
    g["month_gt_5"] = result["geo_month_pct"] > 5
    g["sharpe_gt_2"] = result["sharpe"] > 2
    g["dd_lt_10"] = result["max_dd"] > -0.10
    g["win_gt_60"] = result["win"] > 0.60
    g["payoff_gt_2"] = result["payoff"] > 2
    g["joint"] = all(g[k] for k in ("month_gt_5", "sharpe_gt_2", "dd_lt_10", "win_gt_60", "payoff_gt_2"))
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: result[k] for k in (
        "days", "start", "end", "names", "geo_month_pct", "sharpe", "max_dd", "win",
        "payoff", "in_market", "corr_with_equal_weight", "excess_vs_lagged_beta", "halves", "gates")}, indent=2))


if __name__ == "__main__":
    main()
