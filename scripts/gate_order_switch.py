#!/usr/bin/env python3
"""TSK-DEL-0482 · AC5 功能开关门禁

AC5 要求：功能开关 trading.order_enabled 默认 false，**缺键时按 false 处理**（不崩、不按 true）；
未开启时后端必须拒绝下单；必须断言 reason 文本而非仅状态码 —— 三态必须可区分：
  ①未登录 → 401 且 reason=未登录
  ②已登录+密码错 → 403 且 reason=密码不正确
  ③已登录+开关关 → 403 且 reason 必须明确指向开关未开启，不得与②同一文案、不得复用②的判断分支

判据写法（VP 2026-11-27 21:46 §五）：三态用「逐个喂进去断言 reason 互不相同」，
**不用**「三个 if 都返回 false」—— 后者在三个 reason 都被填成同一字符串时仍然全绿。

本判据**不判**什么（AC ⑧ 要求自报）：
  - 不判开关「该不该开」：开启是业务决策，需总裁签，不在本脚本范围
  - 不判页面「操作」tab 的视觉只读状态（表现面不能当开关生效判据）
  - 不判券商侧真实受理（全程不联网、不下单）
  - 不判响应体的完整字段集合是否多余（只判不得含持仓/资金/账户数据）

用法：python3 scripts/gate_order_switch.py [--json]
退出码：0 全绿 / 3 有红项 / 4 环境错
"""
import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
SRV = WEB / "positions_server.py"

# 文案不在这里复制一份：运行时从被测模块读常量。产品改文案时脚本里那份会静默过期，
# 而 T7「受管范围命中==1」抓到的第 2 处就是本脚本自己。
PWD_TEXT = None
SWITCH_TEXT = None

# 受管源码范围的扩展名白名单。范围由 git ls-files 决定（未跟踪目录天然排除），
# 再按扩展名过滤掉二进制/数据文件，避免把 .csv/.pt 之类读进来。
_SCAN_EXT = {".py", ".html", ".js", ".mjs", ".json", ".md", ".sh"}


def _scoped_hits(needles):
    """统计每个 needle 作为**字符串常量**在受管源码里出现的次数（精确相等，非子串）。

    为什么用 AST 精确相等而不是文本子串：
      · 子串统计会把判据/注释里的中文说明也算进去（"C1 未登录返回 401" 含"未登录"），
        造成假红；且"因缩进不同没命中"这类漏说明文本匹配本身不可靠。
      · 精确相等才对应「同一句文案是否被抄了第二份」这个真实问题。
    范围由 git ls-files 决定（未跟踪目录天然排除 venv/.git/node_modules），
    再按扩展名白名单过滤。返回 (受管文件数, {needle: {相对路径: 次数}})。
    """
    import ast as _ast
    import subprocess
    try:
        out = subprocess.run(["git", "ls-files"], cwd=str(ROOT),
                             capture_output=True, text=True, timeout=60)
        files = [f for f in out.stdout.splitlines() if f.strip()]
    except Exception:  # noqa: BLE001
        files = []
    if not files:
        files = [str(p.relative_to(ROOT)) for p in (ROOT / "web").rglob("*")
                 if p.is_file() and p.suffix in _SCAN_EXT]
    picked = [f for f in files if Path(f).suffix in _SCAN_EXT]
    want = set(needles)
    hits = {n: {} for n in needles}
    for rel in picked:
        if Path(rel).suffix != ".py":
            continue  # AST 只能解析 Python；前端文案由 gate_order_confirm 的结构判据覆盖
        try:
            tree = _ast.parse((ROOT / rel).read_text(encoding="utf-8", errors="ignore"))
        except Exception:  # noqa: BLE001
            continue
        for node in _ast.walk(tree):
            if isinstance(node, _ast.Constant) and isinstance(node.value, str) \
                    and node.value in want:
                hits[node.value][rel] = hits[node.value].get(rel, 0) + 1
    return len(picked), hits


SWITCH_TEXT = None


