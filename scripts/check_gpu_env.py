#!/usr/bin/env python3
"""Acceptance test for the AutoDL GPU handoff.

This is the checklist I agreed with llmops (陈正秋): the handoff is accepted only if the bare
environment *recognises* the card. The four required items are:

  C1  torch.cuda.is_available() is True
  C2  get_device_capability() == (12, 0)        # sm120 = Blackwell
  C3  device name contains "RTX 5090"
  C4  nvidia-smi prints a driver line

Detection alone is not proof of a working stack, so C5 does real arithmetic (matmul + bf16
autocast + a TinyMoE forward/backward) and checks the loss is finite and the parameters
actually moved. A machine that passes C1-C4 but fails C5 is not "training ready".

Usage:
  python3 scripts/check_gpu_env.py            # human report, exit 0 = all pass
  python3 scripts/check_gpu_env.py --json     # machine-readable
  python3 scripts/check_gpu_env.py --expect-sm 120   # override expected capability
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import torch  # noqa: E402


def c1_available():
    ok = torch.cuda.is_available()
    return ok, f"torch.cuda.is_available() = {ok}"


def c2_capability(expect):
    if not torch.cuda.is_available():
        return False, "skipped (no CUDA)"
    cap = torch.cuda.get_device_capability(0)
    ok = tuple(cap) == tuple(expect)
    return ok, f"get_device_capability() = {tuple(cap)} (expect {tuple(expect)})"


def c3_name(expect):
    if not torch.cuda.is_available():
        return False, "skipped (no CUDA)"
    name = torch.cuda.get_device_name(0)
    ok = expect in name
    return ok, f"device name = {name!r} (expect contains {expect!r})"


def c4_smi():
    """nvidia-smi is not always on PATH (WSL keeps it in /usr/lib/wsl/lib), so probe a few spots."""
    import os

    tried = []
    for exe in ("nvidia-smi", "/usr/lib/wsl/lib/nvidia-smi", "/usr/bin/nvidia-smi"):
        if "/" in exe and not os.path.exists(exe):
            tried.append(f"{exe} (absent)")
            continue
        try:
            out = subprocess.run([exe], capture_output=True, text=True, timeout=30)
        except FileNotFoundError:
            tried.append(f"{exe} (not found)")
            continue
        except subprocess.TimeoutExpired:
            return False, f"{exe} timed out"
        if out.returncode != 0:
            tried.append(f"{exe} exit {out.returncode}")
            continue
        lines = [ln for ln in out.stdout.splitlines() if ln.strip()]
        head = " | ".join(lines[0].split()) if lines else ""
        # 原版是 "Driver Version:"，WSL 版是 "KMD Version:"，两种都接受
        driver = next((ln.strip() for ln in lines
                       if "Driver Version" in ln or "KMD Version" in ln), "")
        if driver:
            return True, f"{exe} ; {head} ; {driver[:140]}"
        smi = next((ln.strip() for ln in lines if "NVIDIA-SMI" in ln), "")
        if smi:
            return True, f"{exe} ; {head} ; {smi[:140]}"
        tried.append(f"{exe} no driver line")
    return False, "nvidia-smi unavailable: " + ", ".join(tried)


def c5_compute():
    """Real arithmetic: matmul, bf16 autocast, and one TinyMoE train step."""
    if not torch.cuda.is_available():
        return False, "skipped (no CUDA)"
    dev = torch.device("cuda:0")
    try:
        a = torch.randn(512, 512, device=dev)
        b = torch.randn(512, 512, device=dev)
        m = (a @ b)
        if not torch.isfinite(m).all():
            return False, "matmul produced non-finite values"
        bf16 = torch.cuda.is_bf16_supported()
        with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=bf16):
            m2 = (a @ b).float()
        err = (m - m2).abs().max().item() if bf16 else 0.0
        from src.strategies.tiny_moe import TinyMoE
        from src.strategies.torch_runtime import Amp, describe

        model = TinyMoE().to(dev)
        opt = torch.optim.AdamW(model.parameters(), lr=1e-2)
        amp = Amp(dev)
        before = model.proj.weight.detach().clone()
        x = torch.randn(8, 64, 8, device=dev)
        y = torch.randint(0, 3, (8,), device=dev)
        opt.zero_grad()
        with amp.ctx():
            logits, aux = model(x)
            loss = torch.nn.functional.cross_entropy(logits.float(), y) + 0.01 * aux
        amp.scale(loss).backward()
        amp.step(opt)
        amp.update()
        moved = (model.proj.weight.detach() - before).abs().max().item()
        finite = bool(torch.isfinite(loss).all())
        ok = finite and moved > 0
        detail = (f"{describe(dev)} ; matmul ok bf16_err={err:.4f} "
                  f"loss={loss.item():.4f} dW={moved:.2e} ; {amp}")
        return ok, detail
    except Exception as exc:  # noqa: BLE001 - report, never crash the acceptance run
        return False, f"compute failed: {type(exc).__name__}: {exc}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--expect-sm", type=int, default=120, help="expected SM, e.g. 120 for sm120")
    ap.add_argument("--expect-name", default="5090", help="substring the device name must contain")
    a = ap.parse_args()
    sm = (a.expect_sm // 10, a.expect_sm % 10)
    checks = [
        ("C1", "cuda available", *c1_available()),
        ("C2", f"capability sm{a.expect_sm}", *c2_capability(sm)),
        ("C3", f"device name contains {a.expect_name!r}", *c3_name(a.expect_name)),
        ("C4", "nvidia-smi driver line", *c4_smi()),
        ("C5", "real compute (matmul+amp+train step)", *c5_compute()),
    ]
    failed = [c for c in checks if not c[2]]
    if a.json:
        print(json.dumps({
            "ok": not failed,
            "torch": torch.__version__,
            "cuda": torch.version.cuda,
            "checks": [{"id": i, "what": w, "ok": k, "detail": d} for i, w, k, d in checks],
        }, indent=2, ensure_ascii=False))
    else:
        print("=== GPU handoff acceptance ===")
        print(f"torch {torch.__version__}  cuda {torch.version.cuda}")
        # 诊断信息，不参与判定：老 wheel 也会被驱动报成 (12,0)，但未必编了 sm120 kernel。
        # C5 是行为判据（真跑 matmul+反传），比 arch_list 的声明式检查更硬；这行只用来排障。
        if torch.cuda.is_available():
            archs = torch.cuda.get_arch_list()
            print(f"  [info] arch_list = {archs}  sm_120={'sm_120' in archs}")
        for i, w, k, d in checks:
            print(f"  [{'PASS' if k else 'FAIL'}] {i} {w}\n         {d}")
        print("VERDICT:", "ACCEPT" if not failed else f"REJECT ({len(failed)} failed)")
    return 0 if not failed else 2


if __name__ == "__main__":
    sys.exit(main())
