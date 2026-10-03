#!/usr/bin/env python3
"""用 SIL2612 1 分钟线训练 MoE，并在时间上靠后的一段做持仓回测。

特征只用当时及之前的价格。标签用未来 10 根的涨跌，只出现在训练集。
回测成交用下一根收盘价，避免用同一根的未来价成交。
"""
import json
import math
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn.functional as F
from torch.utils.data import DataLoader, TensorDataset

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.strategies.focal_loss import FocalLoss  # noqa: E402
from src.strategies.moe_transformer import MoETradingTransformerWithProfit  # noqa: E402

CSV = Path("/tmp/sil2612_1m_paged.csv")
OUT = Path("/tmp/moe_sil2612_result.json")
CKPT = ROOT / "models" / "moe_sil2612.pt"
SEQ = 64
HORIZON = 10
EPOCHS = 8
BATCH = 32
MULTIPLIER = 1000.0  # COMEX 微白银 SIL，1 美元价格变动 = 1000 美元
START_EQUITY = 100_000.0


GPU_MIN_FREE_MB = int(os.environ.get("GPU_MIN_FREE_MB", "4096"))


def nvidia_smi_free_mb():
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10, check=True,
        ).stdout
        return float(out.strip().splitlines()[0])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def pick_device():
    forced = os.environ.get("TRAIN_DEVICE", "").strip().lower()
    if forced in ("cpu", "cuda"):
        return torch.device(forced)
    if not torch.cuda.is_available():
        return torch.device("cpu")
    # WSL 下 torch.cuda.mem_get_info 看不到其他进程占用的显存，须以 nvidia-smi 为准
    smi_free = nvidia_smi_free_mb()
    if smi_free is None:
        print("读不到 nvidia-smi 显存，改用 CPU")
        return torch.device("cpu")
    try:
        free_mb = min(smi_free, torch.cuda.mem_get_info()[0] / 1024 ** 2)
    except RuntimeError as exc:
        print("读不到 GPU 显存，改用 CPU:", str(exc).split("\n")[0][:200])
        return torch.device("cpu")
    if free_mb < GPU_MIN_FREE_MB:
        print(f"GPU 空闲 {free_mb:.0f} MiB < {GPU_MIN_FREE_MB} MiB，改用 CPU")
        return torch.device("cpu")
    try:
        model = MoETradingTransformerWithProfit(
            input_size=8, nhead=8, num_layers=6, output_size=3, d_model=256,
            predict_profit=True, num_experts=4, top_k=2, window_size=20,
        ).cuda()
        opt = torch.optim.AdamW(model.parameters(), lr=2e-4)
        x = torch.randn(BATCH, SEQ, 8, device="cuda")
        y = torch.randint(0, 3, (BATCH,), device="cuda")
        opt.zero_grad()
        out, aux = model(x)
        logits, profit = out
        loss = F.cross_entropy(logits, y) + profit.pow(2).mean() + aux
        loss.backward()
        opt.step()
        torch.cuda.synchronize()
        del model, opt, x, y, loss
        torch.cuda.empty_cache()
        return torch.device("cuda")
    except RuntimeError as exc:
        print("GPU 放不下这一步，改用 CPU:", str(exc).split("\n")[0][:200])
        torch.cuda.empty_cache()
        return torch.device("cpu")


def load_frame():
    df = pd.read_csv(CSV, parse_dates=["time"]).sort_values("time").reset_index(drop=True)
    close = df["close"].astype(float)
    ret = close.pct_change().fillna(0.0)
    past_mean = ret.shift(1).rolling(60, min_periods=20).mean()
    past_std = ret.shift(1).rolling(60, min_periods=20).std().replace(0, np.nan)
    z = ((ret - past_mean) / past_std).replace([np.inf, -np.inf], 0).fillna(0.0)
    vol = df["volume"].astype(float).clip(lower=0)
    logv = np.log1p(vol)
    hour = df["time"].dt.hour + df["time"].dt.minute / 60.0
    feats = np.column_stack([
        ret.to_numpy(),
        ((df["high"] - df["low"]) / close).replace([np.inf, -np.inf], 0).fillna(0).to_numpy(),
        ((close - df["open"]) / close).replace([np.inf, -np.inf], 0).fillna(0).to_numpy(),
        logv.diff().fillna(0).to_numpy(),
        np.sin(2 * math.pi * hour / 24.0),
        np.cos(2 * math.pi * hour / 24.0),
        z.to_numpy(),
        ret.shift(1).rolling(60, min_periods=20).std().fillna(0).to_numpy(),
    ]).astype(np.float32)
    future = (close.shift(-HORIZON) / close - 1.0).to_numpy()
    return df, feats, future, close.to_numpy()


