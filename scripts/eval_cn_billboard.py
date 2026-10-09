"""Follow billboard net buying on the session after the list can be traded.

The list is known after the close. D1 is the next close-to-close move, which
starts at that same close, so it is not the entry. The traded return is the
close-to-close move from the next session to the one after, taken out of the
cumulative two-day field. Positive buy-minus-sell is long. One row per name
and day, the print with the largest buy plus sell. Gross exposure 1, 10bp
round trip. The gate is the excess over buying every listed name the same way.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

SRC = Path.home() / "trading_data/cn/billboard.csv"
OUT = Path(__file__).resolve().parents[1] / "models/cn_billboard.json"
COST = 0.0010


def summarize(net):
    net = net.dropna()
    if len(net) < 5:
        return {"days": int(len(net))}
    eq = (1.0 + net).cumprod()
    peak = eq.cummax()
    months = net.resample("ME").sum()
    up, down = net[net > 0], net[net < 0]
    return {
        "days": int(len(net)),
        "start": str(net.index.min().date()),
        "end": str(net.index.max().date()),
        "net_bps": float(net.mean() * 1e4),
        "geo_month_pct": float(eq.iloc[-1] ** (1.0 / max(1, len(months))) - 1.0) * 100.0,
        "sharpe": float(net.mean() / net.std() * np.sqrt(252)) if net.std() > 0 else 0.0,
        "max_dd": float((eq / peak - 1.0).min()),
        "win": float((net > 0).mean()),
        "payoff": float(up.mean() / abs(down.mean())) if len(up) and len(down) else 0.0,
    }


def main():
    raw = pd.read_csv(SRC, dtype={"SECURITY_CODE": str})
    raw["day"] = pd.to_datetime(raw["TRADE_DATE"])
    raw["turnover"] = raw["BILLBOARD_BUY_AMT"].fillna(0) + raw["BILLBOARD_SELL_AMT"].fillna(0)
    raw = raw.dropna(subset=["D1_CLOSE_ADJCHRATE", "D2_CLOSE_ADJCHRATE"])
    raw = raw.sort_values("turnover").drop_duplicates(["day", "SECURITY_CODE"], keep="last")
    d1 = raw["D1_CLOSE_ADJCHRATE"] / 100.0
    d2 = raw["D2_CLOSE_ADJCHRATE"] / 100.0
    raw["ret"] = (1.0 + d2) / (1.0 + d1) - 1.0
    raw = raw[raw["ret"].abs() <= 0.15]
    raw["net_buy"] = raw["BILLBOARD_BUY_AMT"].fillna(0) - raw["BILLBOARD_SELL_AMT"].fillna(0)
    raw = raw[raw["net_buy"] != 0]
    raw["side"] = np.sign(raw["net_buy"])
    # Entry is the next session's close. A buy cannot fill a limit-up close,
    # and a short cannot fill a limit-down close. Cutoffs sit just inside the
    # board limit so a rounded print still counts as locked.
    code = raw["SECURITY_CODE"].str.zfill(6)
    prefix = code.str[:3]
    limit = pd.Series(0.095, index=raw.index)
    limit = limit.mask(prefix.isin(["300", "301", "688", "689"]), 0.19)
    limit = limit.mask(code.str[:2].isin(["83", "87", "43", "92"]), 0.29)
    entry = raw["D1_CLOSE_ADJCHRATE"] / 100.0
    raw["locked"] = ((raw["side"] > 0) & (entry >= limit)) | ((raw["side"] < 0) & (entry <= -limit))

    def book(frame):
        daily = []
        base = []
        for day, g in frame.groupby("day"):
            if g["side"].abs().sum() == 0:
                continue
            w = g["side"] / g["side"].abs().sum()
            strat = float((w * g["ret"]).sum() - COST)
            blind = float(g["ret"].mean() - COST)
            daily.append((day, strat))
            base.append((day, blind))
        return pd.Series(dict(daily)).sort_index(), pd.Series(dict(base)).sort_index()

    net, basket = book(raw)
    exe_net, _exe_basket = book(raw.loc[~raw["locked"]])
    excess = net - basket
    stats = summarize(net)
    ex = summarize(excess)
    executable = summarize(exe_net)

    def gate(stats_row):
        out = {
            "month_gt_5": stats_row["geo_month_pct"] > 5,
            "month_gt_1_5": stats_row["geo_month_pct"] > 1.5,
            "sharpe_gt_2": stats_row["sharpe"] > 2,
            "dd_lt_10": stats_row["max_dd"] > -0.10,
            "win_gt_60": stats_row["win"] > 0.60,
            "payoff_gt_2": stats_row["payoff"] > 2,
        }
        out["joint"] = all(out[k] for k in ("month_gt_5", "sharpe_gt_2", "dd_lt_10", "win_gt_60", "payoff_gt_2"))
        return out

    result = {
        "rule": "One billboard print per name, largest buy+sell. Long if buy>sell. Earn the close-to-close return from the next session to the one after. Gross 1, 10bp round trip.",
        "sign": "follow_net_buy",
        "names": int(raw["SECURITY_CODE"].nunique()),
        "events": int(len(raw)),
        "strategy": stats,
        "excess_over_all_listed": ex,
        "all_listed": summarize(basket),
        "corr_with_all_listed": float(net.corr(basket)),
        "executable_entry": {
            "note": "Entry is the next session's close. A long is removed when that close is at the board's limit-up, and a short when it is at the limit-down. The unfilled strategy assumes those closes fill. This book is A-shares, so it does not change the commodity segment.",
            "locked_frac": float(raw["locked"].mean()),
            "counts_as_commodity_nav": False,
            **executable,
            "joint": gate(executable)["joint"],
        },
        "gates": gate(executable),
    }
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({
        "events": result["events"],
        "locked_frac": result["executable_entry"]["locked_frac"],
        "unfilled_month": stats["geo_month_pct"],
        "executable": executable,
        "gates": result["gates"],
    }, indent=2))


if __name__ == "__main__":
    main()
