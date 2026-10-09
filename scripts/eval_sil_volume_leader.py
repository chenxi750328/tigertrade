#!/usr/bin/env python3
"""Which silver month trades. This is not a position.

On days when at least two listed months have open interest of 1000 or more,
the month with the most volume is the month with the most open interest on
98% of days, and that identity changes on only a few days. Longing the volume
leader would be a static long of the liquid month. No return is computed.
"""
import json
from collections import defaultdict
from pathlib import Path

import pandas as pd

CURVE = Path.home() / "trading_data/kline/curve"
OUT = Path(__file__).resolve().parents[1] / "models" / "sil_volume_leader.json"


def main():
    by_day = defaultdict(list)
    for path in sorted(CURVE.glob("SIL*.csv")):
        frame = pd.read_csv(path, usecols=["time", "close", "volume", "open_interest"])
        frame["time"] = pd.to_datetime(frame["time"], utc=True)
        month = int(path.stem[-4:])
        for row in frame.itertuples(index=False):
            if not (row.close == row.close and row.close > 0):
                continue
            volume = float(row.volume) if row.volume == row.volume else float("nan")
            interest = float(row.open_interest) if row.open_interest == row.open_interest else float("nan")
            by_day[row.time.strftime("%Y-%m-%d")].append((month, volume, interest))
    leaders = []
    for day, items in sorted(by_day.items()):
        usable = [item for item in items if item[1] == item[1] and item[1] > 0 and item[2] == item[2] and item[2] >= 1000]
        if len(usable) < 2:
            continue
        leaders.append((
            max(usable, key=lambda item: item[1])[0],
            max(usable, key=lambda item: item[2])[0],
        ))
    frame = pd.DataFrame(leaders, columns=["volume", "open_interest"])
    changed = int(frame["volume"].ne(frame["volume"].shift()).sum() - 1)
    result = {
        "rule": "No position. The highest-volume silver month is compared with the highest-open-interest month. A static leader is not a timing signal.",
        "scored": False,
        "days_with_two_liquid_months": int(len(frame)),
        "frac_volume_leader_is_open_interest_leader": float((frame["volume"] == frame["open_interest"]).mean()),
        "volume_leader_changes": changed,
        "gates": {"joint": False},
    }
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
