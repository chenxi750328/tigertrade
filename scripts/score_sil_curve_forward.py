"""Score the frozen silver curve rule on live snapshots only.

Long the front month into the next snapshot only when the front close is above
the next listed month. Otherwise flat. 2bp per flip. The historical backtest
already fixed this sign. A single snapshot cannot pass a monthly gate, and
this script does not place orders.
"""
import argparse
import json
from pathlib import Path

import pandas as pd

CURVE = Path.home() / "trading_data/kline/curve/curve_live.csv"
OUT = Path(__file__).resolve().parents[1] / "models/sil_curve_forward.json"
COST = 0.0002


RULE = (
    "Long SIL front into the next snapshot only when front > next month. Else flat. "
    "2bp per flip. The return is that same contract's next close, so a roll is not a profit."
)


def curve_days(df):
    df = df.copy()
    # On-disk stamps carry microseconds. A later stamp can omit them when the
    # clock's microsecond is zero. One format inference then rejects the other.
    snap = pd.to_datetime(df["snapshot_ts"], utc=True, format="ISO8601")
    df["_snap"] = snap
    snap_day = snap.dt.strftime("%Y-%m-%d")
    if "bar_time" in df.columns:
        bar = pd.to_datetime(df["bar_time"], utc=True, errors="coerce")
        df["day"] = bar.dt.strftime("%Y-%m-%d").where(bar.notna(), snap_day)
    else:
        df["day"] = snap_day
    days = []
    for day, g in df.groupby("day", sort=True):
        g = g.sort_values("_snap").drop_duplicates("code", keep="last")
        # A new snapshot writes the month as text. An old row may already be an int.
        # Lexical order is not the contract order.
        g = g.assign(_month=pd.to_numeric(g["month"], errors="coerce")).dropna(subset=["_month"])
        g = g.sort_values("_month")
        prices = {}
        keep = []
        for code, close in zip(g["code"], g["close"]):
            try:
                number = float(close)
            except (TypeError, ValueError):
                continue
            if number > 0 and number == number and number != float("inf"):
                prices[str(code)] = number
                keep.append(True)
            else:
                keep.append(False)
        g = g.iloc[[i for i, ok in enumerate(keep) if ok]]
        if len(g) < 2:
            continue
        front = str(g.iloc[0]["code"])
        nxt = str(g.iloc[1]["code"])
        days.append({
            "day": str(day),
            "front": front,
            "front_close": prices[front],
            "next": nxt,
            "next_close": prices[nxt],
            "backwardation": bool(prices[front] > prices[nxt]),
            "prices": prices,
        })
    return days


def score_curve(df):
    days = curve_days(df)
    public = [
        {k: d[k] for k in ("day", "front", "front_close", "next", "next_close", "backwardation")}
        for d in days
    ]
    base = {
        "rule": RULE,
        "sign": "long_front_in_backwardation",
        "one_snapshot_passes_monthly_gates": False,
        "one_lot_fits_room": False,
        "do_not_order": True,
        "snapshots": public,
    }
    if len(days) < 2:
        base["scored"] = False
        return base
    nets = []
    prev_pos = 0.0
    for i in range(1, len(days)):
        prev, cur = days[i - 1], days[i]
        held = prev["front"]
        if held not in cur["prices"] or prev["prices"].get(held, 0) <= 0:
            prev_pos = 0.0
            continue
        ret = cur["prices"][held] / prev["prices"][held] - 1.0
        pos = 1.0 if prev["backwardation"] else 0.0
        turn = abs(pos - prev_pos)
        nets.append(pos * ret - turn * COST)
        prev_pos = pos
        public[i]["held"] = held
        public[i]["ret"] = ret
        public[i]["pos"] = pos
    net = pd.Series(nets, dtype=float).dropna()
    base["scored"] = bool(len(net))
    base["n"] = int(len(net))
    base["net_mean"] = float(net.mean()) if len(net) else None
    return base


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--curve", default=str(CURVE))
    curve = Path(ap.parse_args().curve)
    result = score_curve(pd.read_csv(curve))
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    shown = {k: result[k] for k in ("scored", "sign", "one_snapshot_passes_monthly_gates", "do_not_order") if k in result}
    if result.get("scored"):
        shown["n"] = result.get("n")
        shown["net_mean"] = result.get("net_mean")
    else:
        shown["snapshots"] = len(result.get("snapshots", []))
    print(json.dumps(shown, indent=2))


if __name__ == "__main__":
    main()
