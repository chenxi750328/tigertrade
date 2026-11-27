#!/usr/bin/env python3
"""TSK-DEL-0482 · AC1 手工下单链路门禁

AC1 要求：选标的→方向→数量→价格（市价/限价）→提交，页面不刷新丢失状态。

判据分两层：
  行为层：把 index.html 里**真实的 oParams()** 抽出来，用 node + DOM 桩真跑，
          逐个喂参数断言返回值。不重写一份逻辑副本 —— 否则判据与产品会各自漂移。
  结构层：表单元素、方向分支、提交是否走 fetch（不整页刷新）、链路顺序。

★ 已知偏离（不在本判据 pass/fail 里计，单独登记，等总裁裁）：
  AC1 字面写「价格（市价/限价）」，实现只接限价单（web/index.html:1014、positions_server.py:1392）。
  该决策是执行者 2026-11-24 自行做的技术选择（git blame 3bb95d65），台账无此要求。

本判据**不判**什么（AC ⑧ 要求自报）：
  - 不判「市价单缺失」是否可接受 —— 那是契约偏离，需总裁裁
  - 不判页面视觉（排版/配色/响应式）
  - 不判券商侧真实受理（不联网、不下单）
  - 不判「刷新后表单状态是否恢复」的持久化：当前实现靠 fetch 不整页刷新，
    但没有 localStorage 兜底，用户手动 F5 后表单会清空 —— 见 D2

用法：python3 scripts/gate_order_flow.py [--json]
退出码：0 全绿 / 3 有红项 / 4 环境错
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
HTML = WEB / "index.html"

NODE_HARNESS = r"""
const src = %(fn)s;
const vals = %(vals)s;
global.document = { getElementById: (id) => ({ value: (vals[id] === undefined ? '' : vals[id]) }) };
eval(src);
const r = oParams();
process.stdout.write(JSON.stringify(r));
"""


def _extract_oparams(html):
    m = re.search(r"function oParams\(\)\{.*?\n\}\n", html, re.S)
    return m.group(0) if m else None


def _run_oparams(fn, vals):
    script = NODE_HARNESS % {"fn": json.dumps(fn), "vals": json.dumps(vals)}
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        return {"_node_error": out.stderr.strip()[:300]}
    try:
        return json.loads(out.stdout)
    except Exception:  # noqa: BLE001
        return {"_raw": out.stdout[:200]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if not HTML.exists():
        print("环境错：找不到 %s" % HTML)
        return 4

    html = HTML.read_text(encoding="utf-8")
    results = []

    # ---- 行为层：真跑 oParams() ----
    fn = _extract_oparams(html)
    if not fn:
        results.append((False, "A0 能抽出真实的 oParams()", "index.html 里没找到该函数"))
        fn = None
    else:
        results.append((True, "A0 能抽出真实的 oParams()", "已从 index.html 提取，node 真跑"))

    if fn:
        neg = [
            ("空代码", {"o-sym": "", "o-qty": "10", "o-px": "335"}, "代码"),
            ("空数量", {"o-sym": "GLD", "o-qty": "", "o-px": "335"}, "数量"),
            ("数量为 0", {"o-sym": "GLD", "o-qty": "0", "o-px": "335"}, "数量"),
            ("空价格", {"o-sym": "GLD", "o-qty": "10", "o-px": ""}, "限价"),
            ("负价格", {"o-sym": "GLD", "o-qty": "10", "o-px": "-1"}, "限价"),
        ]
        bad = []
        for label, vals, kw in neg:
            r = _run_oparams(fn, vals)
            if not r.get("err") or kw not in str(r.get("err")):
                bad.append("%s→%s" % (label, r))
        results.append((not bad, "A1 五个非法输入都必须被拦且原因可读",
                        "全部拦截" if not bad else "未拦住 %s" % bad))

        ok = _run_oparams(fn, {"o-sym": "gld", "o-qty": "10", "o-px": "335.5"})
        good = (ok.get("sym") == "GLD" and ok.get("qty") == 10
                and abs(float(ok.get("px", 0)) - 335.5) < 1e-9)
        results.append((good, "A2 合法输入返回正确的 sym/qty/px（代码转大写）",
                        "返回 %s" % ok))

        # 小数数量必须被显式拒绝，不得静默取整（原来 10.7 会被 int(float()) 悄悄砍成 10）
        frac = _run_oparams(fn, {"o-sym": "GLD", "o-qty": "10.7", "o-px": "335"})
        frac_ok = bool(frac.get("err")) and "整数" in str(frac.get("err"))
        results.append((frac_ok, "A3 小数数量必须被拒绝（不得静默取整）",
                        "10.7 → %s" % (frac.get("err") or frac)))

    # ---- 结构层 ----
    need = ['id="o-sym"', 'id="o-qty"', 'id="o-px"', 'id="o-submit"']
    miss = [n for n in need if n not in html]
    sides = re.findall(r'data-side="([A-Z]+)"', html)
    results.append((not miss and sorted(set(sides)) == ["BUY", "SELL"],
                    "A4 表单元素齐全且方向只有 BUY/SELL",
                    "缺失 %s；方向 %s" % (miss or "无", sides)))

    # 提交必须走 fetch（不整页刷新），不得用 <form action>
    form_tag = re.search(r"<form[^>]*action=", html)
    uses_fetch = "fetch('/api/order'" in html
    results.append((uses_fetch and not form_tag,
                    "A5 提交走 fetch，不整页刷新（form action 会丢状态）",
                    "fetch('/api/order')=%s；<form action> %s"
                    % (uses_fetch, "存在" if form_tag else "不存在")))

    # 链路顺序：o-submit → preview → o-go → submitOrder → POST /api/order
    order = [html.find(k) for k in ("o-submit').onclick",
                                  "/api/order/preview",
                                  "o-go').onclick",
                                  "async function submitOrder",
                                  "fetch('/api/order'")]
    seq_ok = all(x >= 0 for x in order) and order == sorted(order)
    results.append((seq_ok, "A6 链路顺序 提交→试算→确认→下单",
                    "位置 %s（必须递增）" % order))

    # D2：手动刷新后的状态保持（当前无持久化，如实登记为未实现）
    has_store = "localStorage" in html or "sessionStorage" in html
    deviation = [
        "AC1 字面「市价/限价」vs 实现只接限价单（执行者 2026-11-24 自定，git blame 3bb95d65）—— 待总裁裁",
        "「页面不刷新丢失状态」当前靠 fetch 不整页刷新实现；无 localStorage 兜底，"
        "用户手动 F5 后表单清空（localStorage 存在=%s）" % has_store,
    ]

    passed = sum(1 for ok, _, _ in results if ok)
    total = len(results)
    if a.json:
        print(json.dumps({"passed": passed, "total": total,
                          "items": [{"ok": o, "name": n, "detail": d} for o, n, d in results],
                          "deviations": deviation},
                         ensure_ascii=False, indent=2))
    else:
        print("=== TSK-DEL-0482 AC1 下单链路门禁 ===")
        for ok, name, detail in results:
            print("  [%s] %s\n         %s" % ("PASS" if ok else "FAIL", name, detail))
        print("\n%d/%d 通过" % (passed, total))
        print("\n【已知偏离 · 不计入 pass/fail，等总裁裁】")
        for d in deviation:
            print("  · %s" % d)
        print("\n不判：市价单缺失是否可接受、页面视觉、券商真实受理、手动 F5 后的状态恢复")
    return 0 if passed == total else 3


if __name__ == "__main__":
    sys.exit(main())
