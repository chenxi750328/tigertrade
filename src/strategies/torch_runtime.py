"""Device / AMP runtime shared by the SIL2612 trainers.

The original trainers were written for CPU only (no `cuda` token anywhere), so moving to a GPU
meant editing every tensor placement by hand. This module is the single place that decides
*where* compute happens, so the two trainers and the live strategy cannot drift.

Design rules:
  * CPU behaviour is unchanged -- with no GPU the tensors stay on CPU and autocast is a no-op,
    so results stay bit-comparable with the pure-CPU recipe.
  * bf16 autocast on CUDA only (Blackwell sm120 supports bf16 natively; fp16 would need a
    GradScaler and buys nothing for a model this small).
  * `TORCH_DEVICE` overrides detection, e.g. `TORCH_DEVICE=cpu` to reproduce a CPU run on a
    GPU box, or `TORCH_DEVICE=cuda:1` on a multi-GPU host.
"""
import contextlib
import os

import torch


def get_device():
    """Resolve the compute device once per process."""
    forced = os.environ.get("TORCH_DEVICE", "").strip()
    if forced:
        return torch.device(forced)
    return torch.device("cuda" if torch.cuda.is_available() else "cpu")


def describe(device):
    """One-line backend description for run logs (so a checkpoint always knows its provenance)."""
    if device.type != "cuda":
        return f"device=cpu torch={torch.__version__}"
    idx = device.index or 0
    name = torch.cuda.get_device_name(idx)
    major, minor = torch.cuda.get_device_capability(idx)
    return (f"device=cuda:{idx} name={name} sm{major}{minor} torch={torch.__version__} "
            f"cuda={torch.version.cuda}")


def amp_dtype(device):
    """bf16 on CUDA when supported, otherwise None (=> full fp32, no autocast)."""
    if device.type != "cuda":
        return None
    try:
        if torch.cuda.is_bf16_supported():
            return torch.bfloat16
    except Exception:
        pass
    return None


class Amp:
    """autocast + GradScaler pair that is a no-op off CUDA.

    bf16 needs no loss scaling, so `scaler` stays disabled unless float16 is requested
    explicitly -- that keeps the CPU path and the GPU path numerically comparable.
    """

    def __init__(self, device, enabled=True):
        self.device = device
        self.dtype = amp_dtype(device) if enabled else None
        self.enabled = self.dtype is not None
        self.scaler = torch.amp.GradScaler(
            "cuda", enabled=self.enabled and self.dtype == torch.float16
        )

    def ctx(self):
        if not self.enabled:
            return contextlib.nullcontext()
        return torch.amp.autocast(device_type="cuda", dtype=self.dtype)

    def scale(self, loss):
        return self.scaler.scale(loss) if self.scaler.is_enabled() else loss

    def step(self, optimizer):
        if self.scaler.is_enabled():
            self.scaler.step(optimizer)
        else:
            optimizer.step()

    def update(self):
        if self.scaler.is_enabled():
            self.scaler.update()

    def __str__(self):
        return f"amp={'on:' + str(self.dtype) if self.enabled else 'off'}"


def to_device(t, device, non_blocking=True):
    """Move a tensor/array to the device with pinned-memory staging on the host side."""
    if isinstance(t, torch.Tensor):
        return t.to(device, non_blocking=non_blocking)
    return torch.as_tensor(t).to(device, non_blocking=non_blocking)
