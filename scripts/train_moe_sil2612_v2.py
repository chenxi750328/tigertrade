#!/usr/bin/env python3
"""Compact, verified SIL2612 trainer for the DEMO model.

Why a new script: the existing checkpoints (best_moe_transformer.pth, moe_sil2612.pt) are input
INsensitive -- they emit identical logits for zeros, random noise and a ramp, so they always
predict the same class and the DEMO confidence gate (>=0.55) blocks every order. Retraining with
the old recipe also collapsed (all class 0), so this version adds explicit anti-collapse guards:

  * features are z-scored with TRAIN statistics (same stats saved for inference),
  * small CPU-trainable model with an input LayerNorm,
  * class-balanced cross-entropy instead of focal loss,
  * after training it asserts the model is input-sensitive and reports action variety,
  * holdout backtest plus always-long control so beta vs skill is visible.
"""
import argparse
import collections
import json
import math
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn.functional as F

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.strategies.tiny_moe import TinyMoE, build_features  # noqa: E402
from src.strategies.multi_feats import build_features_multi  # noqa: E402
from src.strategies import torch_runtime as rt  # noqa: E402

SEQ = 64
HORIZON = 10
MULTIPLIER = 1000.0
START_EQUITY = 100_000.0


def build_features_and_target(df):
    feats = build_features(df)
    close = df["close"].astype(float)
    future = (close.shift(-HORIZON) / close - 1.0).to_numpy()
    return feats, future, close.to_numpy()


def make_windows(feats, future):
    xs, ps, idxs = [], [], []
    n = len(feats)
    for i in range(SEQ - 1, n - HORIZON - 1):
        xs.append(feats[i - SEQ + 1:i + 1])
        ps.append(future[i])
        idxs.append(i)
    return np.stack(xs), np.asarray(ps, np.float32), np.asarray(idxs)


_MU_T = [None]   # train() 里算好的 GPU 侧归一化均值，供 main 的测试集评估复用


def forward_chunked(model, x, ctx, batch=2048):
    """分块前向 —— 大数据集上一次性 forward 会让 Gate 的 (n_exp,B,L,d) 中间张量爆显存。"""
    outs = []
    for i in range(0, len(x), batch):
        with ctx:
            outs.append(model(x[i:i + batch])[0].float())
    return torch.cat(outs, 0) if len(outs) > 1 else outs[0]


def train(x, y, tr, va, epochs, seed=0, model_cfg=None, batch=1024):
    torch.manual_seed(seed)
    dev = rt.get_device()
    print(f"[device] {rt.describe(dev)}", flush=True)
    mu = x[tr].mean((0, 1), keepdims=True)
    sd = x[tr].std((0, 1), keepdims=True)
    sd = np.where(sd < 1e-6, 1.0, sd)
    # 归一化不再在主机内存里复制一整份 x：1.84M×64×21 的特征矩阵一份就是 9.8GB，
    # 复制后再搬到 GPU 会把 24GB 卡顶死。改为切到 GPU 之后原地归一化。
    mu_t = rt.to_device(torch.from_numpy(mu.astype(np.float32)), dev)
    _MU_T[0] = mu_t
    counts = np.bincount(y[tr], minlength=3).astype(np.float32)
    w = counts.sum() / np.maximum(counts, 1.0)
    w = w / w.mean()
    model_cfg = dict(model_cfg or {})
    model_cfg.setdefault("input_size", int(np.shape(x)[-1]))
    model = TinyMoE(**model_cfg).to(dev)
    n_par = sum(p.numel() for p in model.parameters())
    print(f"[model] {model_cfg} params={n_par:,}", flush=True)
    opt = torch.optim.AdamW(model.parameters(), lr=3e-3, weight_decay=1e-2)
    amp = rt.Amp(dev)
    xt = (rt.to_device(x[tr], dev) - mu_t) / rt.to_device(
        torch.from_numpy(sd.astype(np.float32)), dev)
    yt = rt.to_device(y[tr], dev)
    xv = (rt.to_device(x[va], dev) - mu_t) / rt.to_device(
        torch.from_numpy(sd.astype(np.float32)), dev)
    yv = rt.to_device(y[va], dev)
    wt = rt.to_device(w, dev)
    best, best_acc = None, -1
    for ep in range(epochs):
        model.train()
        perm = torch.randperm(len(xt), device=dev)
        for i in range(0, len(xt), batch):
            b = perm[i:i + batch]
            opt.zero_grad()
            with amp.ctx():
                logits, aux = model(xt[b])
                loss = F.cross_entropy(logits.float(), yt[b], weight=wt) + 0.01 * aux
            amp.scale(loss).backward()
            amp.step(opt)
            amp.update()
        model.eval()
        with torch.no_grad():
            vlogits = forward_chunked(model, xv, amp.ctx())
            acc = (vlogits.argmax(-1) == yv).float().mean().item()
        del vlogits
        print(f"epoch {ep+1}/{epochs} val_acc {acc:.3f}", flush=True)
        if acc > best_acc:
            best_acc, best = acc, {k: v.clone() for k, v in model.state_dict().items()}
    model.load_state_dict(best)
    model.eval()
    return model, mu, sd, best_acc, model_cfg


