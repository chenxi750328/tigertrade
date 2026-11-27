#!/usr/bin/env python3
"""TSK-DEL-0482 · AC4 下单前置登录认证门禁

AC4 要求：未登录返回 401 且页面引导登录，后端不得接受匿名下单。

按 AC 题头三问①，这条照字面今天**已满足**（`_authed()` 存在、401 在 body 解析之前）
⇒ 本判据标为「守卫」，因此必须配一个能弄红它的变异，否则它只是在为一个既存事实背书。

本判据用**真 HTTP**（起一个只监听 127.0.0.1 随机端口的实例）而非只读源码：
只看源码无法证明「匿名请求真被拒」，也无法证明「真没落单」。

本判据**不判**什么（AC ⑧ 要求自报）：
  - 不判密码强度、登录页排版、会话过期策略
  - 不判已登录用户的权限分级（本页只有一个密码，无角色概念）
  - 不判券商侧真实受理（_tc 打桩，全程不联网）
  - 不判 HTTPS/TLS（本页只监听回环）

用法：python3 scripts/gate_order_auth.py [--json]
退出码：0 全绿 / 3 有红项 / 4 环境错
"""
import argparse
import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
HTML = WEB / "index.html"


class FakeTC:
    def __init__(self):
        self.calls = []

    def get_contract(self, *a, **k):
        class C:
            symbol = "GLD"
            market = "US"
        return C()

    def preview_order(self, order):
        self.calls.append("preview")
        return {"is_pass": True, "message": "", "commission": 1.0, "commission_currency": "USD"}

    def place_order(self, order):
        self.calls.append("place")
        return "TEST-ORDER-STUB-0001"


def _serve(ps):
    """在本机随机端口起一个真实例。不起 main()，避免它预热券商连接。"""
    from http.server import ThreadingHTTPServer
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ps.Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


def _post(port, path, body):
    req = urllib.request.Request(
        "http://127.0.0.1:%d%s" % (port, path),
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8") or "{}"
        try:
            return e.code, json.loads(raw)
        except Exception:  # noqa: BLE001
            return e.code, {"_raw": raw}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if not HTML.exists():
        print("环境错：找不到 %s" % HTML)
        return 4

    sys.path.insert(0, str(WEB))
    import positions_server as ps

    import tempfile
    td = tempfile.mkdtemp()
    ledger = Path(td) / "orders.jsonl"
    ledger.write_text("", encoding="utf-8")
    ps.ORDER_LOG = str(ledger)
    fake = FakeTC()
    ps._tc = lambda: fake
    ps._profile = lambda: {"allow_order": True, "account": "TEST", "id": "test", "label": "TEST"}
    ps._recent_orders.clear()

    results = []
    srv, port = _serve(ps)
    try:
        # C1 未登录 POST /api/order ⇒ 401 且 error 文案为未登录
        code, body = _post(port, "/api/order", {"symbol": "GLD", "side": "BUY",
                                                "qty": 10, "price": 335.0, "password": "x"})
        results.append((code == 401 and body.get("error") == ps._MSG_NOT_LOGGED_IN,
                        "C1 未登录返回 401 且文案=未登录",
                        "HTTP %s，error=%r" % (code, body.get("error"))))

        # C2 匿名下单不得触碰券商
        results.append((not fake.calls,
                        "C2 匿名请求未触达券商",
                        "券商调用记录 %s（必须为空）" % (fake.calls or "无")))

        # C3 匿名请求不得产生任何 placed 行，且必须留痕 who=anonymous
        rows = []
        if ledger.exists():
            for line in ledger.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    try:
                        rows.append(json.loads(line))
                    except Exception:  # noqa: BLE001
                        pass
        placed = [r for r in rows if r.get("result") == "placed"]
        anon = [r for r in rows if r.get("who") == "anonymous"]
        results.append((not placed and bool(anon),
                        "C3 匿名请求不落单但必须留痕 who=anonymous",
                        "placed %d 行；anonymous 留痕 %d 行" % (len(placed), len(anon))))

        # C4 响应体不得含持仓/资金/账户数据
        blob = json.dumps(body, ensure_ascii=False)
        leak = [k for k in ("positions", "holdings", "cash", "net_liquidation")
                if k in blob]
        results.append((not leak, "C4 401 响应体不含账户数据",
                        "响应体字段 %s" % list(body.keys()) if not leak else "泄漏 %s" % leak))

        # C5 前端必须引导登录：页面要有跳登录的入口或提示
        html = HTML.read_text(encoding="utf-8")
        guided = ("/login" in html) or ("登录" in html)
        results.append((guided, "C5 页面存在登录引导", "页面含登录入口/提示" if guided else "未找到登录引导"))
    finally:
        srv.shutdown()
        srv.server_close()

    passed = sum(1 for ok, _, _ in results if ok)
    total = len(results)
    if a.json:
        print(json.dumps({"passed": passed, "total": total,
                          "items": [{"ok": o, "name": n, "detail": d} for o, n, d in results]},
                         ensure_ascii=False, indent=2))
    else:
        print("=== TSK-DEL-0482 AC4 登录认证门禁（真 HTTP，非只读源码）===")
        for ok, name, detail in results:
            print("  [%s] %s\n         %s" % ("PASS" if ok else "FAIL", name, detail))
        print("\n%d/%d 通过" % (passed, total))
        print("不判：密码强度、登录页排版、会话过期、角色分级、券商真实受理、HTTPS")
    return 0 if passed == total else 3


if __name__ == "__main__":
    sys.exit(main())
