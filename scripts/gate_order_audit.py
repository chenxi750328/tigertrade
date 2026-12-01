#!/usr/bin/env python3
"""TSK-DEL-0482 · AC6 审计台账门禁

AC6 要求：每笔下单（含失败）写审计台账 who/what/qty/price/ts/result/reason；
补充判据：①新增 reason 且与 error 语义不同（失败时两者都要有，不得互相顶替）
②新增 who（操作者身份，不是 mode/会话 id 顶替）③rec 由调用点构造
③.1 每个 _audit 调用点的 rec 键并集必须含 reason 与 who（调用点数量是动态量，不写死）
③.2 未登录路径 who 取字面量 anonymous ③.3 失败单 reason 与 error 表达式不同（AST 比较）
④两向自证：成功单与失败单各一条真实台账行

本判据**不判**什么（AC ⑧ 要求自报）：
  - 不判 who 是不是「真人」：本页是单密码 + 用户名 Cookie，同一个人可用多个用户名登录
  - 不判台账是否被外部篡改（append-only 由文件系统层保证，不在本脚本范围）
  - 不判券商侧真实受理（全程 _tc 打桩）
  - 不判 AC5 的开关三态（那是 gate_order_switch.py 的范围）

用法：python3 scripts/gate_order_audit.py [--json]
退出码：0 全绿 / 3 有红项 / 4 环境错
"""
import argparse
import ast
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
SRV = WEB / "positions_server.py"


class FakeTC:
    def get_contract(self, *a, **k):
        class C:
            symbol = "GLD"
            market = "US"
        return C()

    def preview_order(self, order):
        return {"is_pass": True, "message": "", "commission": 1.0, "commission_currency": "USD"}

    def place_order(self, order):
        return "TEST-ORDER-STUB-0001"


def _dict_keys(node):
    if isinstance(node, ast.Dict):
        return {k.value for k in node.keys
                if isinstance(k, ast.Constant) and isinstance(k.value, str)}
    return set()


def _trace_rec(fn):
    """在函数内追踪 rec 的键并集：初始赋值 + 所有 rec.update({...})。"""
    keys = set()
    for n in ast.walk(fn):
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name) and t.id == "rec":
                    keys |= _dict_keys(n.value)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) \
                and n.func.attr == "update" and isinstance(n.func.value, ast.Name) \
                and n.func.value.id == "rec":
            for a in n.args:
                keys |= _dict_keys(a)
    return keys


