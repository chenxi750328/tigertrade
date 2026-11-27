#!/usr/bin/env python3
"""台账自洽性判据：字段之间是否矛盾（不是单字段是否合法）。

来历（VP 2026-11-27 22:13 第 318 条）：
  「单字段各自合法、合起来是谎」—— 回执门只查 status 是不是 done，不查 status 与 finished_at 是否一致。
  我自己的回执就出现过 `status=partial` + `finished_at=2026-11-27T15:41`。

本脚本用**差分断言**（等价式，两向都拦）而不是单向蕴含：
  只写 `if done then finished_at` 只拦一向，另一向（有结束时刻却没标记完成）照样漏。
  本次要查的正是另一向。

判据（每条都是等价式 ⟺，两向都验）：
  E1 result=="placed"     ⟺ order_id 非空
  E2 result=="rejected"   ⟺ error 非空
  E3 mode=="preview"      ⟺ result ∈ {previewed, rejected}
  E4 mode=="submit"       ⟺ result ∈ {placed, rejected}
  E5 ts 晚于 AC6 落地时刻 ⇒ who 非空且 reason 非空（**时间分界的单向规则**）

E5 为什么带时间分界而不是全表统一：
  台账 append-only，历史行不许改（红线）。AC6（commit 9cef9b1）之前写的行本来就没有 who/reason，
  要求全表合规等于要求改写历史。所以判据只能要求「新行合规」——
  这不是放宽，是把红线允许的范围和环境允许的范围对齐。

本判据**只读**，不写台账。

用法：python3 scripts/audit_ledger_consistency.py [--ledger PATH] [--json]
退出码：0 全绿 / 3 有矛盾 / 4 环境错
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LEDGER = ROOT / "web" / ".orders.jsonl"

# AC6（补 reason 与 who）落地时刻。之前写入的行不受 E5 约束，之后的行必须合规。
AC6_LANDED = "2026-11-27T00:00:00"


def _rows(path):
    out = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            out.append((i, json.loads(line)))
        except Exception as exc:  # noqa: BLE001
            out.append((i, {"__bad_json__": str(exc)}))
    return out


def check(rows):
    res = []

    def eq(name, cond, detail):
        res.append((cond, name, detail))

    # E1 placed ⟺ order_id 非空（两向）
    bad = [(i, r) for i, r in rows if "__bad_json__" not in r
           and bool(r.get("result") == "placed") != bool(r.get("order_id"))]
    eq("E1 result==placed ⟺ order_id 非空（两向）", not bad,
       "违例 %d 行 %s" % (len(bad), [(i, r.get("result"), r.get("order_id")) for i, r in bad[:3]]))

    # E2 rejected ⟺ error 非空（两向）
    bad = [(i, r) for i, r in rows if "__bad_json__" not in r
           and bool(r.get("result") == "rejected") != bool(r.get("error"))]
    eq("E2 result==rejected ⟺ error 非空（两向）", not bad,
       "违例 %d 行 %s" % (len(bad), [(i, r.get("result"), r.get("error")) for i, r in bad[:3]]))

    # E3/E4 mode ⟹ result 取值域（**单向**）。
    # ★ 这里不能用等价式：`rejected` 同时属于 preview 与 submit 两个取值域，
    #   所以「mode==preview」与「result∈{previewed,rejected}」之间不是双射。
    #   我第一版写成 ⟺，结果把 4 条合法的 preview-rejected 判成违例 —— 是判据错，不是数据错。
    #   判據：等价式只在关系确实双射时成立；把「差分断言」当万能药同样会造出假红。
    for mode, allowed in (("preview", {"previewed", "rejected"}),
                          ("submit", {"placed", "rejected"})):
        bad = [(i, r) for i, r in rows if "__bad_json__" not in r
               and r.get("mode") == mode and r.get("result") not in allowed]
        eq("E%d mode==%s ⟹ result ∈ %s（单向，因 rejected 为两域共有）"
           % (3 if mode == "preview" else 4, mode, sorted(allowed)), not bad,
           "违例 %d 行 %s" % (len(bad), [(i, r.get("mode"), r.get("result")) for i, r in bad[:3]]))

    # E3b 反向只在真正双射处成立：previewed 只可能来自 preview
    bad = [(i, r) for i, r in rows if "__bad_json__" not in r
           and r.get("result") == "previewed" and r.get("mode") != "preview"]
    eq("E3b result==previewed ⟹ mode==preview（此向确实双射）", not bad,
       "违例 %d 行 %s" % (len(bad), [(i, r.get("mode"), r.get("result")) for i, r in bad[:3]]))

    # E5 时间分界的单向规则：新行必须带 who + reason
    new_rows = [(i, r) for i, r in rows if "__bad_json__" not in r
                and str(r.get("ts", "")) >= AC6_LANDED]
    missing = [(i, r) for i, r in new_rows if not r.get("who") or not r.get("reason")]
    eq("E5 ts≥%s ⇒ who 与 reason 都必须非空" % AC6_LANDED, not missing,
       "符合时间分界的 %d 行中缺字段 %d 行 %s"
       % (len(new_rows), len(missing), [(i, r.get("result")) for i, r in missing[:3]]))

    # E6 「记录残缺」与「事实残缺」必须分开判 —— 二者字面形状相同，只有元信息能区分。
    #   键不存在 ⇒ 记录残缺：写入路径当时没有这个字段（schema 未覆盖）。
    #   键存在但为空 ⇒ 事实残缺 or 写入未取到：字段有位置但没值。
    # 对历史行这只作**观测**（append-only 不许改历史）；对新行合入 E5 的诊断文案。
    lack_key = [(i, r) for i, r in rows if "__bad_json__" not in r
                and ("who" not in r or "reason" not in r)]
    null_val = [(i, r) for i, r in rows if "__bad_json__" not in r
                and "who" in r and "reason" in r and (not r.get("who") or not r.get("reason"))]

    # E7 条件性字段的出现必须与行类型严格对应（两向）。
    # ★ 为什么需要：raw count 会骗人。`error 5/10`、`notional 5/10` 看着像"缺了一半"，
    #   实测缺失恰好落在**不该有这两个字段的行**上：error 只属于 rejected，
    #   notional 只属于非 rejected。所以 5/10 不是缺陷，是**完全正确**。
    #   ⇒ 判據：数字必须自带「这算不算问题」的标注；判据化之后，5/10 就从"可疑"变成"证毕"。
    # ★ 每条判据都输出「应有 / 实有」两列。
    #   理由（2026-11-27 我自己撞出来的 bug）：统计块写成 `f in (行号, dict)` 恒为 False ⇒ 全部显示 0/10，
    #   而 who/reason 本来就该是 0 ⇒ **bug 与真值在若干项上重合，被掩护了**。
    #   旧输出只有「实测」一列，所以"0 与 0 相等"这件事没人能看见。
    #   加上「应有」列之后，`error 应有 5 / 实有 0` 一眼就是矛盾 —— 不需要人记得去怀疑。
    for field, pred, desc in (
            ("error", lambda r: r.get("result") == "rejected", "result==rejected"),
            ("notional", lambda r: r.get("result") != "rejected", "result!=rejected"),
            ("is_pass", lambda r: r.get("result") == "previewed", "result==previewed"),
    ):
        ok_rows = [(i, r) for i, r in rows if "__bad_json__" not in r]
        should = sum(1 for _i, r in ok_rows if pred(r))          # 应有：由谓词独立算出
        actual = sum(1 for _i, r in ok_rows if field in r)       # 实有：由键存在性算出
        bad = [(i, r.get("result"), field in r) for i, r in ok_rows if (field in r) != pred(r)]
        eq("E7 %s 键存在 ⟺ %s（两向）" % (field, desc), not bad,
           "应有 %d / 实有 %d ｜违例 %d 行 %s" % (should, actual, len(bad), bad[:3]))

    # 观测项（不计入判据）：历史行缺 who/reason 的规模 —— 说明 AC6 只覆盖新行
    hist = [(i, r) for i, r in rows if "__bad_json__" not in r
            and str(r.get("ts", "")) < AC6_LANDED and (not r.get("who") or not r.get("reason"))]
    return res, len(hist), len(rows), lack_key, null_val


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ledger", default=str(DEFAULT_LEDGER))
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    path = Path(a.ledger)
    if not path.exists():
        print("环境错：找不到台账 %s" % path)
        return 4

    rows = _rows(path)
    results, hist, total, lack_key, null_val = check(rows)
    bad_json = [i for i, r in rows if "__bad_json__" in r]
    passed = sum(1 for ok, _, _ in results if ok)
    if a.json:
        print(json.dumps({"passed": passed, "total": len(results),
                          "items": [{"ok": o, "name": n, "detail": d} for o, n, d in results],
                          "history_rows_without_fields": hist, "rows": total},
                         ensure_ascii=False, indent=2))
    else:
        print("=== 台账自洽性（差分断言，只读）===")
        print("台账 %s：%d 行（JSON 非法 %d 行）" % (path, total, len(bad_json)))
        for ok, name, detail in results:
            print("  [%s] %s\n         %s" % ("PASS" if ok else "FAIL", name, detail))
        print("\n%d/%d 通过" % (passed, len(results)))
        print("观测（不计判据）：AC6 之前的历史行中缺 who/reason 的有 %d 行 —— "
              "台账 append-only，不改写历史，故 E5 只约束新行" % hist)
        print("  其中【记录残缺】%d 行（连 who/reason 键都不存在 ⇒ 写入路径当时没有这两个字段）"
              % len(lack_key))
        print("  其中【事实残缺】%d 行（键存在但为空 ⇒ 有位置没值）" % len(null_val))
        print("  ⇒ 两者字面形状相同，只有元信息（键在不在）能区分；"
              "把前者说成「当时不知道是谁」是错的定性。")
        print("  按字段看「缺得算不算问题」（E7 已把条件性字段判成证毕，下面的 raw count 不作缺陷读）：")
        _ok = [(i, r) for i, r in rows if "__bad_json__" not in r]
        for f, pred, why in (
                ("error", lambda r: r.get("result") == "rejected", "条件性：只属 rejected"),
                ("notional", lambda r: r.get("result") != "rejected", "条件性：只属非 rejected"),
                ("is_pass", lambda r: r.get("result") == "previewed", "条件性：只属 previewed"),
                ("order_id", lambda r: r.get("result") == "placed", "条件性：只属 placed"),
                ("who", lambda r: True, "**无条件应有** ⇒ 全缺=记录残缺，E5 约束新行"),
                ("reason", lambda r: True, "**无条件应有** ⇒ 全缺=记录残缺，E5 约束新行")):
            should = sum(1 for _i, r in _ok if pred(r))
            actual = sum(1 for _i, r in _ok if f in r)
            mark = "" if should == actual else "  ← 应有≠实有，矛盾"
            print("    %-9s 应有 %2d / 实有 %2d  %s%s" % (f, should, actual, why, mark))
        print("不判：金额是否合理、是否有重复下单、券商侧状态")
    return 0 if passed == len(results) else 3


if __name__ == "__main__":
    sys.exit(main())