def windows(feats, future, close):
    xs, ys, ps, idxs = [], [], [], []
    n = len(feats)
    for i in range(SEQ - 1, n - HORIZON - 1):
        xs.append(feats[i - SEQ + 1:i + 1])
        ps.append(future[i])
        idxs.append(i)
    xs = np.stack(xs)
    ps = np.asarray(ps, dtype=np.float32)
    idxs = np.asarray(idxs)
    return xs, ps, idxs, close


def split_time(n):
    n_train = int(n * 0.70)
    n_val = int(n * 0.15)
    return slice(0, n_train), slice(n_train, n_train + n_val), slice(n_train + n_val, n)


def label_from_train(profit, train_slice):
    lo, hi = np.quantile(profit[train_slice], [0.30, 0.70])
    y = np.zeros(len(profit), dtype=np.int64)
    y[profit >= hi] = 1
    y[profit <= lo] = 2
    return y, float(lo), float(hi)


def train(device, x, y, p, train_slice, val_slice):
    mu = x[train_slice].mean(axis=(0, 1), keepdims=True)
    sd = x[train_slice].std(axis=(0, 1), keepdims=True)
    sd = np.where(sd < 1e-6, 1.0, sd)
    x = (x - mu) / sd
    counts = np.bincount(y[train_slice], minlength=3).astype(np.float32)
    weights = counts.sum() / np.maximum(counts, 1.0)
    weights = weights / weights.mean()
    model = MoETradingTransformerWithProfit(
        input_size=8, nhead=8, num_layers=6, output_size=3, d_model=256,
        predict_profit=True, num_experts=4, top_k=2, window_size=20,
    ).to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=2e-4, weight_decay=1e-3)
    crit = FocalLoss(alpha=torch.tensor(weights, device=device), gamma=2.0)
    tr = DataLoader(TensorDataset(
        torch.tensor(x[train_slice]), torch.tensor(y[train_slice]), torch.tensor(p[train_slice]),
    ), batch_size=BATCH, shuffle=True)
    va = DataLoader(TensorDataset(
        torch.tensor(x[val_slice]), torch.tensor(y[val_slice]), torch.tensor(p[val_slice]),
    ), batch_size=BATCH)
    best = None
    best_acc = -1.0
    for epoch in range(EPOCHS):
        model.train()
        for bx, by, bp in tr:
            bx, by, bp = bx.to(device), by.to(device), bp.to(device)
            opt.zero_grad()
            out, aux = model(bx)
            logits, profit = out
            loss = crit(logits, by) + F.mse_loss(profit.squeeze(-1), bp) + 0.01 * aux
            loss.backward()
            opt.step()
        model.eval()
        correct = total = 0
        with torch.no_grad():
            for bx, by, bp in va:
                bx, by = bx.to(device), by.to(device)
                out, _ = model(bx)
                pred = out[0].argmax(-1)
                correct += (pred == by).sum().item()
                total += by.numel()
        acc = correct / max(total, 1)
        print(f"epoch {epoch+1}/{EPOCHS} val_acc {acc:.3f}", flush=True)
        if acc > best_acc:
            best_acc = acc
            best = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
    model.load_state_dict(best)
    return model, mu, sd, best_acc


