#!/usr/bin/env python3
"""ZN one-minute reversal. Sign frozen before the result.

Fade a minute that already moved at least one tick, and earn the next minute.
ZN is the outright that fits the remaining drawdown room and has a minute file.
One tick is 1/64 point, 15.625 dollars. Crossing that tick is the cost; there
is no futures depth to sit as a maker. Do not raise the one-tick minimum after
seeing the average.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
SRC = Path("/home/cx/trading_data/kline/1m/ZNmain.csv")
OUT = ROOT / "models" / "zn_minute_fade.json"
TICK = 1.0 / 64.0


def main():
    frame = pd.read_csv(SRC, usecols=["time", "open", "close"])
    frame["time"] = pd.to_datetime(frame["time"], utc=True)
    frame = frame.sort_values("time")
    px = frame["close"].to_numpy(dtype=float)
    moved = np.diff(px)
    last = moved[:-1]
    nxt = moved[1:]
    took = np.abs(last) >= TICK * 0.99
    # Close-to-close across a session break is not one minute.
    gap = frame["time"].diff().dt.total_seconds().to_numpy()
    one_min = (gap[1:-1] == 60) & (gap[2:] == 60)
    took_in_session = took & one_min
    gross_ticks = float(np.mean(-np.sign(last[took]) * nxt[took]) / TICK)
    gross_in_session = float(np.mean(-np.sign(last[took_in_session]) * nxt[took_in_session]) / TICK)
    # The close that forms the signal is not a fill. Enter the next minute's open.
    opn = frame["open"].to_numpy(dtype=float)
    cls = frame["close"].to_numpy(dtype=float)
    move = cls[1:-1] - cls[:-2]
    fill = cls[2:] - opn[2:]
    tradable = (gap[1:-1] == 60) & (gap[2:] == 60) & (np.abs(move) >= TICK * 0.99)
    tradable &= np.isfinite(fill) & (opn[2:] > 0)
    gross_fillable = float(np.mean(-np.sign(move[tradable]) * fill[tradable]) / TICK)
    result = {
        "rule": "Fade a ZN minute that moved at least one tick. The fillable trade enters the next minute at its open and exits at its close, and only when both bars are exactly one minute apart. One tick costs 15.625 dollars to cross. No maker fill.",
        "sign": "fade_the_last_minute",
        "min_move_ticks": 1,
        "n_minutes": int(len(frame)),
        "start": str(frame["time"].iloc[0]),
        "end": str(frame["time"].iloc[-1]),
        "frac_minutes_that_move": float(took.mean()),
        "gross_ticks_close_to_close": gross_ticks,
        "gross_ticks_in_session": gross_in_session,
        "n_fillable": int(tradable.sum()),
        "gross_ticks": gross_fillable,
        "tick_dollars": 15.625,
        "clears_one_tick": bool(gross_fillable > 1.0),
        "gates": {"joint": False},
    }
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
