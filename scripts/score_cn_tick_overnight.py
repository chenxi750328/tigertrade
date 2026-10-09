"""Score the frozen A-share pre-close tick signal against the next open.

The signal file already fixed the imbalance sign. This script only adds the
entry close (last tick at or before 15:00 CST) and, once the next session
exists, the first tick at or after 09:30 CST. It does not change a sign,
drop a name, or pick a threshold. One session cannot pass the monthly gates.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
SIGNAL = ROOT / "models" / "cn_tick_overnight_signal.json"
TICK_DIR = Path.home() / "trading_data" / "cn" / "ticks"
CST = timezone(timedelta(hours=8))
COST = 0.0010  # 10 bps round trip, stocks and the ETF, set before the open exists
NEXT_DAY = "20261009"
# 上交所 2026 年休市（周末另计）。国庆 10 月 1 日至 7 日，10 月 8 日开市。
SSE_CLOSED = {
    "20260101", "20260102",
    "20260216", "20260217", "20260218", "20260219", "20260220", "20260223",
    "20260406",
    "20260501", "20260504", "20260505",
    "20260619",
    "20260925",
    "20261001", "20261002", "20261005", "20261006", "20261007",
}


def session_open_due(now: datetime | None = None) -> bool:
    """The Oct 9 open does not exist at 01:37. Do not call get_bars before 09:30 CST."""
    now = now or datetime.now(CST)
    if now.tzinfo is None:
        now = now.replace(tzinfo=CST)
    else:
        now = now.astimezone(CST)
    open_at = datetime.strptime(NEXT_DAY, "%Y%m%d").replace(tzinfo=CST, hour=9, minute=30)
    return now >= open_at


def next_sse_session(day: str) -> str:
    """Next Shanghai cash session after day. A plain +1 day lands inside the National Day closure."""
    ts = pd.Timestamp(day) + pd.Timedelta(days=1)
    for _ in range(16):
        stamp = ts.strftime("%Y%m%d")
        if ts.dayofweek < 5 and stamp not in SSE_CLOSED:
            return stamp
        ts += pd.Timedelta(days=1)
    raise RuntimeError(f"no SSE session within 16 days of {day}")


def _millis(series):
    """Millisecond counts sometimes arrive as text. Parsing that text as a date overflows."""
    if pd.api.types.is_numeric_dtype(series):
        return series
    return pd.to_numeric(series, errors="coerce")


def last_close(sym: str, day: str) -> float:
    path = TICK_DIR / f"{sym}_{day}.csv"
    df = pd.read_csv(path, usecols=["time", "price"])
    ts = pd.to_datetime(_millis(df["time"]), unit="ms", utc=True).dt.tz_convert(CST)
    cutoff = datetime.strptime(day, "%Y%m%d").replace(tzinfo=CST, hour=15, minute=0)
    kept = df.loc[ts <= cutoff].copy()
    if kept.empty:
        raise RuntimeError(f"no close ticks for {sym} {day}")
    # A page saved newest-first must not make the earliest print the close.
    kept = kept.assign(_ts=ts.loc[kept.index]).sort_values("_ts")
    for price in kept["price"].iloc[::-1]:
        try:
            number = float(price)
        except (TypeError, ValueError):
            continue
        if number > 0 and number == number:
            return number
    raise RuntimeError(f"no positive close for {sym} {day}")


def next_open_from_ticks(sym: str) -> float | None:
    path = TICK_DIR / f"{sym}_{NEXT_DAY}.csv"
    if not path.exists():
        return None
    df = pd.read_csv(path, usecols=["time", "price"])
    if df.empty:
        return None
    ts = pd.to_datetime(_millis(df["time"]), unit="ms", utc=True).dt.tz_convert(CST)
    start = datetime.strptime(NEXT_DAY, "%Y%m%d").replace(tzinfo=CST, hour=9, minute=30)
    kept = df.loc[ts >= start].copy()
    if kept.empty:
        return None
    kept = kept.assign(_ts=ts.loc[kept.index]).sort_values("_ts")
    for price in kept["price"]:
        try:
            number = float(price)
        except (TypeError, ValueError):
            continue
        if number > 0 and number == number:
            return number
    return None


def next_open_from_daily_bar(qc, sym: str) -> float | None:
    """Auction open of NEXT_DAY only. The latest bar is not used when it is an earlier session."""
    from tigeropen.common.consts import BarPeriod, QuoteRight
    df = qc.get_bars([sym], period=BarPeriod.DAY, limit=5, right=QuoteRight.NR)
    if df is None or len(df) == 0 or "open" not in df.columns or "time" not in df.columns:
        return None
    if pd.api.types.is_numeric_dtype(df["time"]):
        ts = pd.to_datetime(df["time"], unit="ms", utc=True)
    else:
        number = pd.to_numeric(df["time"], errors="coerce")
        if number.notna().any() and float(number.dropna().abs().max()) > 10**11:
            ts = pd.to_datetime(number, unit="ms", utc=True)
        else:
            ts = pd.to_datetime(df["time"], utc=True)
    ts = ts.dt.tz_convert(CST)
    want = datetime.strptime(NEXT_DAY, "%Y%m%d").date()
    hit = df.loc[ts.dt.date == want].copy()
    if hit.empty:
        return None
    hit = hit.assign(_ts=ts.loc[hit.index]).sort_values("_ts")
    try:
        number = float(hit["open"].iloc[-1])
    except (TypeError, ValueError):
        return None
    if number > 0 and number == number:
        return number
    return None


def main() -> None:
    payload = json.loads(SIGNAL.read_text(encoding="utf-8"))
    day = str(payload["day"]).replace("-", "")
    if next_sse_session(day) != NEXT_DAY:
        raise RuntimeError(f"signal {day} next session is {next_sse_session(day)}, not {NEXT_DAY}")
    opens_due = session_open_due()
    if not opens_due:
        print(json.dumps({"scored": False, "opens_due": False, "next_session": NEXT_DAY}))
        return
    need_bar = [s for s in payload["names"] if next_open_from_ticks(s) is None]
    qc = None
    if need_bar and opens_due:
        from tigeropen.quote.quote_client import QuoteClient
        from tigeropen.tiger_open_config import TigerOpenClientConfig
        qc = QuoteClient(TigerOpenClientConfig(props_path=str(ROOT / "openapicfg_dem")))
    missing = []
    signed = []
    for sym, row in payload["names"].items():
        if "close" not in row:
            try:
                frozen = last_close(sym, day)
            except Exception:
                frozen = None
            if isinstance(frozen, (int, float)) and frozen > 0 and frozen == frozen:
                row["close"] = frozen
        try:
            close_n = float(row.get("close"))
        except (TypeError, ValueError):
            close_n = None
        if close_n is None or not (close_n > 0) or close_n != close_n:
            missing.append(sym)
            continue
        opn = next_open_from_ticks(sym)
        source = "tick"
        if opn is None and qc is not None:
            try:
                opn = next_open_from_daily_bar(qc, sym)
                source = "daily_open"
            except Exception:
                opn = None
        if opn is None or not (opn > 0) or opn != opn:
            missing.append(sym)
            continue
        row["next_open"] = opn
        row["next_open_source"] = source
        pos = 1.0 if row["imbalance"] > 0 else -1.0 if row["imbalance"] < 0 else 0.0
        gross = pos * (opn / row["close"] - 1.0)
        signed.append(gross - COST * abs(pos))
    payload["cost_rt"] = COST
    payload["next_session"] = NEXT_DAY
    if missing:
        payload["scored"] = False
        payload["awaiting_open"] = missing
        SIGNAL.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({
            "scored": False,
            "closes_frozen": len(payload["names"]),
            "awaiting_open": len(missing),
            "next_session": NEXT_DAY,
        }, indent=2))
        return
    import numpy as np
    net = np.array(signed)
    wins = net[net > 0]
    losses = net[net < 0]
    payoff = float(wins.mean() / abs(losses.mean())) if len(wins) and len(losses) else None
    payload["scored"] = True
    payload["result"] = {
        "n": int(len(net)),
        "net_mean": float(net.mean()),
        "win": float((net > 0).mean()),
        "payoff": payoff,
        "one_session_passes_monthly_gates": False,
    }
    payload.pop("awaiting_open", None)
    SIGNAL.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload["result"], indent=2))


if __name__ == "__main__":
    main()
