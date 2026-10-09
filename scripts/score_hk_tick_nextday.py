"""Score the next HK session after a full-day tick imbalance.

The sign is the one already used on the intraday test: positive buy-minus-sell
is long. It was fixed before any later session existed. Signal dates are only
after 20261008, so that first file cannot be used to pick the sign or the
horizon. The position is the next session's open to close. Round trip is 26bp.
One session cannot pass the monthly gates, and this script does not place orders.
"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
TICK_DIR = Path.home() / "trading_data/hk/ticks"
BARS = Path.home() / "trading_data/hk/1d"
OUT = ROOT / "models/hk_tick_nextday.json"
FIRST_FORWARD = "20261009"
COST = 0.0026
HKT = timezone(timedelta(hours=8))
SYMS = ["00700", "00981", "09988", "03690", "02318", "00388", "01299", "00005",
        "00939", "01398", "01810", "01211"]
# HKEX circular CT/075/25. Weekends are handled separately.
HK_CLOSED = {
    "20260101", "20260217", "20260218", "20260219", "20260403", "20260406",
    "20260407", "20260501", "20260525", "20260619", "20260701", "20261001",
    "20261019", "20261225",
}


def session_close_due(day: str, now: datetime | None = None) -> bool:
    """A live daily bar before 16:00 is not that session's close. Do not score it."""
    now = now or datetime.now(HKT)
    if now.tzinfo is None:
        now = now.replace(tzinfo=HKT)
    else:
        now = now.astimezone(HKT)
    close_at = datetime.strptime(day, "%Y%m%d").replace(tzinfo=HKT, hour=16, minute=0)
    return now >= close_at


def next_hk_session(day: str) -> str:
    """Next Hong Kong cash session. A plain business-day offset lands on 19 Oct 2026, which is closed."""
    ts = pd.Timestamp(day) + pd.Timedelta(days=1)
    for _ in range(14):
        stamp = ts.strftime("%Y%m%d")
        if ts.dayofweek < 5 and stamp not in HK_CLOSED:
            return stamp
        ts += pd.Timedelta(days=1)
    raise RuntimeError(f"no HK session within 14 days of {day}")


def session_date(path: Path) -> str:
    return path.stem.split("_")[-1]


def imbalance(path: Path) -> float:
    header = list(pd.read_csv(path, nrows=0).columns)
    cols = ["volume", "direction"] + (["index"] if "index" in header else [])
    try:
        df = pd.read_csv(path, usecols=cols)
    except pd.errors.ParserError:
        df = pd.read_csv(path, usecols=cols, engine="python", on_bad_lines="skip")
    # A retried page can store the same trade twice. Counting it twice flips the sign.
    if "index" in df.columns:
        df = df.drop_duplicates("index", keep="last")
    vol = pd.to_numeric(df["volume"], errors="coerce")
    vol = vol.where(vol.gt(0) & vol.lt(float("inf")))
    side = df["direction"].astype(str)
    buy = vol[side == "+"].sum()
    sell = vol[side == "-"].sum()
    tot = buy + sell
    if tot <= 0:
        return 0.0
    return float((buy - sell) / tot)


def _bar_times(time):
    """Millisecond counts sometimes arrive as text. Parsing that text as a date overflows."""
    if pd.api.types.is_numeric_dtype(time):
        return pd.to_datetime(time, unit="ms", utc=True)
    number = pd.to_numeric(time, errors="coerce")
    if number.notna().any() and float(number.dropna().abs().max()) > 10**11:
        return pd.to_datetime(number, unit="ms", utc=True)
    return pd.to_datetime(time, utc=True)


def session_open_close(df, day):
    """Hong Kong session date. A 16:00 UTC stamp is 00:00 the next day in Hong Kong."""
    if df is None or len(df) == 0 or "open" not in getattr(df, "columns", []):
        return None
    ts = _bar_times(df["time"])
    hk = ts.dt.tz_convert("Asia/Hong_Kong").dt.strftime("%Y%m%d")
    hit = df.loc[hk == day].copy()
    if hit.empty:
        return None
    # Quote pages are newest-first. The last row is then the earlier print.
    hit = hit.assign(_ts=ts.loc[hit.index]).sort_values("_ts")
    return float(hit["open"].iloc[-1]), float(hit["close"].iloc[-1])


