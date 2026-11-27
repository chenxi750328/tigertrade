#!/usr/bin/env python3
"""probe_guard 的自证：四类事故各给「该拦」和「不该拦」两个样本。

★ 这是判据的自证，不是产品测试。
  每一类都必须是：
    · 红向样本：重现今晚真实犯过的那个错 ⇒ 守卫必须抛 ProbeNotApplied
    · 绿向样本：同一动作做对了 ⇒ 守卫必须放行
  只给红向，你不知道它是判据还是恒抛；只给绿向，你不知道它会不会拦。

用法：python3 scripts/selftest_probe_guard.py
退出码：0 全绿 / 3 有红项
"""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "web"))

from probe_guard import (ProbeNotApplied, require_file_changed,  # noqa: E402
                         require_patched, require_route, require_unique_anchor,
                         snapshot)


def _expect_block(label, fn):
    try:
        fn()
    except ProbeNotApplied as exc:
        return True, "%s：已拦下（%s）" % (label, str(exc)[:90])
    except Exception as exc:  # noqa: BLE001
        return False, "%s：抛了别的异常（%r）—— 守卫本身有问题" % (label, exc)
    return False, "%s：**没拦住** —— 静默通过，这正是今晚四次事故的形态" % label


def _expect_pass(label, fn):
    try:
        fn()
        return True, "%s：放行" % label
    except ProbeNotApplied as exc:
        return False, "%s：误拦（%s）" % (label, str(exc)[:90])


def main():
    results = []
    td = Path(tempfile.mkdtemp())
    probe = td / "mod.py"
    probe.write_text("A = '原文'\n", encoding="utf-8")

    # ---------- 事故② 注入未落盘：锚不存在，replace 静默无效 ----------
    before = snapshot(probe)
    src = probe.read_text(encoding="utf-8")
    src.replace("这个锚根本不存在", "新值")          # 静默无效的替换
    probe.write_text(src, encoding="utf-8")
    results.append(_expect_block("事故② · 该拦（锚不存在 ⇒ 文件没变）",
                                 lambda: require_file_changed(probe, before, "变异")))
    results.append(_expect_pass("事故② · 不该拦（锚存在 ⇒ 文件真变了）",
                                lambda: (probe.write_text("A = '改过了'\n", encoding="utf-8"),
                                         require_file_changed(probe, before, "变异"))))

    # ---------- 事故① 打桩打错对象 ----------
    import types
    mod = types.SimpleNamespace()
    mod.__name__ = "fake_positions_server"
    mod._order_enabled = lambda: (False, "cfg")
    mod._other_thing = lambda: "x"

    orig = mod._order_enabled
    mod._other_thing = lambda: "patched"          # 打错了对象
    results.append(_expect_block("事故① · 该拦（打桩打到别的属性）",
                                 lambda: require_patched(mod, "_order_enabled", orig, "演练")))
    orig = mod._order_enabled
    mod._order_enabled = lambda: (True, "drill")  # 打对了
    results.append(_expect_pass("事故① · 不该拦（打到目标属性）",
                                lambda: require_patched(mod, "_order_enabled", orig, "演练")))

    # ---------- 事故④ 锚不唯一（两个分支都有同一行） ----------
    two_branch = "def a():\n    x = f()\n    return x\ndef b():\n    x = f()\n    return x\n"
    one_branch = "def a():\n    x = f()\n    return x\n"
    results.append(_expect_block("事故④ · 该拦（同一行出现在两个分支）",
                                 lambda: require_unique_anchor(two_branch, "x = f()", "G8 插入")))
    results.append(_expect_block("事故④ · 该拦（锚根本不存在 ⇒ 静默无效那类）",
                                 lambda: require_unique_anchor(one_branch, "y = g()", "G8 插入")))
    results.append(_expect_pass("事故④ · 不该拦（唯一锚）",
                                lambda: require_unique_anchor(one_branch, "x = f()", "G8 插入")))

    # ---------- 事故③ 路由打错方法 ----------
    import positions_server as ps
    results.append(_expect_block("事故③ · 该拦（preview 用 POST 打）",
                                 lambda: require_route(ps, "/api/order/preview", "POST", "试算")))
    results.append(_expect_pass("事故③ · 不该拦（preview 用 GET 打）",
                                lambda: require_route(ps, "/api/order/preview", "GET", "试算")))
    results.append(_expect_pass("事故③ · 不该拦（/api/order 确实由 POST 处理）",
                                lambda: require_route(ps, "/api/order", "POST", "提交")))

    passed = sum(1 for ok, _ in results if ok)
    total = len(results)
    print("=== probe_guard 自证（三类事故 × 该拦/不该拦）===")
    for ok, detail in results:
        print("  [%s] %s" % ("PASS" if ok else "FAIL", detail))
    print("\n%d/%d 通过" % (passed, total))
    print("不判：产品行为是否正确（本脚本只判「探针有没有打到被测物上」）")
    return 0 if passed == total else 3


if __name__ == "__main__":
    sys.exit(main())