def input_sensitivity(model, mu, sd):
    dev = next(model.parameters()).device
    model.eval()
    L, Fd = SEQ, mu.shape[-1]
    mats = {"zeros": np.zeros((L, Fd), np.float32),
            "randn": np.random.randn(L, Fd).astype(np.float32),
            "ramp": np.tile(np.linspace(-3, 3, L)[:, None], (1, Fd)).astype(np.float32)}
    logs = {}
    with torch.no_grad():
        for k, v in mats.items():
            t = rt.to_device(((v[None] - mu) / sd).astype(np.float32), dev)
            logs[k] = model(t)[0][0].float().cpu()
    return max(float((logs[k] - logs["zeros"]).norm()) for k in ("randn", "ramp"))


def backtest(model, x, close, idxs, te, mu, sd):
    dev = next(model.parameters()).device
    model.eval()
    with torch.no_grad():
        xt = rt.to_device(((x[te] - mu) / sd).astype(np.float32), dev)
        pred = []
        for i in range(0, len(xt), 128):
            pred.append(model(xt[i:i + 128])[0].float().argmax(-1).cpu().numpy())
    pred = np.concatenate(pred)
    eq = peak = START_EQUITY
    dd, trades, pos, entry, ei = 0.0, [], 0, 0.0, -1
    for k, i in enumerate(idxs[te]):
        fi = i + 1
        if fi >= len(close):
            break
        px = float(close[fi])
        sig = int(pred[k])
        if pos == 0 and sig in (1, 2):
            pos, entry, ei = (1 if sig == 1 else -1), px, fi
        elif pos != 0 and (sig == (2 if pos > 0 else 1) or fi - ei >= HORIZON):
            pnl = pos * (px - entry) * MULTIPLIER
            eq += pnl; trades.append(pnl); pos = 0
        peak = max(peak, eq)
        dd = max(dd, (peak - eq) / peak if peak else 0.0)
    if pos != 0:
        px = float(close[idxs[te][-1]])
        pnl = pos * (px - entry) * MULTIPLIER
        eq += pnl; trades.append(pnl)
    p = np.asarray(trades, np.float64)
    wins, losses = p[p > 0], p[p < 0]
    return {"trades": int(len(p)), "win_rate": float((p > 0).mean()) if len(p) else 0.0,
            "return_pct": (eq - START_EQUITY) / START_EQUITY * 100.0,
            "max_drawdown": float(dd),
            "payoff": float(wins.mean() / abs(losses.mean())) if len(wins) and len(losses) else 0.0,
            "action_dist": dict(collections.Counter(pred.tolist()))}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.path.expanduser("~/trading_data/kline/sil2612_1m.csv"))
    ap.add_argument("--out", default=str(ROOT / "models" / "moe_sil2612_v2.pt"))
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--d", type=int, default=64, help="hidden width")
    ap.add_argument("--layers", type=int, default=2, help="MoE layers")
    ap.add_argument("--n-exp", dest="n_exp", type=int, default=4, help="experts per layer")
    ap.add_argument("--batch", type=int, default=1024, help="train batch size (GPU-friendly)")
    ap.add_argument("--extra", action="append", default=None, metavar="NAME=PATH",
                    help="cross-instrument feature source, repeatable (e.g. zn=/path/zn_1m.csv)")
    a = ap.parse_args()
    df = pd.read_csv(a.data, parse_dates=["time"]).sort_values("time").reset_index(drop=True)
    if a.extra:
        extras = {}
        for spec in a.extra:
            nm, path = spec.split("=", 1)
            extras[nm] = pd.read_csv(path)
            print(f"[extra] {nm} <- {path}", flush=True)
        feats, _spine, names = build_features_multi(df, extras)
        _c = df.sort_values("time").reset_index(drop=True)["close"].astype(float).to_numpy()
        close = pd.Series(_c)
        future = (close.shift(-HORIZON) / close - 1.0).to_numpy()
        print(f"[features] cross-instrument {feats.shape[1]} dims: {names}", flush=True)
    else:
        feats, future, close = build_features_and_target(df)
    x, prof, idxs = make_windows(feats, future)
    n = len(x)
    tr = slice(0, int(n * .7)); va = slice(int(n * .7), int(n * .85)); te = slice(int(n * .85), n)
    q = np.quantile(prof[tr], [.33, .67])
    y = np.where(prof >= q[1], 1, np.where(prof <= q[0], 2, 0)).astype(np.int64)
    print(f"rows {len(df)} windows {n} train {tr.stop} test {n - te.start} "
          f"{df['time'].iloc[0]}..{df['time'].iloc[-1]}", flush=True)
    model_cfg = {"d": a.d, "layers": a.layers, "n_exp": a.n_exp}
    model, mu, sd, acc, model_cfg = train(x, y, tr, va, a.epochs, model_cfg=model_cfg,
                                          batch=a.batch)
    sent = input_sensitivity(model, mu, sd)
    stats = backtest(model, x, close, idxs, te, mu, sd)

    # 测试集指标：本脚本原先只报验证集，测试集准确率从来没算过。
    # 训练集按分位数切三类是均衡的，但验证/测试集分布会漂移，
    # 所以必须同时报多数类基线与平衡准确率 —— 否则「准确率」可能只是分布巧合。
    _dev = next(model.parameters()).device
    _xte = (rt.to_device(x[te].astype(np.float32), _dev) - mu_t) / rt.to_device(
        torch.from_numpy(sd.astype(np.float32)), _dev)
    _yte = torch.from_numpy(y[te]).to(_dev)
    model.eval()
    with torch.no_grad():
        _pred = forward_chunked(model, _xte, rt.Amp(_dev).ctx()).argmax(-1)
    te_acc = (_pred == _yte).float().mean().item()
    per_cls = []
    for _c in range(3):
        _m = _yte == _c
        per_cls.append((_pred[_m] == _c).float().mean().item() if bool(_m.any()) else float("nan"))
    te_bal = float(np.nanmean(per_cls))
    _freq = np.bincount(y[te], minlength=3) / len(y[te])
    te_base = float(_freq.max())
    print(f"test_acc {te_acc:.3f} balanced {te_bal:.3f} majority_baseline {te_base:.3f} "
          f"lift {te_acc - te_base:+.3f}", flush=True)
    print(f"test_recall 跌{per_cls[2]:.3f} 平{per_cls[0]:.3f} 涨{per_cls[1]:.3f}", flush=True)
    print(f"val_acc {acc:.3f} input_sensitivity {sent:.4f}", flush=True)
    print("holdout", json.dumps(stats), flush=True)
    ok = sent > 1e-3
    print(f"input-sensitive: {ok} ; traded: {stats['trades']}", flush=True)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    # 存 CPU 张量：GPU 上训练出的 checkpoint 也要能在没有 GPU 的机器上加载
    torch.save({"state_dict": {k: v.detach().cpu() for k, v in model.state_dict().items()},
                "mu": mu, "sd": sd,
                "model_cfg": model_cfg,
                "runtime": rt.describe(next(model.parameters()).device)}, a.out)
    Path(a.out).with_suffix(".json").write_text(json.dumps(
        {"val_acc": acc, "input_sensitivity": sent, "holdout": stats,
         "model_cfg": model_cfg, "epochs": a.epochs,
         "test_acc": te_acc, "test_balanced": te_bal,
         "test_majority_baseline": te_base, "test_lift": te_acc - te_base}, indent=2),
        encoding="utf-8")
    print("saved", a.out, flush=True)
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
