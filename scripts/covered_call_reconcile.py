#!/usr/bin/env python3
"""Reconciliation gate in front of any covered-call P&L number.

Why this exists: the covered-call post-mortem produced four different answers in one session
(-78,874 / -48,535 / -71,002 / +17,785) and every one of them was wrong for the same root cause
-- the order history was incomplete, so the reconstructed position never returned to zero.
The lesson is mechanical, not analytical: **never report P&L from a fill set that does not
reconcile.** This script makes that a hard gate instead of a good intention.

Gate (both must hold, else exit 3 and print nothing):
  G1  every futures contract month nets to zero contracts (or equals the live position)
  G2  every option contract nets to zero contracts (or equals the live position)

Only when the gate passes does it compute segment P&L. A green run is the precondition for a
number; a red run means "I do not know", which is the honest answer.

Usage:
  python3 scripts/covered_call_reconcile.py --fills /tmp/gl_full.json
  python3 scripts/covered_call_reconcile.py --fills /tmp/gl_full.json --live
  python3 scripts/covered_call_reconcile.py --fills /tmp/gl_full.json --check-only
"""
import argparse
import calendar
import collections
import datetime
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

EXIT_UNRECONCILED = 3


def exp_iso(exp):
    """Normalise an expiry to ISO. Futures arrive as YYYYMM, options as YYYYMMDD."""
    e = str(exp)
    if len(e) == 8:
        return f"{e[:4]}-{e[4:6]}-{e[6:8]}"
    if len(e) == 6:
        y, m = int(e[:4]), int(e[4:6])
        return f"{y}-{m:02d}-{calendar.monthrange(y, m)[1]:02d}"
    return "9999-12-31"


def load_fills(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    fut = data.get("fut") or []
    opt = data.get("opt") or []
    return fut, opt


def net_positions(fut, opt):
    fp = collections.defaultdict(float)
    for r in fut:
        fp[r["exp"]] += r["qty"] if r["side"] == "BUY" else -r["qty"]
    op = collections.defaultdict(float)
    for r in opt:
        key = (float(r["K"]), str(r["exp"]), r.get("right") or "")
        op[key] += r["qty"] if r["side"] == "BUY" else -r["qty"]
    return ({k: v for k, v in fp.items() if abs(v) > 1e-9},
            {k: v for k, v in op.items() if abs(v) > 1e-9})


def live_positions():
    """Live positions from the broker. Returns (futures_by_month, options_by_contract)."""
    import urllib3
    import warnings

    warnings.filterwarnings("ignore")
    import tigeropen.common.util.web_utils as wu

    wu.http_pool = urllib3.ProxyManager(
        "http://172.28.16.1:7890", timeout=urllib3.Timeout(connect=10, read=45))
    from tigeropen.tiger_open_config import TigerOpenClientConfig
    from tigeropen.trade.trade_client import TradeClient

    tc = TradeClient(TigerOpenClientConfig(props_path="/home/cx/openapicfg_dem"))
    fp, op = collections.defaultdict(float), collections.defaultdict(float)
    for p in tc.get_positions(account="683505"):
        c = getattr(p, "contract", None)
        sec = str(getattr(c, "sec_type", "") or "")
        q = float(getattr(p, "quantity", 0) or 0)
        if abs(q) < 1e-9:
            continue
        exp = str(getattr(c, "expiry", "") or "")
        if "FUT" in sec:
            fp[exp[:6]] += q
        elif "OPT" in sec:
            op[(float(getattr(c, "strike", 0) or 0), exp,
                str(getattr(c, "right", "") or ""))] += q
    return dict(fp), dict(op)


def gate(fut, opt, check_live=False):
    fp, op = net_positions(fut, opt)
    problems = []
    live_f, live_o = ({}, {})
    if check_live:
        live_f, live_o = live_positions()
    for k, v in sorted(fp.items()):
        live = live_f.get(k, 0.0)
        if abs(v - live) > 1e-9:
            problems.append(f"期货 MGC{k} 净 {v:+.0f} 手，实时 {live:+.0f} 手")
    for k, v in sorted(op.items()):
        live = live_o.get(k, 0.0)
        if abs(v - live) > 1e-9:
            problems.append(f"期权 K{k[0]:.0f}/{k[1]} {k[2]} 净 {v:+.0f} 张，实时 {live:+.0f} 张")
    for k, v in sorted(live_f.items()):
        if abs(v) > 1e-9 and k not in fp:
            problems.append(f"实时有期货 MGC{k} {v:+.0f} 手，成交里没有")
    for k, v in sorted(live_o.items()):
        if abs(v) > 1e-9 and k not in op:
            problems.append(f"实时有期权 K{k[0]:.0f}/{k[1]} {k[2]} {v:+.0f} 张，成交里没有")
    return problems, fp, op


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fills", required=True, help="JSON with {'fut': [...], 'opt': [...]}")
    ap.add_argument("--live", action="store_true", help="also compare against live positions")
    ap.add_argument("--check-only", action="store_true", help="run the gate, skip P&L")
    a = ap.parse_args()
    fut, opt = load_fills(a.fills)
    print(f"成交：期货 {len(fut)} 笔，期权 {len(opt)} 笔"
          + ("（含实时对账）" if a.live else ""))
    problems, fp, op = gate(fut, opt, check_live=a.live)
    if problems:
        print(f"\nGATE RED —— 拒绝出数（{len(problems)} 处对不平）")
        for p in problems:
            print(f"  - {p}")
        print("\n结论：这份成交数据不完整，任何盈亏数字都不可信。")
        print("下一步：拿到券商完整成交明细后再跑本脚本，绿了才有资格出数。")
        return EXIT_UNRECONCILED
    print("\nGATE GREEN —— 成交对平零，可以出数")
    if not a.check_only:
        print("（分段盈亏待成交源确认后接在此处；本脚本先只负责挡住不可信的数）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