def _static_checks():
    src = SRV.read_text(encoding="utf-8")
    tree = ast.parse(src)
    out = []

    sites = []
    for fn in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
        for n in ast.walk(fn):
            if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "_audit":
                if n.args and isinstance(n.args[0], ast.Name) and n.args[0].id == "rec":
                    sites.append((fn.name, _trace_rec(fn), "traced"))
                elif n.args and isinstance(n.args[0], ast.Dict):
                    sites.append((fn.name, _dict_keys(n.args[0]), "inline"))

    bad = [(name, sorted(k)) for name, k, _ in sites if not {"reason", "who"} <= k]
    out.append((len(sites) > 0 and not bad,
                "B1 每个 _audit 调用点的 rec 都含 reason 与 who",
                "调用点 %d 个（动态计数，不写死）：%s。缺失项：%s"
                % (len(sites), [n for n, _, _ in sites], bad or "无")))

    # B2 未登录路径 who == 字面量 anonymous
    anon_ok = False
    for name, keys, kind in sites:
        pass
    for fn in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
        for n in ast.walk(fn):
            if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "_audit":
                for a in n.args:
                    if isinstance(a, ast.Dict):
                        pairs = {k.value: v for k, v in zip(a.keys, a.values)
                                 if isinstance(k, ast.Constant)}
                        if "who" in pairs and isinstance(pairs["who"], ast.Constant) \
                                and pairs["who"].value == "anonymous":
                            anon_ok = True
    out.append((anon_ok, "B2 未登录路径 who 取字面量 anonymous",
                "已找到 who=\"anonymous\" 的内联审计字典" if anon_ok
                else "未登录路径没有留痕，或 who 不是字面量 anonymous"))

    # B3 失败单 reason 与 error 表达式不同（AST 比较）
    diff_ok, detail = True, []
    for fn in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
        ups = [n for n in ast.walk(fn)
               if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
               and n.func.attr == "update" and isinstance(n.func.value, ast.Name)
               and n.func.value.id == "rec"]
        for u in ups:
            for a in u.args:
                if not isinstance(a, ast.Dict):
                    continue
                pairs = {k.value: v for k, v in zip(a.keys, a.values) if isinstance(k, ast.Constant)}
                if "reason" in pairs and "error" in pairs:
                    same = ast.dump(pairs["reason"]) == ast.dump(pairs["error"])
                    if same:
                        diff_ok = False
                        detail.append("失败单 reason 与 error 是同一表达式，互相顶替")
                    else:
                        detail.append("reason 与 error 表达式不同")
    out.append((diff_ok, "B3 失败单 reason 与 error 表达式不同",
                "；".join(detail) or "未找到同时带 reason 与 error 的审计字典"))

    # B6 穷尽性：AST 枚举全仓每个 raise OrderError(...) 的字面量模板，逐个喂给 _reason_of，
    # 必须不落 rejected_other。新增抛出点 ⇒ 当天就红，逼着补规则（数字不写死）
    #
    # ★ 反缺席绿（2026-11-28 加）：本判据曾用硬编码字符串 "OrderError" 做过滤，且通过条件是
    #   `not unmatched and not unresolved` ⇒ 一旦被测物把类名改掉，枚举到 0 个模板也照样 PASS
    #   （实测：改名后 30 → 0 个模板，unmatched/unresolved 皆空 ⇒ 绿且空）。
    #   修法三条：①类名从模块运行时取，不硬编码；②非空性必须显式断言；③未被过滤命中的
    #   raise 节点（判据视野外的抛出点）必须报红，而不是被静默跳过。
    sys.path.insert(0, str(WEB))
    import positions_server as _ps
    EXC_NAME = getattr(getattr(_ps, "OrderError", None), "__name__", None)
    templates, unresolved, foreign = [], [], []
    raise_nodes = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Raise) or node.exc is None:
            continue
        raise_nodes += 1
        exc = node.exc
        callee = (getattr(exc.func, "id", "") if isinstance(exc, ast.Call)
                  else getattr(exc, "id", ""))
        if EXC_NAME is None or callee != EXC_NAME:
            # 判据看不见的抛出点：一旦出现，说明视野跟不上被测物（如类改名），必须红
            foreign.append(callee or ast.dump(exc)[:40])
            continue
        if not exc.args:
            unresolved.append("%s() 无参" % EXC_NAME)
            continue
        arg = exc.args[0]
        lit = None
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            lit = arg.value
        elif isinstance(arg, ast.BinOp) and isinstance(arg.op, ast.Mod) \
                and isinstance(arg.left, ast.Constant) and isinstance(arg.left.value, str):
            lit = arg.left.value
        elif isinstance(arg, ast.JoinedStr):
            lit = "".join(v.value for v in arg.values
                          if isinstance(v, ast.Constant) and isinstance(v.value, str))
        if lit is None:
            unresolved.append(ast.dump(arg)[:50])
        else:
            templates.append(lit)
    unmatched = [t for t in templates if _ps._reason_of(t) == "rejected_other"]
    _ps._REASON_UNKNOWN.clear()

    # ★ 范围断言（2026-11-28 加）：本函数只解析 SRV 一个文件，而 B6 的名字是「全仓」。
    #   今天全仓只有 SRV 抛这个类 —— 但那是**恰好成立**，不是**被断言成立**。
    #   别处一旦也抛同类异常，B6 静默看不见它，而「模板 30｜未覆盖 0」看起来完全正常。
    #   所以把「视野 = 全仓」变成一条断言：视野外文件的同类抛出点必须报红。
    out_of_scope = []
    if EXC_NAME:
        try:
            import subprocess
            cand = subprocess.run(["git", "-C", str(ROOT), "grep", "-l", EXC_NAME, "--", "*.py"],
                                  capture_output=True, text=True, timeout=120).stdout.split()
        except Exception:  # noqa: BLE001  git 不可用时不阻断，但要在输出里体现
            cand = []
            out_of_scope.append("<git 不可用：无法断言全仓视野>")
        for rel in cand:
            p = ROOT / rel
            if p.resolve() == SRV.resolve():
                continue
            try:
                t2 = ast.parse(p.read_text(encoding="utf-8", errors="replace"))
            except SyntaxError:
                continue
            for n2 in ast.walk(t2):
                if (isinstance(n2, ast.Raise) and isinstance(n2.exc, ast.Call)
                        and getattr(n2.exc.func, "id", "") == EXC_NAME):
                    out_of_scope.append(rel)
                    break

    vacuous = not templates
    foreign_txt = ("无" if not foreign else
                   "%d 个（%s）" % (len(foreign), "、".join(sorted(set(foreign))[:3])))
    out.append((not vacuous and not unmatched and not unresolved and not foreign
                and not out_of_scope,
                "B6 raise 分支穷尽性：每个 OrderError 模板都能映射到原因码（且判据不空转、视野=全仓）",
                "raise 节点 %d 个｜匹配 %s 的模板 %d 个%s｜未覆盖 %d 个｜无法静态判定 %d 个"
                "｜判据视野外(类名) %s｜判据视野外(文件) %s"
                % (raise_nodes, EXC_NAME or "<模块无 OrderError>", len(templates),
                   "（⚠ 0 个模板 ⇒ 判据空转，非法绿）" if vacuous else "",
                   len(unmatched), len(unresolved), foreign_txt,
                   "无" if not out_of_scope else "%d 个（%s）"
                   % (len(out_of_scope), "、".join(sorted(set(out_of_scope))[:5])))))
    return out


