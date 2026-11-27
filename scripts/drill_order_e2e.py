#!/usr/bin/env python3
"""TSK-DEL-0482 · AC7 下单演练证据（全链路，桩住券商，禁止真实下单）

AC7 要求三份证据：
  ① order_preview 全链路日志 1 份
  ② 桩住 place_order 后的完整调用链（断言参数与顺序，桩内不得有真实下单）
  ③ 失败路径 3 条（超限 / 未登录 / 断网）

★ AC7 的元判据：**演练本身不得下真单**。
  因此本脚本在开工前后各取一次真实 web/.orders.jsonl 的 sha256 与行数，
  结束时断言两者完全一致；不一致即整份演练作废（退出码 5）。
  同时断言：券商客户端从未被真实构造（ps._tc 被替换后，任何 tigeropen 调用都不该发生）。

做法：起真实 HTTP 实例（127.0.0.1 随机端口），用 tgauth.make_token 铸一个会话 cookie，
走真实的 /api/order/preview 与 /api/order 路由。台账写到临时文件，绝不碰真实台账。

本判据**不判**什么（AC ⑧ 要求自报）：
  - 不判券商侧真实受理（全程桩，不联网）—— 真实受理只能在开盘时段由总裁授权后验
  - 不判限额数值是否合理（仍是 TBD 占位，等总裁给定）
  - 不判页面视觉
  - 密码校验在演练内被 monkeypatch 为恒真（否则需要真实密码），因此不判密码强度

用法：python3 scripts/drill_order_e2e.py [--json]
退出码：0 全绿 / 3 有红项 / 5 台账被改动（演练作废）
"""
import argparse
import hashlib
import os
import json
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from probe_guard import ProbeNotApplied, require_patched, require_route  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
REAL_LEDGER = WEB / ".orders.jsonl"


def _snap(p):
    if not p.exists():
        return ("absent", 0)
    b = p.read_bytes()
    return (hashlib.sha256(b).hexdigest(), b.count(b"\n") if b else 0)


class StubBroker:
    """桩券商：只记录调用，绝不联网。"""

    def __init__(self, fail_on=None):
        self.calls = []
        self.fail_on = fail_on

    def get_contract(self, *a, **k):
        class C:
            symbol = "GLD"
            market = "US"
        return C()

    def _rec(self, op, order):
        # 真实 Order 没有 .symbol：代码标识在 order.contract 上（tigeropen Order 属性见
        # order.contract / action / quantity / limit_price / order_type / time_in_force）
        self.calls.append((op, order.contract.symbol, order.quantity, order.action,
                           order.limit_price, order.order_type))

    def preview_order(self, order):
        self._rec("preview", order)
        if self.fail_on == "preview":
            raise ConnectionError("演练注入：网络中断")
        return {"is_pass": True, "message": "", "commission": 1.0,
                "commission_currency": "USD", "init_margin": 0.0}

    def place_order(self, order):
        self._rec("place", order)
        if self.fail_on == "place":
            raise ConnectionError("演练注入：网络中断")
        return "STUB-ORDER-%05d" % len(self.calls)


def _get(port, path, cookie=None):
    """GET 请求。AC7 ①的 /api/order/preview 是 do_GET 路由（positions_server.py:1572），
    用 POST 打会得到 404 —— 这是演练脚本的方法打错，不是路由缺失。"""
    h = {}
    if cookie:
        h["Cookie"] = cookie
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path),
                                 headers=h, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode() or "{}"
        try:
            return e.code, json.loads(raw)
        except Exception:  # noqa: BLE001
            return e.code, {"_raw": raw}


