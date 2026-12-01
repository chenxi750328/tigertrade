#!/usr/bin/env python3
"""TSK-DEL-0482 限额门禁：占位符必须红，总裁填值后同一份判据不改一字必须绿。

设计口径（来自 VP 2026-11-26 20:22 更正的 ①②③）：
  ① 限额数值由总裁给定，开发不得自拟 ⇒ 出厂必须是 TBD 占位，且判据在占位上必须 rc≠0
  ② 我负责取值路径：配置项名 / 读取处 / 生效点 / 缺失行为（缺失必须红，不得回落）
  ③ 总裁给定数值后，同一套判据不改一字应变绿 ⇒ 判据里**不得出现任何金额字面量**，
     一切阈值都由「当前配置值 × 相对系数」推出来

本判据不判什么（AC ⑧ 要求自报）：
  - 不判页面视觉是否正确（「操作」tab 长什么样、弹窗排版）
  - 不判额度是否合理（数值由总裁定，本脚本只判路径通不通）
  - 不判券商侧真实受理（全程离线，_tc 被打桩，不产生任何真实订单）
  - 不判二次确认交互（那部分由 scripts/gate_order_confirm.py 负责）

用法：
  python3 scripts/gate_order_limits.py            # 真判
  python3 scripts/gate_order_limits.py --json
退出码：0 全绿 / 3 有红项 / 4 环境错（无法判）
"""
import argparse
import ast
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
CFG = ROOT / "config" / "order_limits.json"
SRV = WEB / "positions_server.py"

PLACEHOLDER = "TBD_"


def _load_mod():
    """导入被测模块。模块只在 __main__ 下起服务，import 不会监听端口。"""
    sys.path.insert(0, str(WEB))
    import positions_server as ps
    return ps


class FakeContract:
    symbol = "GLD"
    market = "US"


class FakeTC:
    def get_contract(self, *a, **k):
        return FakeContract()


def _harden(ps, ledger_path):
    """把联网与真实台账都换掉，保证判据离线且不写真实 .orders.jsonl。"""
    ps._tc = lambda: FakeTC()
    ps.ORDER_LOG = str(ledger_path)
    ps._recent_orders.clear()


def _expect_refuse(ps, label, want_in_msg):
    """要求 _order_check 拒绝，且文案里出现指定关键词。"""
    try:
        ps._order_check("GLD", "BUY", 1, 1.0)
    except ps.OrderError as exc:
        msg = str(exc)
        if want_in_msg and want_in_msg not in msg:
            return False, "%s：拒绝文案里没有「%s」，实际=%s" % (label, want_in_msg, msg)
        return True, "%s：已拒绝（%s）" % (label, msg)
    except Exception as exc:  # noqa: BLE001
        return False, "%s：抛了非 OrderError（%r），拒绝原因不可判读" % (label, exc)
    return False, "%s：竟然放行了 —— 占位/缺失被当成合法值" % label


def _source_checks():
    """静态判据：不许有数值默认值；提交与预览两条路径都必须走 _order_check。"""
    out = []
    src = SRV.read_text(encoding="utf-8")
    bad = [ln.strip() for ln in src.splitlines()
           if "environ.get(" in ln and "TG_MAX" in ln]
    out.append((not bad, "G4 限额无数值默认值",
                "0 处 os.environ.get(\"TG_MAX…\", <默认>)" if not bad
                else "仍存在带默认值的读取：%s" % bad))

    tree = ast.parse(src)
    callers = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in ("order_preview", "place_order"):
            hit = any(isinstance(n, ast.Call) and getattr(n.func, "id", "") == "_order_check"
                      for n in ast.walk(node))
            callers[node.name] = hit
    both = all(callers.get(k) for k in ("order_preview", "place_order"))
    out.append((both, "G6 预览与提交两路径都走 _order_check",
                "order_preview=%s place_order=%s" % (callers.get("order_preview"),
                                                     callers.get("place_order"))))
    return out