def _runtime_checks():
    sys.path.insert(0, str(WEB))
    import positions_server as ps

    results = []
    with tempfile.TemporaryDirectory() as td:
        ledger = Path(td) / "orders.jsonl"
        ledger.write_text("", encoding="utf-8")
        ps.ORDER_LOG = str(ledger)
        ps._tc = lambda: FakeTC()
        ps._profile = lambda: {"allow_order": True, "account": "TEST", "id": "test", "label": "TEST"}
        ps._recent_orders.clear()
        os.environ["TG_MAX_NOTIONAL"] = "1000000"
        os.environ["TG_MAX_DAILY"] = "1000000"

        rows = []

        def read_rows():
            if not ledger.exists():
                return []
            got = []
            for line in ledger.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    try:
                        got.append(json.loads(line))
                    except Exception:  # noqa: BLE001
                        pass
            return got

        # 成功单（走真实下单构造路径，需 import SDK 类型 SecurityType/Order。
        # 环境无 tigeropen SDK 时，本项机械判「不判」而非「判据红」——
        # 「环境死」与「判据红」分离，2026-12-01 TSK-DEL-0482）
        b4_skip = None
        try:
            ps.place_order("GLD", "BUY", 10, 335.0, who="alice")
        except ModuleNotFoundError as exc:  # noqa: BLE001
            if "tigeropen" in (getattr(exc, "name", "") or ""):
                b4_skip = "不判（环境：无 tigeropen SDK）"
            else:
                results.append((False, "B4 成功单落台账", "提交异常：%s" % exc))
        except Exception as exc:  # noqa: BLE001
            results.append((False, "B4 成功单落台账", "提交异常：%s" % exc))
        rows = read_rows()
        ok_row = rows[-1] if rows else {}
        ok_ok = (ok_row.get("result") == "placed" and ok_row.get("who") == "alice"
                 and ok_row.get("reason") == "placed")
        if b4_skip is not None:
            results.append((None, "B4 成功单含 who 与 reason", b4_skip))
        else:
            results.append((ok_ok, "B4 成功单含 who 与 reason",
                            "result=%s who=%s reason=%s"
                            % (ok_row.get("result"), ok_row.get("who"), ok_row.get("reason"))))

        # 失败单（限额）
        os.environ["TG_MAX_NOTIONAL"] = "1"
        ps._recent_orders.clear()
        try:
            ps.place_order("GLD", "BUY", 10, 335.0, who="bob")
        except Exception:  # noqa: BLE001
            pass
        rows = read_rows()
        bad_row = rows[-1] if rows else {}
        bad_ok = (bad_row.get("result") == "rejected" and bad_row.get("who") == "bob"
                  and bool(bad_row.get("reason")) and bool(bad_row.get("error"))
                  and bad_row.get("reason") != bad_row.get("error"))
        results.append((bad_ok, "B5 失败单 reason 与 error 都在且内容不同",
                        "who=%s reason=%s error=%s"
                        % (bad_row.get("who"), bad_row.get("reason"), bad_row.get("error"))))

        # B7 默认分支可观测：整轮实跑下来不许有任何一次落进 rejected_other
        unknown = list(getattr(ps, "_REASON_UNKNOWN", []))
        results.append((not unknown, "B7 默认分支未被静默走到",
                        "rejected_other 命中 %d 次%s"
                        % (len(unknown), ("：" + str(unknown)) if unknown else "（无）")))
    return results


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if not SRV.exists():
        print("环境错：找不到 %s" % SRV)
        return 4
    results = _static_checks() + _runtime_checks()
    # ok=None = 不判（环境缺件，如无 tigeropen SDK），不计入分母——
    # 「环境死」与「判据红」机械分离（rc 仍 0=全绿 / 3=判据红 / 4=环境错）
    judged = [r for r in results if r[0] is not None]
    passed = sum(1 for ok, _, _ in judged if ok)
    total = len(judged)
    skipped = len(results) - total
    if a.json:
        print(json.dumps({"passed": passed, "total": total, "skipped": skipped,
                          "items": [{"ok": o, "name": n, "detail": d} for o, n, d in results]},
                         ensure_ascii=False, indent=2))
    else:
        print("=== TSK-DEL-0482 AC6 审计台账门禁 ===")
        for ok, name, detail in results:
            print("  [%s] %s\n         %s"
                  % ("PASS" if ok else ("SKIP" if ok is None else "FAIL"), name, detail))
        print("\n%d/%d 通过%s" % (passed, total,
                                 "，%d 项不判（环境）" % skipped if skipped else ""))
        print("不判：who 是否真人、台账是否被外部篡改、券商真实受理、AC5 开关三态")
    return 0 if passed == total else 3


if __name__ == "__main__":
    sys.exit(main())
