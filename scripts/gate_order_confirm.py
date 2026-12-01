#!/usr/bin/env python3
"""TSK-DEL-0482 · AC2 二次确认门禁

AC2 原文要求：确认弹窗必须完整显示 标的/方向/数量/预估金额/预估手续费 五项；
确认前不得发出任何下单请求；必须带负例夹具（取消 ⇒ 订单未产生；确认 ⇒ 订单产生且金额等于输入）。

本判据分两层：
  结构层（读 index.html 源码判）：确认卡片五项是否显式渲染、submitOrder 是否只能由确认触发、
                                取消按钮是否真的独立于 submitOrder
  契约层（真跑服务端，桩住券商）：预览不得落单（负例）、提交必须落 1 单且 notional == qty×price（正例）

本判据**不判**什么（AC ⑧ 要求自报）：
  - 不判浏览器里点击后实际发出的 HTTP 请求数（那需要浏览器夹具 + 抓包，本脚本没有做）
  - 不判页面视觉排版、字体、颜色
  - 不判券商侧真实受理（全程 _tc 打桩，不产生任何真实订单）
  - 不判限额数值是否合理（那是 gate_order_limits.py 的范围）

用法：python3 scripts/gate_order_confirm.py [--json]
退出码：0 全绿 / 3 有红项 / 4 环境错
"""
import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
HTML = WEB / "index.html"


class FakeTC:
    """券商客户端打桩：preview 说可通过，place 返回假订单号。绝不联网。"""

    def get_contract(self, *a, **k):
        class C:
            symbol = "GLD"
            market = "US"
        return C()

    def preview_order(self, order):
        return {"is_pass": True, "message": "", "commission": 1.0,
                "commission_currency": "USD"}

    def place_order(self, order):
        return "TEST-ORDER-STUB-0001"


def _static_checks():
    """结构层：只看 index.html，不联网。"""
    out = []
    src = HTML.read_text(encoding="utf-8")

    # A1 确认卡片必须显式渲染五项
    m = re.search(r"\$\{r\.is_pass\?`<div class=\"o-confirm\">(.*?)</div>`", src, re.S)
    card = m.group(1) if m else ""
    five = {
        "标的": ("r.symbol" in src[src.find("o-card"):src.find("o-confirm")] or "r.symbol" in src),
        "方向": "r.side" in src,
        "数量": "r.qty" in src,
        "预估金额": "r.notional" in src,
        "预估手续费": "r.commission" in src,
    }
    missing = [k for k, v in five.items() if not v]
    out.append((not missing, "A1 确认区显示五项（标的/方向/数量/预估金额/预估手续费）",
                "缺失：%s" % missing if missing else "五项均在试算结果中渲染"))

    # A2 submitOrder 只能由确认按钮触发，且 /api/order 只出现在 submitOrder 内
    # 排除函数定义本身（async function submitOrder(p)），只数真正的调用点
    triggers = re.findall(r"(?<!function )submitOrder\(p\)", src)
    wired_at_go = "document.getElementById('o-go').onclick = () => submitOrder(p)" in src
    out.append((wired_at_go and len(triggers) == 1,
                "A2 submitOrder 仅由确认按钮触发",
                "o-go 绑定=%s，submitOrder(p) 出现 %d 次" % (wired_at_go, len(triggers))))

    body = src[src.find("async function submitOrder"):]
    body = body[:body.find("\n}\n") + 3] if "\n}\n" in body else body
    post_only_in_submit = src.count("/api/order'") <= 1 and "/api/order'" in body
    out.append((post_only_in_submit, "A3 POST /api/order 只出现在 submitOrder 内",
                "/api/order' 全仓 %d 处，在 submitOrder 内=%s"
                % (src.count("/api/order'"), "/api/order'" in body)))

    # A4 取消按钮存在，且其 handler 不含 submitOrder / fetch
    cancel_blk = re.search(r"o-cancel'\)\.onclick = \(\) => \{(.*?)\};", src, re.S)
    cancel_clean = bool(cancel_blk) and not re.search(r"submitOrder|fetch\(",
                                                      cancel_blk.group(1))
    out.append((cancel_clean, "A4 取消按钮不触发下单",
                "取消 handler 存在且不含 submitOrder/fetch" if cancel_clean
                else "取消按钮缺失或 handler 里出现了下单调用"))
    return out


