"""Regression guard: the DEMO must never again load an input-insensitive (collapsed) model.

Root cause of the earlier 'DEMO places zero orders': best_moe_transformer.pth and moe_sil2612.pt
emit identical logits for zeros, random noise and a ramp. Constant output + a confidence gate
(action != 0 AND confidence >= threshold) means no order can ever pass.

These tests assert the model actually serving the DEMO reacts to its input and emits varied
actions, and they explicitly document that the legacy checkpoint is collapsed. They skip cleanly
when the checkpoints are absent so the suite still runs on a fresh clone.
"""
import os

import numpy as np
import pytest
import torch

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.environ.get("TRADING_DATA_DIR", os.path.expanduser("~/trading_data"))
NEW_CKPT = os.path.join(REPO, "models", "moe_sil2612_v2.pt")
LEGACY_CKPT = os.path.join(DATA_DIR, "best_moe_transformer.pth")

pytest.importorskip("torch")


def _load(path):
    from src.strategies.tiny_moe import SEQ, TinyMoE
    ck = torch.load(path, map_location="cpu", weights_only=False)
    model = TinyMoE()
    model.load_state_dict(ck["state_dict"])
    model.eval()
    return model, ck["mu"], ck["sd"], SEQ


def _logits(model, mu, sd, seq, x):
    with torch.no_grad():
        return model(torch.tensor((x[None] - mu) / sd, dtype=torch.float32))[0][0]


@pytest.mark.skipif(not os.path.exists(NEW_CKPT), reason="moe_sil2612_v2.pt 不存在")
def test_demo_checkpoint_reacts_to_input():
    """A live model must give different logits for different inputs."""
    model, mu, sd, seq = _load(NEW_CKPT)
    zeros = _logits(model, mu, sd, seq, np.zeros((seq, 8), np.float32))
    randn = _logits(model, mu, sd, seq, np.random.randn(seq, 8).astype(np.float32))
    assert float((randn - zeros).norm()) > 1e-3, "模型对输入不敏感（塌缩），DEMO 将不会下单"


@pytest.mark.skipif(not os.path.exists(NEW_CKPT), reason="moe_sil2612_v2.pt 不存在")
def test_demo_checkpoint_emits_varied_actions():
    """Over a realistic feature stream the model must not collapse to a single action."""
    model, mu, sd, seq = _load(NEW_CKPT)
    rng = np.random.default_rng(0)
    # a few hundred distinct inputs
    batch = []
    for _ in range(256):
        base = rng.normal(0, 1, size=(seq, 8)).astype(np.float32)
        batch.append((base[None] - mu) / sd)
    with torch.no_grad():
        logits = model(torch.tensor(np.concatenate(batch), dtype=torch.float32))[0]
        actions = logits.argmax(-1).numpy()
    assert len(set(actions.tolist())) >= 2, f"动作塌缩为单一类别: {set(actions.tolist())}"


@pytest.mark.skipif(not os.path.exists(LEGACY_CKPT), reason="legacy checkpoint 不存在")
def test_legacy_checkpoint_is_collapsed_documented():
    """Documents why the legacy model was retired: it ignores its input entirely."""
    from src.strategies.moe_strategy import MoETradingStrategy

    s = MoETradingStrategy()
    s.device = torch.device("cpu")
    s.model.to(s.device).eval()
    L = int(s.seq_length)
    with torch.no_grad():
        outs = []
        for x in (np.zeros((L, 46), np.float32), np.random.randn(L, 46).astype(np.float32) * 3):
            outs.append(s.model(torch.tensor(x[None], dtype=torch.float32))[0][0])
    diff = float((outs[0] - outs[1]).norm())
    # If this ever fails, the legacy model became usable and the retirement can be revisited.
    assert diff < 1e-2, f"legacy checkpoint 现在对输入有反应了 (diff={diff})，可重新评估"