def _cross_restart(ps, ledger):
    """日累计必须跨重启保持：新进程重新读台账即可复现，不依赖进程内状态。"""
    today = __import__("datetime").datetime.now().strftime("%Y-%m-%d")
    ledger.write_text(json.dumps({"mode": "submit", "result": "placed",
                                  "notional": 4321.0, "ts": today + "T00:00:00"}) + "\n",
                      encoding="utf-8")
    ps.ORDER_LOG = str(ledger)
    in_proc = ps._daily_notional()
    code = ("import sys;sys.path.insert(0,%r);import positions_server as p;"
            "p.ORDER_LOG=%r;print(p._daily_notional())" % (str(WEB), str(ledger)))
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    fresh = float(res.stdout.strip() or -1)
    ok = in_proc == 4321.0 and fresh == 4321.0
    return ok, "G7 日累计跨重启保持", "同进程=%.2f 新进程=%.2f（期望 4321.00）" % (in_proc, fresh)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    # ★ 2026-11-29 加：--config 让「给定数值后转 7/7」变成可复算的判定路径，
    #   而不需要改动产品配置 config/order_limits.json（改真文件再还原，中途失败会留下数值）。
    ap.add_argument("--config", default=None,
                    help="限额配置文件路径（默认读产品配置；复算数值模式请指向 /tmp 下的副本）")
    a = ap.parse_args()

    cfg_path = Path(a.config) if a.config else CFG
    if not cfg_path.exists():
        print("环境错：找不到 %s" % cfg_path)
        return 4
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    single = str(cfg.get("single_limit", ""))
    daily = str(cfg.get("daily_limit", ""))

    placeholder_mode = single.startswith(PLACEHOLDER) or daily.startswith(PLACEHOLDER)

    # ★ 2026-11-29 加：--config 必须**同时**驱动被测模块，否则会出现混合状态 ——
    #   判据读数值、模块读占位符 ⇒ 模块把一切都拒，G5a「超限必须拒绝」变成**假绿**
    #   （它拒绝的理由是占位符，不是超限）。模块是环境变量优先（_LIMIT_ENV），
    #   所以这里把配置里的数值同步进环境，使"判据阈值"与"模块限额"同源同值。
    if a.config and not placeholder_mode:
        os.environ["TG_MAX_NOTIONAL"] = single
        os.environ["TG_MAX_DAILY"] = daily
    ps = _load_mod()
    results = []
    with tempfile.TemporaryDirectory() as td:
        ledger = Path(td) / "orders.jsonl"
        ledger.write_text("", encoding="utf-8")

        if placeholder_mode:
            # 占位模式：必须红。这个分支本身就是「判据在占位上返回红」的证据。
            _harden(ps, ledger)
            ok1, m1 = _expect_refuse(ps, "G1 占位符拒绝下单", "占位符")
            results.append((ok1, "G1 配置为占位符时必须拒绝下单", m1))

            os.environ["TG_MAX_NOTIONAL"] = ""
            ok2, m2 = _expect_refuse(ps, "G2 空值拒绝下单", "为空")
            del os.environ["TG_MAX_NOTIONAL"]
            results.append((ok2, "G2 空值必须拒绝下单", m2))

            os.environ["TG_MAX_NOTIONAL"] = "not-a-number"
            ok3, m3 = _expect_refuse(ps, "G3 非数字拒绝下单", "不是数字")
            del os.environ["TG_MAX_NOTIONAL"]
            results.append((ok3, "G3 非数字必须拒绝下单", m3))

            results += [(ok, n, d) for ok, n, d in _source_checks()]
            results.append((False, "G5 总裁给定数值后应变绿",
                            "当前仍是占位符 %r / %r ⇒ 限额不可用，本门禁判红（rc=3）"
                            % (single, daily)))
        else:
            # 已给值模式：同一份判据，不改一字，应当全绿
            _harden(ps, ledger)
            try:
                lim = float(single)
            except ValueError:
                results.append((False, "G5 配置值必须是数字", "single_limit=%r" % single))
                lim = None

            if lim:
                # 阈值全部由配置值推导，脚本里不出现任何金额字面量
                ok_hi, m_hi = _expect_refuse(
                    ps, "G5a 超限拒绝", "超过上限")
                ps._recent_orders.clear()
                try:
                    _c, _q, _p, _n = ps._order_check("GLD", "BUY", 1, lim * 1.01)
                    hi_ok, hi_m = False, "G5a 超限未拒绝：notional=%.2f > 上限 %.2f" % (_n, lim)
                except ps.OrderError as exc:
                    # ★ 2026-11-29：只验"被拒"不够 —— 接受任何 OrderError 等于允许
                    #   「因为别的原因被拒」冒充「因为超限被拒」。占位符就是这样冒充通过的：
                    #   明细写着「仍是占位符 TBD_single_limit」却报 PASS。
                    #   故断言拒绝**理由**必须含上限金额本身。
                    _m = str(exc)
                    _amt = "%.2f" % lim
                    if _amt in _m:
                        hi_ok, hi_m = True, "G5a 超限已拒绝（%s）" % _m
                    else:
                        hi_ok, hi_m = False, (
                            "G5a 被拒但理由不含上限金额 %s ⇒ 不是超限拒绝（%s）" % (_amt, _m))
                except ModuleNotFoundError as exc:  # noqa: BLE001
                    if "tigeropen" in (getattr(exc, "name", "") or ""):
                        # 超限单穿过了限额检查、落到 broker 层（SDK import 失败/被打桩受理）
                        # ⇒ 限额没有拒它 ⇒ 正是 G5a 该红的信号（干净环境下 SDK 死、语义相同）
                        hi_ok, hi_m = False, (
                            "G5a 超限未被限额拒绝（穿透到 broker 层；环境无 SDK：%s）" % exc)
                    else:
                        raise
                results.append((hi_ok, "G5a 超过单笔上限必须拒绝", hi_m))

                ps._recent_orders.clear()
                # G5b「放行」需走到合约解析（import SDK 类型 SecurityType）；
                # 环境无 tigeropen SDK 时本项机械判「不判」而非「判据红」
                # （「环境死」与「判据红」分离，2026-12-01 TSK-DEL-0482）
                lo_ok, lo_m = None, None
                try:
                    _c, _q, _p, _n = ps._order_check("GLD", "BUY", 1, lim * 0.5)
                    lo_ok, lo_m = True, "G5b 未超限已放行（notional=%.2f ≤ %.2f）" % (_n, lim)
                except ps.OrderError as exc:
                    lo_ok, lo_m = False, "G5b 未超限竟被拒（%s）" % exc
                except ModuleNotFoundError as exc:  # noqa: BLE001
                    if "tigeropen" in (getattr(exc, "name", "") or ""):
                        lo_m = "不判（环境：无 tigeropen SDK）"
                    else:
                        raise
                results.append((lo_ok, "G5b 未超单笔上限必须放行", lo_m))

            # ---- G8 两向自证：拒绝文案必须含**实时金额**，且数字随输入变化 ----
            # 「含金额」不够：写死的文案也会含一个金额。真正的判据是**数字跟着输入动** ——
            # 同一模板喂不同本笔金额，文案里的数必须随之改变；若不改变，说明文案是写死的。
            def _msg_for(qty, price):
                ps._recent_orders.clear()
                try:
                    ps._order_check("GLD", "BUY", qty, price)
                except ps.OrderError as exc:
                    return str(exc)
                except ModuleNotFoundError as exc:  # noqa: BLE001
                    if "tigeropen" in (getattr(exc, "name", "") or ""):
                        # 穿透到 broker 层 ⇒ 限额没有拒 ⇒ 无拒绝文案 ⇒ 判红（与 SDK 环境一致）
                        return ""
                    raise
                return ""

            if lim:
                px = lim * 1.01
                n1, n2 = 1 * px, 2 * px
                m1, m2 = _msg_for(1, px), _msg_for(2, px)
                live = (("%.2f" % n1) in m1 and ("%.2f" % n2) in m2
                        and ("%.2f" % n1) not in m2 and ("%.2f" % lim) in m1)
                results.append((live, "G8a 单笔拒绝文案含实时金额且随本笔金额变化",
                                "本笔 %.2f → 「%s」；本笔 %.2f → 「%s」" % (n1, m1, n2, m2)))

                # 日累计方向：塞一笔今日已成交，再让本笔撞日限额（走产品自带 TG_MAX_DAILY 通道）
                used = 4321.00
                import datetime as _dt
                with open(ledger, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"mode": "submit", "symbol": "GLD", "side": "BUY",
                                        "qty": 1, "price": used, "result": "placed",
                                        "notional": used, "order_id": "SEED-G8",
                                        "ts": _dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")},
                                       ensure_ascii=False) + "\n")
                dl = used * 1.5            # 日限额：已用 4321 + 本笔 > 上限
                this_n = used * 0.6
                os.environ["TG_MAX_DAILY"] = "%.2f" % dl
                try:
                    ps._recent_orders.clear()
                    try:
                        ps._order_check("GLD", "BUY", 1, this_n)
                        d_ok, d_msg = False, "日限额未拦截（本笔 %.2f，已用 %.2f，上限 %.2f）" % (this_n, used, dl)
                    except ps.OrderError as exc:
                        d_msg = str(exc)
                        d_ok = all(("%.2f" % v) in d_msg for v in (used, this_n, dl))
                    except ModuleNotFoundError as exc:  # noqa: BLE001
                        if "tigeropen" in (getattr(exc, "name", "") or ""):
                            # 穿透到 broker 层 ⇒ 日限额没有拦 ⇒ 判红（与 SDK 环境语义一致）
                            d_msg = "穿透到 broker 层（日限额未拦截；环境无 SDK：%s）" % exc
                            d_ok = False
                        else:
                            raise
                finally:
                    del os.environ["TG_MAX_DAILY"]
                results.append((d_ok, "G8b 日累计拒绝文案同时含 已用/本笔/上限 三个实时金额",
                                "已用 %.2f 本笔 %.2f 上限 %.2f → 「%s」" % (used, this_n, dl, d_msg)))

            results += [(ok, n, d) for ok, n, d in _source_checks()]
            ok7, n7, d7 = _cross_restart(ps, ledger)
            results.append((ok7, n7, d7))

    # ok=None = 不判（环境缺件，如无 tigeropen SDK），不计入分母——
    # 「环境死」与「判据红」机械分离（rc 仍 0=全绿 / 3=判据红 / 4=环境错）
    judged = [r for r in results if r[0] is not None]
    passed = sum(1 for ok, _, _ in judged if ok)
    total = len(judged)
    skipped = len(results) - total
    if a.json:
        print(json.dumps({"mode": "placeholder" if placeholder_mode else "values",
                          "config": {"single_limit": single, "daily_limit": daily},
                          "passed": passed, "total": total, "skipped": skipped,
                          "items": [{"ok": o, "name": n, "detail": d} for o, n, d in results]},
                         ensure_ascii=False, indent=2))
    else:
        print("=== TSK-DEL-0482 限额门禁 ===")
        print("模式：%s   single=%r  daily=%r"
              % ("占位（应红）" if placeholder_mode else "已给值（应绿）", single, daily))
        for ok, name, detail in results:
            print("  [%s] %s\n         %s"
                  % ("PASS" if ok else ("SKIP" if ok is None else "FAIL"), name, detail))
        print("\n%d/%d 通过%s" % (passed, total,
                                 "，%d 项不判（环境）" % skipped if skipped else ""))
        print("本判据不判：页面视觉、额度是否合理、券商真实受理、二次确认交互")
    return 0 if passed == total else 3


if __name__ == "__main__":
    sys.exit(main())
