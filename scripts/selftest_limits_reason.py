#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""G5a 原因断言的反例控制（AC3 / TSK-DEL-0482）。

问题：gate_order_limits.py 的 G5a「超过单笔上限必须拒绝」曾经是**假绿**——
      原实现捕获任何 OrderError 即 PASS，而占位符态下模块把一切拒绝，
      于是「因为占位符被拒」冒充了「因为超限被拒」，明细里明写着「仍是占位符」却报 PASS。

本脚本把那个状态做成**可复算的反例**，并同时证明修法有牙：

  反例态 = 判据读数值配置、被测模块读占位符（env 桥接被移除）
    变体 A（无原因断言）⇒ G5a 必须 PASS   ← 假绿，这是要被抓的东西
    变体 B（有原因断言）⇒ G5a 必须 FAIL   ← 断言参与判定，不是打印

两向都要成立才算通过：只证明 B 红，可能是 B 本来就红；
                        只证明 A 绿，正是假绿本身。

退出码：0 两向均符合预期 / 3 有方向不符（判据或被测物变了）/ 4 探针无效（锚点失效）/ 5 环境不可用
"""
import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GATE = ROOT / "scripts" / "gate_order_limits.py"
PY = sys.executable

# ---- 变异锚点（改一处即必须在此同步；锚点失效 ⇒ rc=4 而不是静默通过）----
BRIDGE = (
    '    if a.config and not placeholder_mode:\n'
    '        os.environ["TG_MAX_NOTIONAL"] = single\n'
    '        os.environ["TG_MAX_DAILY"] = daily\n'
)
REASON_NEW = (
    '                    _m = str(exc)\n'
    '                    _amt = "%.2f" % lim\n'
    '                    if _amt in _m:\n'
    '                        hi_ok, hi_m = True, "G5a 超限已拒绝（%s）" % _m\n'
    '                    else:\n'
    '                        hi_ok, hi_m = False, (\n'
    '                            "G5a 被拒但理由不含上限金额 %s ⇒ 不是超限拒绝（%s）" % (_amt, _m))\n'
)
REASON_OLD = '                    hi_ok, hi_m = True, "G5a 超限已拒绝（%s）" % exc\n'


def _run(cmd, cwd):
    p = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, timeout=600)
    return p.returncode, p.stdout + p.stderr


def _ratio(out):
    m = re.search(r"(\d+)/(\d+)\s*通过", out)
    return (int(m.group(1)), int(m.group(2))) if m else (None, None)


def _g5a(out):
    m = re.search(r"\[(PASS|FAIL)\]\s*G5a", out)
    return m.group(1) if m else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--meta", action="store_true",
                    help="复跑判据自身的反例：把变体 A 的预期故意写反，本次运行必须因此**不自洽**"
                         "（证明它是真的在判别，而不是恒过）。此模式不改任何文件。")
    a = ap.parse_args()

    if not GATE.exists():
        print("环境错：找不到 %s" % GATE)
        return 5
    src = GATE.read_text(encoding="utf-8")
    for name, anchor in (("BRIDGE", BRIDGE), ("REASON_NEW", REASON_NEW), ("REASON_OLD", REASON_OLD)):
        # REASON_OLD 只用于变体 A 的替换目标，不要求存在于当前源码
        if name == "REASON_OLD":
            continue
        if src.count(anchor) != 1:
            print("探针无效：锚点 %s 在 %s 中出现 %d 次（应恰为 1）" % (name, GATE, src.count(anchor)))
            return 4

    cfg = json.loads((ROOT / "config" / "order_limits.json").read_text(encoding="utf-8"))
    cfg["single_limit"] = 12345.67
    cfg["daily_limit"] = 23456.78

    tmp = Path(tempfile.mkdtemp(prefix="wt-g5a-"))
    wt = tmp / "wt"
    results = []
    try:
        rc, out = _run(["git", "-C", str(ROOT), "worktree", "add", str(wt), "HEAD", "--detach"], ROOT)
        if rc != 0:
            print("环境错：worktree 创建失败\n%s" % out[-400:])
            return 5
        cfgfile = tmp / "limits-num.json"
        cfgfile.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")

        g = wt / "scripts" / "gate_order_limits.py"
        # ★ 每个变体都从**原始副本**出发：否则变体 A 删掉的锚点会让变体 B 锚点失配
        #   （实测踩过：A 先把 REASON_NEW 换成 REASON_OLD，B 再找 REASON_NEW 就找不到了）。
        pristine = g.read_text(encoding="utf-8")

        def variant(label, strip_reason):
            s = pristine
            if s.count(BRIDGE) != 1:
                return None
            s = s.replace(BRIDGE, "", 1)          # 移除 env 桥接 ⇒ 复现反例态
            if strip_reason:
                if s.count(REASON_NEW) != 1:
                    return None
                s = s.replace(REASON_NEW, REASON_OLD, 1)   # 退回「任何异常即 PASS」
            g.write_text(s, encoding="utf-8")
            rc, out = _run([PY, "scripts/gate_order_limits.py", "--config", str(cfgfile)], wt)
            return rc, out

        # --meta：只用把 A 向的预期写反，judge 逻辑一个字不改 —— 若仍判"自洽"，说明它恒过
        _want_a = "FAIL" if a.meta else "PASS"
        for label, strip, want_g5a in (("A 无原因断言", True, _want_a), ("B 有原因断言", False, "FAIL")):
            r = variant(label, strip)
            if r is None:
                print("探针无效：变体 %s 的锚点失配" % label)
                return 4
            rc, out = r
            got = _g5a(out)
            ok_n, tot = _ratio(out)
            ok = (got == want_g5a)
            results.append((ok, label, got, want_g5a, ok_n, tot, rc))
            print("%s 变体 %s：G5a=%-4s（要求 %s）｜%s/%s 通过｜rc=%d" % (
                "[PASS]" if ok else "[FAIL]", label, got, want_g5a, ok_n, tot, rc))
            if got != want_g5a:
                for ln in out.splitlines():
                    if "G5a" in ln:
                        print("        %s" % ln.strip()[:150])
    finally:
        subprocess.run(["git", "-C", str(ROOT), "worktree", "remove", str(wt), "--force"],
                       capture_output=True, text=True)
        for p in sorted(tmp.rglob("*"), reverse=True):
            try:
                p.unlink() if p.is_file() else p.rmdir()
            except OSError:
                pass
        try:
            tmp.rmdir()
        except OSError:
            pass

    bad = [r for r in results if not r[0]]
    print()
    if a.meta:
        # meta 期望的恰恰是"不自洽"：预期被写反后仍报自洽 ⇒ 判别逻辑恒过 ⇒ 判据无效
        if bad:
            print("结论(meta)：预期写反后已不自洽 %d/2 符合预期 ⇒ 判别有效（此红即通过）"
                  % (2 - len(bad)))
            return 0
        print("结论(meta)：预期写反后仍报自洽 ⇒ **判别恒过，判据无效**")
        return 3
    if bad:
        print("结论：两向不自洽 —— 假绿没被抓到，或断言没牙。%d/2 符合预期" % (2 - len(bad)))
        return 3
    print("结论：两向自洽 —— 反例态下无断言时假绿(PASS)，有断言时变红(FAIL)。2/2")
    return 0


if __name__ == "__main__":
    sys.exit(main())
