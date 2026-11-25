#!/usr/bin/env python3
"""Cross-instrument features on top of the 8 single-instrument ones.

Why: the original build_features() uses only the main instrument's own bar --
ret, range, body, d-log-volume, hour sin/cos, z-score, vol. Every one of those is local.
Scaling the network to 61x the parameters moved validation accuracy by 0.001, which is the
signature of an information-starved input rather than an under-capacity model.

So the useful form of "more data" is not more rows of the same instrument; it is another
instrument whose move anticipates the main one. For silver that is gold (same complex) and
rates (opportunity cost of holding metal).

Alignment policy: the main instrument's timestamps are the spine, because the target is its
forward return. Extras are forward-filled onto that spine and every extra group carries a
staleness column (minutes since its last real print), so the model can discount a stale
cross-asset reading instead of being silently misled by it.
"""
import math

import numpy as np
import pandas as pd

from src.strategies.tiny_moe import build_features


def _ensure_dt(df):
    """Force the time column to datetime once, so callers cannot silently pass strings."""
    if not pd.api.types.is_datetime64_any_dtype(df["time"]):
        df = df.copy()
        df["time"] = pd.to_datetime(df["time"], utc=True)
    return df


def _own_frame(df):
    """Own-timeframe features plus raw close, indexed by timestamp."""
    df = _ensure_dt(df.sort_values("time").reset_index(drop=True))
    idx = pd.DatetimeIndex(pd.to_datetime(df["time"], utc=True).values, name="time")
    close = df["close"].astype(float).copy()
    close.index = idx
    ret = close.pct_change().fillna(0.0)
    pm = ret.shift(1).rolling(60, min_periods=20).mean()
    ps = ret.shift(1).rolling(60, min_periods=20).std().replace(0, np.nan)
    z = ((ret - pm) / ps).replace([np.inf, -np.inf], np.nan).fillna(0.0)
    logv = np.log1p(df["volume"].astype(float).clip(lower=0))
    logv.index = idx
    hour = df["time"].dt.hour + df["time"].dt.minute / 60.0
    hour.index = idx
    out = pd.DataFrame({
        "close": close,
        "ret": ret,
        "z": z,
        "dlogv": logv.diff().fillna(0.0),
        "rng": ((df["high"] - df["low"]) / df["close"].astype(float)).replace(
            [np.inf, -np.inf], np.nan).fillna(0.0).set_axis(idx),
        "body": ((df["close"].astype(float) - df["open"].astype(float))
                 / df["close"].astype(float)).replace(
            [np.inf, -np.inf], np.nan).fillna(0.0).set_axis(idx),
        "hour_sin": np.sin(2 * math.pi * hour / 24.0),
        "hour_cos": np.cos(2 * math.pi * hour / 24.0),
        "vstd": ret.shift(1).rolling(60, min_periods=20).std().fillna(0.0),
    })
    return out


def build_features_multi(main_df, extras, lags=5, corr_win=240, spread_win=240):
    """Return (features, spine_times, names).

    main_df : DataFrame for the traded instrument (time/open/high/low/close/volume)
    extras  : dict name -> DataFrame with the same columns
    """
    main_df = _ensure_dt(main_df)
    base = build_features(main_df.sort_values("time").reset_index(drop=True))
    mf = _own_frame(main_df)
    spine = mf.index

    blocks = [pd.DataFrame(base, index=spine).add_prefix("m_")]
    names = list(blocks[0].columns)

    main_close = mf["close"].to_numpy()
    main_ret = mf["ret"].to_numpy()

    for name, edf in extras.items():
        ef = _own_frame(_ensure_dt(edf))
        ef = ef[~ef.index.duplicated(keep="last")]

        # reindex with forward fill: the extra instrument may be closed while the main one prints
        union = ef.index.union(spine)
        filled = ef.reindex(union).ffill().reindex(spine)

        # staleness in minutes: how long since this instrument last had a real print.
        # Without this the model cannot tell a live cross-asset reading from a carried-over one.
        real_mask = pd.Series(False, index=union)
        real_mask.loc[ef.index] = True
        real_mask = real_mask.reindex(spine)
        tt = pd.Series(spine.to_numpy(), index=spine)
        last_t = tt.where(real_mask.to_numpy()).ffill()
        age = ((tt - last_t).dt.total_seconds() / 60.0).fillna(240.0).clip(0.0, 240.0)

        g = pd.DataFrame({
            "ret": filled["ret"],
            "z": filled["z"],
            "dlogv": filled["dlogv"],
            "rng": filled["rng"],
            "body": filled["body"],
            "age": age,
        }).add_prefix(f"{name}_")

        # lead-lag: the point of a second instrument is that its move may come first
        for k in range(1, lags + 1):
            g[f"{name}_retlag{k}"] = g[f"{name}_ret"].shift(k)

        # level spread, z-scored: metals cointegrate over intraday horizons
        lr = np.log(np.maximum(main_close, 1e-9)) - np.log(
            np.maximum(filled["close"].to_numpy(), 1e-9))
        lrs = pd.Series(lr, index=spine)
        lrs = lrs.ffill().fillna(0.0)
        mu = lrs.rolling(spread_win, min_periods=60).mean()
        sd = lrs.rolling(spread_win, min_periods=60).std().replace(0, np.nan)
        g[f"{name}_spreadz"] = ((lrs - mu) / sd).replace(
            [np.inf, -np.inf], np.nan).fillna(0.0)

        # rolling correlation: regime indicator, tells the model when the pair is decoupled
        g[f"{name}_corr"] = pd.Series(main_ret, index=spine).rolling(
            corr_win, min_periods=60).corr(g[f"{name}_ret"]).fillna(0.0)

        g = g.replace([np.inf, -np.inf], np.nan).fillna(0.0).astype(np.float32)
        blocks.append(g)
        names += list(g.columns)

    X = pd.concat(blocks, axis=1).replace([np.inf, -np.inf], np.nan).fillna(0.0)
    return X.to_numpy(dtype=np.float32), spine, names