def _post(port, path, body, cookie=None):
    h = {"Content-Type": "application/json"}
    if cookie:
        h["Cookie"] = cookie
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path),
                                 data=json.dumps(body).encode(), headers=h, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode() or "{}"
        try:
            return e.code, json.loads(raw)
        except Exception:  # noqa: BLE001
            return e.code, {"_raw": raw}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    before = _snap(REAL_LEDGER)
    sys.path.insert(0, str(WEB))
    import positions_server as ps
    import tgauth

    td = Path(tempfile.mkdtemp())
    ledger = td / "orders.jsonl"
    ledger.write_text("", encoding="utf-8")
    ps.ORDER_LOG = str(ledger)
    ps._profile = lambda: {"allow_order": True, "account": "TEST", "id": "test", "label": "TEST"}
    ps._recent_orders.clear()
    # 功能开关：走产品自带机制 —— 直接改进程内函数，config/trading.json 仍是 order_enabled=false。
    # 不这样做，③b/③c 会被开关挡在限额与网络分支之前，演练就只测了开关、没测失败路径。
    # 限额：**不打桩**，用产品自带的环境变量覆盖（_LIMIT_ENV），走真实的 _parse_limit 解析逻辑。
    # config/order_limits.json 仍是 TBD_single_limit/TBD_daily_limit 占位，本演练不修改它。
    os.environ["TG_MAX_NOTIONAL"] = "1000000"
    os.environ["TG_MAX_DAILY"] = "5000000"
    tgauth.check_password = lambda pw: True          # 演练内恒真，已在文档头声明
    ps.tgauth.check_password = tgauth.check_password

    # 探针守卫：今晚四次「注入打错目标」，这里在打桩后立刻断言真的生效。
    _orig_enabled = ps._order_enabled
    ps._order_enabled = lambda: (True, "drill")
    require_patched(ps, "_order_enabled", _orig_enabled, "演练：打开功能开关")

    _orig_tc = ps._tc
    broker = StubBroker()
    ps._tc = lambda: broker
    require_patched(ps, "_tc", _orig_tc, "演练：桩住券商")

    # 断言 /api/order/preview 真的是 do_GET 路由（POST 会 404，我曾差点当成产品缺陷）
    require_route(ps, "/api/order/preview", "GET", "演练：试算请求")
    require_route(ps, "/api/order", "POST", "演练：提交请求")

    from http.server import ThreadingHTTPServer
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ps.Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    cookie = tgauth.cookie_header(tgauth.make_token())

    results, chain = [], []
    try:
        # ---------- ① 试算全链路 ----------
        st, body = _get(port, "/api/order/preview?symbol=GLD&side=BUY&qty=10&price=335.0", cookie)
        chain.append({"step": "① preview", "http": st, "resp": body})
        pv_ok = (st == 200 and body.get("ok") is not False
                 and broker.calls and broker.calls[0][0] == "preview")
        results.append((pv_ok, "① 试算全链路：HTTP 200 且真到达券商 preview",
                        "HTTP %s；券商调用 %s；响应键 %s" % (st, broker.calls, list(body))))

        # ---------- ② 桩住 place_order 的完整调用链 ----------
        broker.calls.clear()
        st2, body2 = _post(port, "/api/order",
                           {"symbol": "GLD", "side": "BUY", "qty": 10,
                            "price": 335.0, "password": "drill"}, cookie)
        chain.append({"step": "② 提交", "http": st2, "resp": body2})
        seq = [c[0] for c in broker.calls]
        # 断言的不只是顺序，还有参数：标的/数量/方向/限价/订单类型都必须与请求一致
        args_ok = (len(broker.calls) == 2 and
                   [c[0] for c in broker.calls] == ["preview", "place"] and
                   all(c[1] == "GLD" and c[2] == 10 and c[3] == "BUY"
                       and abs(c[4] - 335.0) < 1e-9 and c[5] == "LMT"
                       for c in broker.calls))
        results.append((st2 == 200 and seq == ["preview", "place"] and args_ok,
                        "② 调用链顺序 preview→place，参数与请求一致",
                        "HTTP %s；券商调用 %s" % (st2, broker.calls)))

        rows = [json.loads(l) for l in ledger.read_text(encoding="utf-8").splitlines() if l.strip()]
        placed = [r for r in rows if r.get("result") == "placed"]
        results.append((len(placed) == 1 and placed[0].get("order_id", "").startswith("STUB-"),
                        "② 台账落 1 行 placed 且 order_id 来自桩（证明没下真单）",
                        "placed %d 行，order_id=%r"
                        % (len(placed), placed[0].get("order_id") if placed else None)))

        # ---------- ③ 失败路径 3 条 ----------
        # 3a 未登录
        st3, b3 = _post(port, "/api/order",
                        {"symbol": "GLD", "side": "BUY", "qty": 10, "price": 335.0,
                         "password": "drill"}, None)
        chain.append({"step": "③a 未登录", "http": st3, "resp": b3})
        results.append((st3 == 401 and b3.get("error") == ps._MSG_NOT_LOGGED_IN,
                        "③a 失败路径·未登录 ⇒ 401", "HTTP %s error=%r" % (st3, b3.get("error"))))

        # 3b 超量（触发数量上限，属"超限"族）
        ps._recent_orders.clear()
        st4, b4 = _post(port, "/api/order",
                        {"symbol": "GLD", "side": "BUY", "qty": 10 ** 9, "price": 335.0,
                         "password": "drill"}, cookie)
        chain.append({"step": "③b 超量", "http": st4, "resp": b4})
        rows_b = [json.loads(l) for l in ledger.read_text(encoding="utf-8").splitlines() if l.strip()]
        rej = [r for r in rows_b if r.get("result") == "rejected"]
        results.append((st4 >= 400 and bool(b4.get("error")) and bool(rej),
                        "③b 失败路径·超量 ⇒ 4xx 且原因可读并留痕",
                        "HTTP %s error=%r；rejected 行 %d"
                        % (st4, b4.get("error"), len(rej))))

        # 3c 断网（桩在 place 时抛 ConnectionError）
        ps._tc = lambda: StubBroker(fail_on="place")
        ps._recent_orders.clear()
        st5, b5 = _post(port, "/api/order",
                        {"symbol": "GLD", "side": "BUY", "qty": 10, "price": 335.0,
                         "password": "drill"}, cookie)
        chain.append({"step": "③c 断网", "http": st5, "resp": b5})
        rows_c = [json.loads(l) for l in ledger.read_text(encoding="utf-8").splitlines() if l.strip()]
        placed_c = [r for r in rows_c if r.get("result") == "placed"]
        results.append((st5 >= 400 and bool(b5.get("error")) and len(placed_c) == 1,
                        "③c 失败路径·断网 ⇒ 4xx/5xx 且不产生第二条 placed",
                        "HTTP %s error=%r；placed %d 行（必须仍是 1）"
                        % (st5, b5.get("error"), len(placed_c))))
    finally:
        srv.shutdown()
        srv.server_close()

    # ---------- 元判据：演练不得下真单 ----------
    after = _snap(REAL_LEDGER)
    untouched = (before == after)
    results.append((untouched, "★ 元判据：真实 .orders.jsonl 演练前后完全未变",
                    "%s/%d 行 → %s/%d 行" % (before[0][:12], before[1], after[0][:12], after[1])))

    passed = sum(1 for ok, _, _ in results if ok)
    total = len(results)
    if a.json:
        print(json.dumps({"passed": passed, "total": total, "chain": chain,
                          "items": [{"ok": o, "name": n, "detail": d} for o, n, d in results]},
                         ensure_ascii=False, indent=2))
    else:
        print("=== TSK-DEL-0482 AC7 下单演练（桩券商，不联网）===")
        for ok, name, detail in results:
            print("  [%s] %s\n         %s" % ("PASS" if ok else "FAIL", name, detail))
        print("\n--- 调用链日志（证据①）---")
        for c in chain:
            print("  %-12s HTTP %s  %s" % (c["step"], c["http"],
                                          json.dumps(c["resp"], ensure_ascii=False)[:110]))
        print("\n%d/%d 通过" % (passed, total))
        print("不判：券商真实受理、限额数值合理性、页面视觉、密码强度（演练内恒真）")
    if not untouched:
        return 5
    return 0 if passed == total else 3


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ProbeNotApplied as exc:
        # 探针没打到被测物上 ⇒ 这次演练无效，不是产品缺陷。必须与红项区分开，
        # 否则「我打错了」会被当成「产品坏了」上报（今晚 AC1 的 404 就差一点这样）。
        print("\n[探针无效 · 演练作废] %s" % exc)
        print("退出码 4 = 环境/脚本错，不是产品缺陷。先修探针，再看判据。")
        sys.exit(4)
