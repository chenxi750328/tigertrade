#!/usr/bin/env python3
"""Backtest the already-trained SIL2612 MoE checkpoint without retraining.

The training script (train_moe_sil2612.py) both trains and backtests, but retraining on CPU takes
hours and the /tmp result was volatile. This loads models/moe_sil2612.pt (state_dict + mu + sd) and
runs only the holdout backtest, then also reports an always-long control so we can tell whether the
return is skill or just the metal's drift.
"""
import json
import os
import sys
from pathlib import Path

import numpy as np
import torch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import train_moe_sil2612 as T  # noqa: E402
from src.strategies.moe_transformer import MoETradingTransformerWithProfit  # noqa: E402


def always_long_control(close, test_idx, multiplier=T.MULTIPLIER):
    equity = T.START_EQUITY
    entry = float(close[test_idx[0] + 1])
    px = float(close[test_idx[-1] + 1]) if test_idx[-1] + 1 < len(close) else float(close[-1])
    equity += (px - entry) * multiplier
    return {"return_pct": (equity - T.START_EQUITY) / T.START_EQUITY * 100.0,
            "entry": entry, "exit": px}


def main():
    csv = os.environ.get("SIL_CSV", "/tmp/sil2612_1m_paged.csv")
    ckpt = os.environ.get("SIL_CKPT", str(ROOT / "models" / "moe_sil2612.pt"))
    if not os.path.exists(csv):
        print(f"missing data {csv}")
        return 1
    if not os.path.exists(ckpt):
        print(f"missing checkpoint {ckpt}")
        return 1
    T.CSV = Path(csv)
    df, feats, future, close = T.load_frame()
    x, profit, idxs, close = T.windows(feats, future, close)
    tr, va, te = T.split_time(len(x))
    print(f"windows {len(x)} train {tr.stop} test {len(x) - te.start} "
          f"{df['time'].iloc[0]}..{df['time'].iloc[-1]}", flush=True)

    ck = torch.load(ckpt, map_location="cpu", weights_only=False)
    model = MoETradingTransformerWithProfit(
        input_size=8, nhead=8, num_layers=6, output_size=3, d_model=256,
        predict_profit=True, num_experts=4, top_k=2, window_size=20,
    )
    model.load_state_dict(ck["state_dict"])
    model.eval()

    stats = T.backtest(model, torch.device("cpu"), x, close, idxs, te, ck["mu"], ck["sd"])
    ctrl = always_long_control(close, idxs[te])
    out = {"symbol": os.getenv("TRADING_SYMBOL", "SIL.COMEX.202612"),
           "test_window": [str(df["time"].iloc[idxs[te][0]]), str(df["time"].iloc[idxs[te][-1]])],
           "holdout": stats, "always_long_control": ctrl,
           "note": "holdout is the last 15% of the 1m sample (a few days), not a Tiger-backend month"}
    print(json.dumps(out, indent=2), flush=True)
    outp = os.environ.get("SIL_OUT", str(ROOT / "results" / "moe_sil2612_backtest.json"))
    os.makedirs(os.path.dirname(outp), exist_ok=True)
    Path(outp).write_text(json.dumps(out, indent=2), encoding="utf-8")
    print("wrote", outp, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
