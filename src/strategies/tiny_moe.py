"""Shared compact MoE model + feature builder for the SIL2612 strategy.

Kept in one place so the trainer and the live strategy can never drift: the checkpoint saved by
scripts/train_moe_sil2612_v2.py is loaded here with the exact same architecture and the same
z-scored feature layout.
"""
import math

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

SEQ = 64
HORIZON = 10
MULTIPLIER = 1000.0


def build_features(df):
    """Eight live-computable features from 1m OHLCV (no tick data needed, so it works even
    though this account has no futures tick permission)."""
    close = df["close"].astype(float)
    ret = close.pct_change().fillna(0.0)
    pm = ret.shift(1).rolling(60, min_periods=20).mean()
    ps = ret.shift(1).rolling(60, min_periods=20).std().replace(0, np.nan)
    z = ((ret - pm) / ps).replace([np.inf, -np.inf], np.nan).fillna(0.0)
    logv = np.log1p(df["volume"].astype(float).clip(lower=0))
    hour = df["time"].dt.hour + df["time"].dt.minute / 60.0
    rng = ((df["high"] - df["low"]) / close).replace([np.inf, -np.inf], np.nan).fillna(0.0)
    body = ((close - df["open"]) / close).replace([np.inf, -np.inf], np.nan).fillna(0.0)
    return np.column_stack([
        ret.to_numpy(), rng.to_numpy(), body.to_numpy(), logv.diff().fillna(0).to_numpy(),
        np.sin(2 * math.pi * hour / 24.0), np.cos(2 * math.pi * hour / 24.0),
        z.to_numpy(), ret.shift(1).rolling(60, min_periods=20).std().fillna(0).to_numpy(),
    ]).astype(np.float32)


class Gate(nn.Module):
    def __init__(self, d, n_exp=4):
        super().__init__()
        self.experts = nn.ModuleList([nn.Sequential(nn.Linear(d, d * 2), nn.GELU(),
                                                    nn.Linear(d * 2, d)) for _ in range(n_exp)])
        self.gate = nn.Linear(d, n_exp)
        self.norm = nn.LayerNorm(d)

    def forward(self, x):
        g = F.softmax(self.gate(x.mean(1)), -1)
        B = x.shape[0]
        outs = torch.stack([e(x) for e in self.experts], 0)
        y = (outs * g.t().view(g.shape[1], B, 1, 1)).sum(0)
        return self.norm(x + y), (g ** 2).sum(-1).mean()


class TinyMoE(nn.Module):
    def __init__(self, input_size=8, d=64, layers=2, n_exp=4, out=3):
        super().__init__()
        self.in_norm = nn.LayerNorm(input_size)
        self.proj = nn.Linear(input_size, d)
        self.layers = nn.ModuleList([Gate(d, n_exp) for _ in range(layers)])
        self.head = nn.Sequential(nn.LayerNorm(d), nn.Linear(d, d), nn.GELU(), nn.Linear(d, out))

    def forward(self, x):
        x = self.proj(self.in_norm(x))
        aux = 0.0
        for l in self.layers:
            x, a = l(x)
            aux = aux + a
        return self.head(x[:, -1, :]), aux