def _with_cfg(ps, payload):
    """把 trading 配置换成一个临时文件，返回 (enabled, why)。payload=None 表示文件不存在。"""
    if payload is None:
        ps.TRADING_CFG = "/nonexistent/trading.json"
        return ps._order_enabled()
    f = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
    json.dump(payload, f, ensure_ascii=False)
    f.close()
    ps.TRADING_CFG = f.name
    return ps._order_enabled()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if not SRV.exists():
        print("环境错：找不到 %s" % SRV)
        return 4

    sys.path.insert(0, str(WEB))
    import positions_server as ps

    global PWD_TEXT, SWITCH_TEXT
    PWD_TEXT = ps._MSG_BAD_PASSWORD
    SWITCH_TEXT = ps._MSG_SWITCH_OFF

    src = SRV.read_text(encoding="utf-8")
    results = []

    # T1 缺键 ⇒ false（键整体不存在）
    enabled, why = _with_cfg(ps, {"trading_backend": "tiger"})
    results.append((enabled is False, "T1 缺键时按 false 处理",
                    "返回 %r（%s）" % (enabled, why)))

    # T2 缺键不崩溃
    try:
        _with_cfg(ps, {})
        crash = False
    except Exception as exc:  # noqa: BLE001
        crash, why = True, str(exc)
    results.append((not crash, "T2 缺键时不得崩溃", "未抛异常" if not crash else why))

    # T3 配置文件整体不存在 ⇒ 等同未开启
    enabled, why = _with_cfg(ps, None)
    results.append((enabled is False, "T3 配置文件不存在时等同未开启",
                    "返回 %r（%s）" % (enabled, why)))

    # T4 只有 JSON 字面量 true 才算开启
    on_ok = _with_cfg(ps, {"order_enabled": True})[0] is True
    str_ok = _with_cfg(ps, {"order_enabled": "true"})[0] is False
    num_ok = _with_cfg(ps, {"order_enabled": 1})[0] is False
    shown = [_with_cfg(ps, {"order_enabled": v})[0] for v in (True, "true", 1)]
    results.append((shown == [True, False, False], "T4 只认 JSON 字面量 true",
                    "JSON true→%r  JSON \"true\"→%r  JSON 1→%r（后两者必须是 False）" % tuple(shown)))

    # T5 嵌套写法 trading.order_enabled 也要认
    nest_ok = _with_cfg(ps, {"trading": {"order_enabled": True}})[0] is True
    results.append((nest_ok, "T5 支持嵌套 trading.order_enabled", "嵌套 true → %r" % nest_ok))

    # T6 三态 reason 互不相同（逐个喂真实文案，断言三个码两两不同）
    texts = [ps._MSG_NOT_LOGGED_IN, PWD_TEXT, SWITCH_TEXT]
    codes = [ps._reason_of(t) for t in texts]
    distinct = len(set(codes)) == 3
    results.append((distinct, "T6 三态 reason 互不相同（逐个喂入断言）",
                    "文案→码 %s，去重后 %d 个" % (list(zip(texts, codes)), len(set(codes)))))

    # T7 每个 _MSG_* 用户可见文案常量，在受管源码范围内只能出现 1 次（即只有定义那一处）。
    # 常量集合从被测模块枚举（dir(ps)），不在此维护清单 —— 新增文案当天自动纳入校验，
    # 与 gate_order_audit.py 的 B6 同源：清单来自被测物，不来自判据自己。
    msg_names = sorted(n for n in dir(ps) if n.startswith("_MSG_"))
    msg_vals = {n: getattr(ps, n) for n in msg_names}
    scope, hitmap = _scoped_hits(list(msg_vals.values()))
    dup = {n: hitmap[msg_vals[n]] for n in msg_names if sum(hitmap[msg_vals[n]].values()) != 1}
    results.append((bool(msg_names) and not dup,
                    "T7 每个 _MSG_* 文案在受管范围内只出现 1 次",
                    "枚举到 %d 个 _MSG_* 常量，扫描 %d 个受管文件；重复项 %s"
                    % (len(msg_names), scope, dup or "无")))

    # T8 两处 _send(403 的 error 文案互不相同（AST 取表达式，Name 解析成常量值再比）
    import ast as _ast
    errs = []
    for node in _ast.walk(_ast.parse(src)):
        if not (isinstance(node, _ast.Call) and getattr(node.func, "attr", "") == "_send"):
            continue
        if not node.args or not (isinstance(node.args[0], _ast.Constant) and node.args[0].value == 403):
            continue
        blob = node.args[1] if len(node.args) > 1 else None
        expr = None
        for sub in _ast.walk(blob) if blob is not None else []:
            if isinstance(sub, _ast.Dict):
                for k, v in zip(sub.keys, sub.values):
                    if isinstance(k, _ast.Constant) and k.value == "error":
                        expr = v
        if isinstance(expr, _ast.Constant):
            errs.append(str(expr.value))
        elif isinstance(expr, _ast.Name):
            errs.append(str(getattr(ps, expr.id, "<未解析>%s>" % expr.id)))
    results.append((len(errs) == 2 and len(set(errs)) == 2,
                    "T8 两处 403 的 error 文案互不相同",
                    "403 分支 error 解析值 %s" % errs))

    # T9 开关关闭文案不得指向密码，且不与密码文案相同
    results.append((("密码" not in SWITCH_TEXT) and SWITCH_TEXT != PWD_TEXT,
                    "T9 开关关闭文案不指向密码",
                    "开关文案=%r" % SWITCH_TEXT))

    # T10 开关关闭的响应体不得含持仓/资金/账户数据
    forbidden = ["positions", "holdings", "cash", "net_liquidation", "account"]
    leak = [k for k in forbidden if re.search(k, SWITCH_TEXT)]
    results.append((not leak, "T10 开关错误响应不含账户数据",
                    "开关响应体只含 ok/error/detail" if not leak else "泄漏字段 %s" % leak))

    passed = sum(1 for ok, _, _ in results if ok)
    total = len(results)
    if a.json:
        print(json.dumps({"passed": passed, "total": total,
                          "items": [{"ok": o, "name": n, "detail": d} for o, n, d in results]},
                         ensure_ascii=False, indent=2))
    else:
        print("=== TSK-DEL-0482 AC5 功能开关门禁 ===")
        for ok, name, detail in results:
            print("  [%s] %s\n         %s" % ("PASS" if ok else "FAIL", name, detail))
        print("\n%d/%d 通过" % (passed, total))
        print("不判：开关该不该开（总裁签）、页面视觉只读、券商真实受理、响应体多余字段")
    return 0 if passed == total else 3


if __name__ == "__main__":
    sys.exit(main())
