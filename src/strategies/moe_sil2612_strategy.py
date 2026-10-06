"""Live strategy for the verified SIL2612 compact-MoE model.

Motivation: the checkpoints the DEMO used before (best_moe_transformer.pth, moe_sil2612.pt) are
input-insensitive and always emit the same class, and their confidence never clears the DEMO gate,
so the DEMO placed zero orders. This strategy serves models/moe_sil2612_v2.pt, which is trained by
scripts/train_moe_sil2612_v2.py with anti-collapse guards and is verified input-sensitive.

It computes its own 8 features from 1m klines (no tick permission required) and z-scores them with
the train-time statistics stored in the checkpoint, so live inputs match training exactly.
"""
import os
from typing import Any, Dict, Optional, Tuple

import numpy as np
import pandas as pd
import torch

from src.strategies.base_strategy import BaseTradingStrategy
from src.strategies.tiny_moe import SEQ, TinyMoE, build_features

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class MoESil2612Strategy(BaseTradingStrategy):
    def __init__(self, model_path: Optional[str] = None, data_dir: str = None, symbol: str = None,
                 confidence_threshold: float = 0.36, **kwargs):
        self._seq_length = int(kwargs.get("seq_length", SEQ))
        self.confidence_threshold = float(confidence_threshold)
        self._symbol = symbol
        self.device = torch.device("cpu")  # tiny model; CPU avoids GPU contention
        self.model = TinyMoE().to(self.device)
        self.mu = None
        self.sd = None
        self._loaded = False
        self._cache = (None, None)  # (last_bar_time, action/conf)

        candidates = [model_path,
                      os.path.join(_REPO_ROOT, "models", "moe_sil2612_v2.pt"),
                      os.path.join(data_dir or "", "moe_sil2612_v2.pt")]
        for c in candidates:
            if c and os.path.exists(c):
                try:
                    ck = torch.load(c, map_location="cpu", weights_only=False)
                    self.model.load_state_dict(ck["state_dict"])
                    self.mu, self.sd = ck["mu"], ck["sd"]
                    self.model.eval()
                    self._loaded = True
                    print(f"✅ MoESil2612Strategy 加载模型: {c}")
                except Exception as e:  # pragma: no cover
                    print(f"❌ MoESil2612Strategy 加载失败 {c}: {e}")
                break
        if not self._loaded:
            print("⚠️ MoESil2612Strategy: 未找到 moe_sil2612_v2.pt，将不产生信号")

    @property
    def seq_length(self) -> int:
        return self._seq_length

    @property
    def strategy_name(self) -> str:
        return "moe_sil2612"

    def prepare_features(self, row: Dict[str, Any]) -> list:
        # Not used live (features come from klines); kept for interface compatibility.
        return [0.0] * 8

    def _fetch_klines(self) -> Optional[pd.DataFrame]:
        try:
            from src import tiger1 as t1
            sym = self._symbol or t1.FUTURE_SYMBOL
            df = t1.get_kline_data([sym], "1min", count=self._seq_length + 60)
            if df is None or len(df) == 0:
                return None
            df = df.copy()
            if "time" not in df.columns:
                for alt in ("datetime", "timestamp"):
                    if alt in df.columns:
                        df["time"] = df[alt]
                        break
            if "time" not in df.columns:
                return None
            df["time"] = pd.to_datetime(df["time"], utc=True, errors="coerce")
            return df.dropna(subset=["time"]).sort_values("time").reset_index(drop=True)
        except Exception as e:
            print(f"❌ MoESil2612Strategy 取K线失败: {e}")
            return None

    def predict_action(self, current_data: Dict[str, Any],
                       historical_data: Optional[pd.DataFrame] = None) -> Tuple[int, float, Optional[float]]:
        if not self._loaded:
            return 0, 0.0, None
        df = self._fetch_klines()
        if df is None or len(df) < self._seq_length + 5:
            return 0, 0.0, None
        feats = build_features(df)[-self._seq_length:]
        if not np.isfinite(feats).all():
            feats = np.nan_to_num(feats, nan=0.0, posinf=0.0, neginf=0.0)
        xn = (feats[None] - self.mu) / self.sd
        with torch.no_grad():
            logits, _ = self.model(torch.tensor(xn, dtype=torch.float32))
            probs = torch.softmax(logits, dim=-1)[0]
        action = int(torch.argmax(probs).item())
        confidence = float(probs[action].item())
        return action, confidence, None