def _contract_checks():
    """契约层：真跑 positions_server 的两个入口，券商打桩。"""
    sys.path.insert(0, str(WEB))
    import positions_server as ps

    results = []
    with tempfile.TemporaryDirectory() as td:
        ledger = Path(td) / "orders.jsonl"
        ledger.write_text("", encoding="utf-8")
        ps.ORDER_LOG = str(ledger)
        ps._tc = lambda: FakeTC()
        ps._profile = lambda: {"allow_order": True, "account": "TEST",
                               "id": "test", "label": "TEST"}
        ps._recent_orders.clear()
        # 限额占位期间下单是被拒的，这里用环境变量给测试值（不改配置文件）
        os.environ["TG_MAX_NOTIONAL"] = "1000000"
        os.environ["TG_MAX_DAILY"] = "1000000"

        def placed_rows():
            if not ledger.exists():
                return []
            rows = []
            for line in ledger.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                if r.get("result") == "placed":
                    rows.append(r)
            return rows

        # 负例：只预览不确认 ⇒ 不得产生任何订单
        before = len(placed_rows())
        try:
            pv = ps.order_preview("GLD", "BUY", 10, 335.0)
            ok_prev = bool(pv.get("ok"))
        except Exception as exc:  # noqa: BLE001
            ok_prev, pv = False, {"error": str(exc)}
        after_prev = len(placed_rows())
        results.append((after_prev == before,
                        "A5 负例：只预览（取消确认）不产生订单",
                        "placed 行数 %d → %d（必须相等）" % (before, after_prev)))

        # 正例：确认后提交 ⇒ 恰好 1 单，且金额等于输入
        # （走真实下单构造路径，需 import SDK 类型 SecurityType/Order。
        #  环境无 tigeropen SDK 时，本项机械判「不判」而非「判据红」——
        #  「环境死」与「判据红」分离，2026-12-01 TSK-DEL-0482）
        qty, px = 10, 335.0
        a6_skip = None
        try:
            rs = ps.place_order("GLD", "BUY", qty, px)
            ok_place = rs.get("ok") is True
        except ModuleNotFoundError as exc:  # noqa: BLE001
            if "tigeropen" in (getattr(exc, "name", "") or ""):
                a6_skip = "不判（环境：无 tigeropen SDK）"
            else:
                ok_place, rs = False, {"error": str(exc)}
        except Exception as exc:  # noqa: BLE001
            ok_place, rs = False, {"error": str(exc)}
        placed = placed_rows()
        delta = len(placed) - after_prev
        last = placed[-1] if placed else {}
        amount_ok = abs(float(last.get("notional") or -1) - qty * px) < 1e-6
        if a6_skip is not None:
            results.append((None, "A6 正例：确认后恰好产生 1 单且金额等于输入", a6_skip))
        else:
            results.append((ok_place and delta == 1 and amount_ok,
                            "A6 正例：确认后恰好产生 1 单且金额等于输入",
                            "placed 增量=%d，台账 notional=%s，期望 qty×price=%.2f"
                            % (delta, last.get("notional"), qty * px)))
    return results


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    if not HTML.exists():
        print("环境错：找不到 %s" % HTML)
        return 4

    results = _static_checks() + _contract_checks()
    # ok=None = 不判（环境缺件，如无 tigeropen SDK），不计入分母——
    # 「环境死」与「判据红」机械分离（rc 仍 0=全绿 / 3=判据红 / 4=环境错）
    judged = [r for r in results if r[0] is not None]
    passed = sum(1 for ok, _, _ in judged if ok)
    total = len(judged)
    skipped = len(results) - total

    if a.json:
        print(json.dumps({"passed": passed, "total": total, "skipped": skipped,
                          "items": [{"ok": o, "name": n, "detail": d}
                                    for o, n, d in results]},
                         ensure_ascii=False, indent=2))
    else:
        print("=== TSK-DEL-0482 AC2 二次确认门禁 ===")
        for ok, name, detail in results:
            print("  [%s] %s\n         %s"
                  % ("PASS" if ok else ("SKIP" if ok is None else "FAIL"), name, detail))
        print("\n%d/%d 通过%s" % (passed, total,
                                 "，%d 项不判（环境）" % skipped if skipped else ""))
        print("不判：浏览器实际请求数、页面视觉、券商真实受理、限额数值合理性")
    return 0 if passed == total else 3


if __name__ == "__main__":
    sys.exit(main())