def backtest(model, device, x, close, idxs, test_slice, mu, sd):
    model.eval()
    xt = torch.tensor((x[test_slice] - mu) / sd, dtype=torch.float32)
    preds = []
    with torch.no_grad():
        for i in range(0, len(xt), BATCH):
            out, _ = model(xt[i:i + BATCH].to(device))
            preds.append(out[0].argmax(-1).cpu().numpy())
    pred = np.concatenate(preds)
    test_idx = idxs[test_slice]
    equity = START_EQUITY
    peak = equity
    max_dd = 0.0
    trades = []
    pos = 0
    entry = 0.0
    entry_i = -1
    curve = []
    for k, i in enumerate(test_idx):
        fill_i = i + 1
        if fill_i >= len(close):
            break
        px = float(close[fill_i])
        sig = int(pred[k])
        if pos == 0 and sig in (1, 2):
            pos = 1 if sig == 1 else -1
            entry = px
            entry_i = fill_i
        elif pos != 0 and (sig == (2 if pos > 0 else 1) or fill_i - entry_i >= HORIZON):
            pnl = pos * (px - entry) * MULTIPLIER
            equity += pnl
            trades.append(pnl)
            pos = 0
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak - equity) / peak if peak else 0.0)
        curve.append(equity)
    if pos != 0:
        px = float(close[test_idx[-1]])
        pnl = pos * (px - entry) * MULTIPLIER
        equity += pnl
        trades.append(pnl)
    pnls = np.asarray(trades, dtype=np.float64)
    wins = pnls[pnls > 0]
    losses = pnls[pnls < 0]
    win_rate = float((pnls > 0).mean()) if len(pnls) else 0.0
    payoff = float(wins.mean() / abs(losses.mean())) if len(wins) and len(losses) else 0.0
    ret = (equity - START_EQUITY) / START_EQUITY
    if len(curve) > 2:
        rets = np.diff(curve) / np.asarray(curve[:-1])
        sharpe = float(rets.mean() / rets.std() * math.sqrt(252 * 23 * 60)) if rets.std() > 0 else 0.0
    else:
        sharpe = 0.0
    return {
        "trades": int(len(pnls)),
        "win_rate": win_rate,
        "return_pct": ret * 100.0,
        "end_equity": equity,
        "max_drawdown": max_dd,
        "payoff": payoff,
        "sharpe_annualized_from_minute_equity": sharpe,
        "test_bars": int(len(test_idx)),
    }


def main():
    device = pick_device()
    print("device", device, flush=True)
    df, feats, future, close = load_frame()
    x, profit, idxs, close = windows(feats, future, close)
    tr, va, te = split_time(len(x))
    y, lo, hi = label_from_train(profit, tr)
    print(f"windows {len(x)} train {tr.stop} val {va.stop - va.start} test {len(x) - te.start}", flush=True)
    print(f"label thresholds short<={lo:.6f} long>={hi:.6f}", flush=True)
    try:
        model, mu, sd, val_acc = train(device, x, y, profit, tr, va)
    except RuntimeError as exc:
        if device.type != "cuda":
            raise
        print("GPU 训练中途出错，改用 CPU 重训:", str(exc).split("\n")[0][:200], flush=True)
        torch.cuda.empty_cache()
        device = torch.device("cpu")
        model, mu, sd, val_acc = train(device, x, y, profit, tr, va)
    stats = backtest(model, device, x, close, idxs, te, mu, sd)
    CKPT.parent.mkdir(parents=True, exist_ok=True)
    torch.save({"state_dict": model.state_dict(), "mu": mu, "sd": sd}, CKPT)
    result = {
        "device": str(device),
        "symbol": os.getenv("TRADING_SYMBOL", "SIL.COMEX.202612"),
        "rows": int(len(df)),
        "time_start": str(df["time"].iloc[0]),
        "time_end": str(df["time"].iloc[-1]),
        "epochs": EPOCHS,
        "val_acc": val_acc,
        "holdout": stats,
        "note": "回测区间是这两周数据的最后约 15%，不是一整月的老虎后台净值。",
    }
    OUT.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2), flush=True)


if __name__ == "__main__":
    main()