def live_open_close(qc, sym, day):
    from tigeropen.common.consts import BarPeriod, QuoteRight
    df = qc.get_bars([sym], period=BarPeriod.DAY, limit=5, right=QuoteRight.NR)
    return session_open_close(df, day)


def daily_open_close():
    frames = []
    for sym in SYMS:
        path = BARS / f"{sym}.csv"
        if not path.exists():
            continue
        df = pd.read_csv(path, usecols=["time", "open", "close"])
        df["day"] = pd.to_datetime(df["time"], utc=True).dt.tz_convert("Asia/Hong_Kong").dt.strftime("%Y%m%d")
        df["sym"] = sym
        frames.append(df[["day", "sym", "open", "close"]])
    if not frames:
        return pd.DataFrame(columns=["day", "sym", "open", "close"])
    return pd.concat(frames, ignore_index=True).drop_duplicates(["day", "sym"], keep="last")


def main():
    bars = daily_open_close()
    days = sorted(d for d in {session_date(p) for p in TICK_DIR.glob("*_????????.csv")} if d >= FIRST_FORWARD)
    pending = []
    signed = []
    qc = None
    for day in days:
        nxt = next_hk_session(day)
        for sym in SYMS:
            tick = TICK_DIR / f"{sym}_{day}.csv"
            if not tick.exists():
                pending.append(f"{sym}:{day}:no_ticks")
                continue
            if not session_close_due(nxt):
                pending.append(f"{sym}:{day}:await:{nxt}")
                continue
            row = bars[(bars["sym"] == sym) & (bars["day"] == nxt)]
            if row.empty:
                if qc is None:
                    from tigeropen.quote.quote_client import QuoteClient
                    from tigeropen.tiger_open_config import TigerOpenClientConfig
                    qc = QuoteClient(TigerOpenClientConfig(props_path=str(ROOT / "openapicfg_dem")))
                try:
                    live = live_open_close(qc, sym, nxt)
                except Exception:
                    live = None
                if live is None:
                    pending.append(f"{sym}:{day}:await:{nxt}")
                    continue
                opn, cls = live
            else:
                try:
                    opn = float(row["open"].iloc[-1])
                    cls = float(row["close"].iloc[-1])
                except (TypeError, ValueError, IndexError):
                    pending.append(f"{sym}:{day}:bad_bar")
                    continue
            if not (opn > 0 and cls > 0) or opn != opn or cls != cls:
                pending.append(f"{sym}:{day}:bad_bar")
                continue
            try:
                imb = imbalance(tick)
            except Exception:
                pending.append(f"{sym}:{day}:bad_ticks")
                continue
            pos = 1.0 if imb > 0 else -1.0 if imb < 0 else 0.0
            ret = float(cls / opn - 1.0)
            signed.append({
                "sym": sym,
                "signal_day": day,
                "trade_day": nxt,
                "imbalance": imb,
                "pos": pos,
                "net": pos * ret - COST * abs(pos),
            })
    result = {
        "rule": "Full-day tick imbalance, follow the sign, earn the next session open-to-close, 26bp round trip. Signal days start 20261009.",
        "sign": "follow_imbalance",
        "scored": False,
        "one_session_passes_monthly_gates": False,
    }
    if not signed or pending:
        result["awaiting"] = pending or [f"no tick file on or after {FIRST_FORWARD}"]
        OUT.write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps({"scored": False, "awaiting": result["awaiting"][:12]}, indent=2))
        return
    net = np.array([r["net"] for r in signed])
    wins = net[net > 0]
    losses = net[net < 0]
    result.update({
        "scored": True,
        "n": int(len(net)),
        "net_mean": float(net.mean()),
        "win": float((net > 0).mean()),
        "payoff": float(wins.mean() / abs(losses.mean())) if len(wins) and len(losses) else None,
        "pending": pending,
        "rows": signed,
    })
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: result[k] for k in ("scored", "n", "net_mean", "win", "payoff")}, indent=2))


if __name__ == "__main__":
    main()
