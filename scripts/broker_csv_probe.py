#!/usr/bin/env python3
"""Probe an unknown broker CSV and report what can be mapped -- without computing anything.

Why: the covered-call post-mortem is blocked on a broker trade-detail export whose column
layout nobody has seen yet. Guessing field names silently is how a P&L script produces a
confident wrong number, so this step is deliberately dumb: it reports what it found, what it
could not find, and refuses to interpret price/qty semantics beyond naming candidates.

It never computes P&L. Its only job is to answer "can this file feed the reconciliation gate,
and with which columns".

Usage:
  python3 scripts/broker_csv_probe.py --csv /path/to/trades.csv
  python3 scripts/broker_csv_probe.py --csv trades.csv --json
  python3 scripts/broker_csv_probe.py --csv trades.csv --delimiter ';' --encoding gbk

Exit codes: 0 = all required fields mapped, 2 = something required is missing.
"""
import argparse
import csv
import io
import json
import re
import sys
from pathlib import Path

REQUIRED = {
    "time": [r"成交时间", r"成交日期", r"委托时间", r"日期", r"时间", r"trade_?time", r"trade_?date",
             r"\bdate\b", r"\btime\b", r"filled_?at", r"execution_?time"],
    "symbol": [r"证券代码", r"代码", r"标的", r"合约", r"symbol", r"ticker", r"contract", r"underlying"],
    "side": [r"买卖", r"^方向", r"业务名称", r"buy\W?sell", r"b\W?s", r"^side$", r"side",
             r"action", r"direction", r"交易类型", r"开平"],
    "qty": [r"成交数量", r"数量", r"手数", r"张数", r"qty", r"quantity", r"shares", r"volume", r"filled_?qty"],
    "price": [r"成交价格", r"成交价", r"价格", r"均价", r"price", r"fill_?price", r"avg_?price", r"traded_?price"],
}
OPTIONAL = {
    "expiry": [r"到期日", r"行权日", r"expiry", r"expiration", r"exp_?date", r"maturity"],
    "strike": [r"行权价", r"执行价", r"strike"],
    "right": [r"期权类型", r"看涨看跌", r"认购认沽", r"right", r"call_?put", r"cp", r"type"],
    "fees": [r"手续费", r"佣金", r"费用", r"fee", r"commission"],
    "currency": [r"币种", r"货币", r"currency", r"ccy"],
}

SIDE_TOKENS = {
    "buy": ["买", "买入", "buy", "b", "long", "开多", "认购", "BOT"],
    "sell": ["卖", "卖出", "sell", "s", "short", "开空", "认沽", "SLD"],
}


def sniff(path, encoding=None, delimiter=None):
    """Detect encoding and delimiter, return (text, encoding, delimiter, header, rows)."""
    raw = Path(path).read_bytes()
    if encoding:
        text = raw.decode(encoding, errors="replace")
    else:
        for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030", "latin-1"):
            try:
                text = raw.decode(enc)
                encoding = enc
                break
            except UnicodeDecodeError:
                continue
        else:
            text, encoding = raw.decode("latin-1", errors="replace"), "latin-1"
    if not delimiter:
        head = text[:8192]
        counts = {c: head.count(c) for c in (",", ";", "\t", "|")}
        delimiter = max(counts, key=counts.get) if counts else ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows = [r for r in reader if any(str(c).strip() for c in r)]
    if not rows:
        return text, encoding, delimiter, [], []
    return text, encoding, delimiter, rows[0], rows[1:]


def score_column(name, patterns):
    n = str(name).strip().lower()
    for i, pat in enumerate(patterns):
        if re.search(pat, n, re.I):
            return len(patterns) - i          # earlier pattern = stronger evidence
    return 0


def map_columns(header):
    mapped, confidence = {}, {}
    used = set()
    for field, patterns in list(REQUIRED.items()) + list(OPTIONAL.items()):
        best, best_score = None, 0
        for idx, col in enumerate(header):
            if idx in used:
                continue
            s = score_column(col, patterns)
            if s > best_score:
                best, best_score = idx, s
        if best is not None:
            mapped[field] = {"index": best, "column": header[best], "score": best_score}
            used.add(best)
            confidence[field] = "strong" if best_score >= len(patterns) - 2 else "weak"
    return mapped, confidence


def side_values(rows, idx, limit=400):
    vals = {}
    for r in rows[:limit]:
        if idx < len(r):
            v = str(r[idx]).strip()
            if v:
                vals[v] = vals.get(v, 0) + 1
    return dict(sorted(vals.items(), key=lambda kv: -kv[1])[:12])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True)
    ap.add_argument("--encoding", default=None)
    ap.add_argument("--delimiter", default=None)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    if not Path(a.csv).exists():
        print(f"文件不存在: {a.csv}")
        return 2

    text, encoding, delimiter, header, rows = sniff(a.csv, a.encoding, a.delimiter)
    mapped, confidence = map_columns(header)
    missing = [f for f in REQUIRED if f not in mapped]

    report = {
        "file": a.csv,
        "size_bytes": Path(a.csv).stat().st_size,
        "encoding": encoding,
        "delimiter": repr(delimiter),
        "columns": header,
        "data_rows": len(rows),
        "mapped": mapped,
        "confidence": confidence,
        "missing_required": missing,
        "optional_found": [f for f in OPTIONAL if f in mapped],
    }
    if "side" in mapped:
        report["side_values"] = side_values(rows, mapped["side"]["index"])
    if "time" in mapped:
        idx = mapped["time"]["index"]
        stamps = [r[idx] for r in rows[:5000] if idx < len(r) and str(r[idx]).strip()]
        if stamps:
            report["time_first"] = stamps[0]
            report["time_last"] = stamps[-1]

    if a.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(f"文件 {a.csv}  ({report['size_bytes']:,} 字节)")
        print(f"编码 {encoding}   分隔符 {report['delimiter']}   数据行 {len(rows):,}")
        print(f"列({len(header)}): {', '.join(str(c) for c in header[:18])}"
              + (" …" if len(header) > 18 else ""))
        print("\n字段映射：")
        for field in list(REQUIRED) + list(OPTIONAL):
            if field in mapped:
                m = mapped[field]
                tag = "必需" if field in REQUIRED else "可选"
                print(f"  [{tag}] {field:<8} ← 列[{m['index']}] {m['column']!r}  ({confidence[field]})")
        if missing:
            print(f"\n缺少必需字段: {', '.join(missing)}")
        if report.get("side_values"):
            print(f"\n买卖方向取值: {report['side_values']}")
        if "time_first" in report:
            print(f"时间范围: {report['time_first']} → {report['time_last']}")
        print("\n结论：" + ("可以喂给对账门禁" if not missing else "不能直接用，需要补字段或换导出方式"))
        print("（本脚本只做字段识别，不计算任何盈亏）")

    return 0 if not missing else 2


if __name__ == "__main__":
    sys.exit(main())
