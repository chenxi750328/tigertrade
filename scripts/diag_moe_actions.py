#!/usr/bin/env python3
"""Diagnose whether the MoE checkpoint that DEMO actually loads produces tradable actions.

The DEMO gates orders on action != 0 AND confidence >= 0.55 (src/tiger1.py moe branch). A
checkpoint whose softmax is near-uniform and whose argmax never clears the threshold will produce
zero orders -- which is exactly the observed '0 Tiger fills'. This prints the action/confidence
distribution so that is verifiable rather than inferred.
"""
import collections
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import torch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DATA = os.environ.get("SIL_CSV", str(ROOT.parent / "trading_data" / "kline" / "sil2612_1m.csv"))
CKPT = os.environ.get("SIL_CKPT", str(ROOT.parent / "trading_data" / "best_moe_transformer.pth"))


def main():
    from src.strategies.moe_strategy import MoETradingStrategy
    ck = torch.load(CKPT, map_location="cpu", weights_only=False)
    if isinstance(ck, dict):
        print(f"ckpt seq_length={ck.get('seq_length')} val_acc={ck.get('val_acc')} "
              f"epoch={ck.get('epoch')} ver={ck.get('algorithm_version')}", flush=True)

    s = MoETradingStrategy()
    s.device = torch.device("cpu")
    s.model.to(s.device).eval()
    L = int(s.seq_length)
    df = pd.read_csv(DATA, parse_dates=["time"]).sort_values("time").reset_index(drop=True)
    df = df.rename(columns={"time": "timestamp"})
    df["price_current"] = df["close"]
    tail = df.tail(2500).reset_index(drop=True)
    print(f"rows={len(tail)} seq={L}", flush=True)

    feats = []
    for i in range(len(tail)):
        feats.append(s.prepare_features(tail.iloc[i].to_dict()))
    feats = np.asarray(feats, dtype=np.float32)
    print("feat dim", feats.shape, flush=True)

    X = [feats[i - L + 1:i + 1] for i in range(L - 1, len(feats), 20)]
    X = np.stack(X)
    print("windows", X.shape, flush=True)

    cnt = collections.Counter()
    confs = []
    with torch.no_grad():
        for i in range(0, len(X), 16):
            b = torch.tensor(X[i:i + 16], dtype=torch.float32)
            out, _ = s.model(b)
            logits = out[0]
            pr = torch.softmax(logits, -1)
            cnt.update(pr.argmax(-1).numpy().tolist())
            confs.extend(pr.max(-1).values.numpy().tolist())
    thr = 0.55
    print(f"action dist {dict(cnt)}", flush=True)
    print(f"conf min={min(confs):.3f} mean={np.mean(confs):.3f} max={max(confs):.3f}", flush=True)
    print(f"windows clearing action!=0 AND conf>={thr}: "
          f"{sum(1 for c in confs if c >= thr)}/{len(confs)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
