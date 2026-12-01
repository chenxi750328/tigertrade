#!/usr/bin/env python3
"""TSK-DEL-0482 负控（判据能红）：sandbox 内变异 → 断言红 → 丢弃 sandbox，repo 零改动。

为什么必须住在这里（CTO 2026-12-01 第二席核验指出：红证必须住在可重建环境里）：
  原 /tmp/tg-mut-0482 负控随 /tmp 清理消失 ⇒ 事后无法复算，「真红过」与「以为它红过」不可区分。
  本脚本每次从 repo 现建一次性 sandbox（gate 是 parents[1] 自包含布局），跑完即弃 ⇒
  红证可无限重放，且**永不触碰** web/ 与 config/ 真件（比「改真文件再还原」安全：中途失败不留痕）。

三条负控：
  N1 放开限额（模块变异：单笔 + 日累计两个 raise 分支前置 `False and`）
     ⇒ gate_order_limits 必须 rc=3，红指纹 {G5a, G8a, G8b} 与环境无关
        （SDK 环境=4/7 且 G5b 绿，与 2026-11-30 原 /tmp 负控逐位一致；
         无 SDK 环境 G5b「不判」、3/6，超限探针穿透 broker 层仍按「未拒」判红）
  N2 配置回退占位（TBD_）⇒ 占位模式必须 rc=3，唯一红项 G5「总裁给定数值后应变绿」
     （出厂契约：占位必须红，总裁给值后同一份判据不改一字转绿）
  N3 规则序对调（_REASON_RULES 里「单日累计」与「超过上限」换位）
     ⇒ 精确码探针必须落到错误码 limit_exceeded（穷尽性门禁仍全绿）
        —— 「穷尽性 ≠ 选择性」的可复算证明：泛化项静默吞掉具体项，穷尽性断言一路是绿的

运行（2026-12-01 懒加载重构后，判据层顶层不再 import SDK —— 任何能 import
      web/positions_server 的 python3 即可；系统 python3 与
      /root/miniconda3/envs/emb-ai/bin/python 均已验证）：
  /usr/bin/python3 scripts/negctl_order_0482.py
  /root/miniconda3/envs/emb-ai/bin/python scripts/negctl_order_0482.py
退出码：0 基线全绿且三条负控全部按预期红 / 1 有负控未按预期（判据或模块坏了）/ 4 环境错
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
KNOWN_GOOD = "/root/miniconda3/envs/emb-ai/bin/python"


def _has_sdk() -> bool:
    """当前解释器是否装 tigeropen（决定 N1 指纹里 G5b 是判绿还是不判）。"""
    return subprocess.run([PY, "-c", "import tigeropen"],
                          capture_output=True).returncode == 0


HAS_SDK = _has_sdk()

GATE_LIMITS = "scripts/gate_order_limits.py"
GATE_AUDIT = "scripts/gate_order_audit.py"
SRV = "web/positions_server.py"
CFG = "config/order_limits.json"


def log(msg: str) -> None:
    print(msg, flush=True)


def check_env() -> None:
    # 判据层真实需求 = positions_server 可 import（2026-12-01 懒加载重构后，
    # SDK 只在真实下单/行情路径内 import，判据层顶层不再需要）。
    # 保持 rc=4「环境死」与 rc=3「判据红」机械分离（判据口径，不合并）。
    code = "import sys; sys.path.insert(0, %r); import positions_server" % str(ROOT / "web")
    r = subprocess.run([PY, "-c", code], capture_output=True, text=True)
    if r.returncode != 0:
        log("环境错(rc=4)：当前解释器无法 import web/positions_server")
        log("  解释器：%s" % PY)
        log("  本机已知可用：%s" % KNOWN_GOOD)
        log("  报错：%s" % (r.stderr.strip() or r.stdout.strip())[:200])
        sys.exit(4)


def make_sandbox(base: Path) -> None:
    (base / "scripts").mkdir(parents=True)
    (base / "config").mkdir(parents=True)
    shutil.copy(ROOT / GATE_LIMITS, base / GATE_LIMITS)
    shutil.copy(ROOT / GATE_AUDIT, base / GATE_AUDIT)
    # web/ 整目录克隆（528K）：positions_server 顶层 import tgauth（同级模块），
    # 且 tgauth/模块可能按 __file__ 相对路径读 web/.auth 等 —— 整目录克隆保证与真 web/ 同构
    shutil.copytree(ROOT / "web", base / "web",
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(ROOT / CFG, base / CFG)


def mutate(path: Path, old: str, new: str, what: str) -> None:
    txt = path.read_text(encoding="utf-8")
    n = txt.count(old)
    if n != 1:
        raise AssertionError("变异锚点不唯一（%d 处，期望 1 处）：%s" % (n, what))
    path.write_text(txt.replace(old, new), encoding="utf-8")


def run_gate(sbx: Path, gate: str):
    r = subprocess.run([PY, str(sbx / gate), "--json"], capture_output=True, text=True, cwd=str(sbx))
    try:
        j = json.loads(r.stdout)
    except Exception:
        j = None
    return r.returncode, j, r.stdout, r.stderr


def item_ids(j: dict):
    return {it["name"].split(" ")[0]: it for it in j.get("items", [])}


# ---------------------------------------------------------------- N1 放开限额（模块变异）
N1_SINGLE_OLD = "    if notional > max_notional:"
N1_SINGLE_NEW = "    if False and notional > max_notional:"
N1_DAILY_OLD = "    if used + notional > max_daily:"
N1_DAILY_NEW = "    if False and used + notional > max_daily:"
N1_RED = ("G5a", "G8a", "G8b")
# values 模式共 7 项：G5a G5b G8a G8b G4 G6 G7（占位项 G1/G2/G3/G5 只出现在 placeholder 模式）
N1_GREEN = ("G5b", "G4", "G6", "G7")


def n1(sbx: Path):
    mutate(sbx / SRV, N1_SINGLE_OLD, N1_SINGLE_NEW, "单笔限额分支")
    mutate(sbx / SRV, N1_DAILY_OLD, N1_DAILY_NEW, "日累计限额分支")
    rc, j, out, err = run_gate(sbx, GATE_LIMITS)
    bad = []
    if rc != 3:
        bad.append("期望 rc=3，实际 rc=%s" % rc)
    if j:
        ids = item_ids(j)
        for rid in N1_RED:
            if not (rid in ids and ids[rid]["ok"] is False):
                bad.append("%s 未按预期红（%s）" % (rid, ids.get(rid, {}).get("detail", "缺失")))
        # 红指纹 {G5a,G8a,G8b} 与环境无关；绿集环境相关：
        # G5b（未超限放行）需穿透到 broker 层 ⇒ 无 SDK 环境判「不判」(ok=None) 而非绿
        green = N1_GREEN if HAS_SDK else tuple(g for g in N1_GREEN if g != "G5b")
        for rid in green:
            if not (rid in ids and ids[rid]["ok"] is True):
                bad.append("%s 意外变红（%s）" % (rid, ids.get(rid, {}).get("detail", "缺失")))
        exp_passed, exp_total = len(green), 7 if HAS_SDK else 6
        if j.get("passed") != exp_passed or j.get("total") != exp_total:
            bad.append("通过数 %s/%s ≠ %s/%s" % (j.get("passed"), j.get("total"), exp_passed, exp_total))
        if not HAS_SDK and not (ids.get("G5b", {}).get("ok") is None):
            bad.append("无 SDK 环境 G5b 应不判(ok=None)，实际 %s" % ids.get("G5b", {}).get("ok"))
    else:
        bad.append("gate 输出不可解析：%s" % (err or out)[:200])
    env_note = "SDK 环境" if HAS_SDK else "无 SDK 环境（G5b 不判）"
    return rc, bad, ("放开单笔+日累计限额 ⇒ 红={G5a,G8a,G8b}（%s；原 /tmp 负控指纹在 SDK 环境为 4/7）"
                     % env_note)


# ---------------------------------------------------------------- N2 配置回退占位
def n2(sbx: Path):
    (sbx / CFG).write_text(json.dumps(
        {"single_limit": "TBD_single_limit", "daily_limit": "TBD_daily_limit"},
        ensure_ascii=False, indent=2), encoding="utf-8")
    rc, j, out, err = run_gate(sbx, GATE_LIMITS)
    bad = []
    if rc != 3:
        bad.append("期望 rc=3，实际 rc=%s" % rc)
    if j:
        reds = [it["name"].split(" ")[0] for it in j.get("items", []) if not it["ok"]]
        if reds != ["G5"]:
            bad.append("红项应为 [G5]，实际 %s" % reds)
        if j.get("mode") != "placeholder":
            bad.append("模式应为 placeholder，实际 %r" % j.get("mode"))
    else:
        bad.append("gate 输出不可解析：%s" % (err or out)[:200])
    return rc, bad, "配置回退 TBD_ 占位 ⇒ 期望 rc=3、唯一红项 G5「总裁给定数值后应变绿」"


# ---------------------------------------------------------------- N3 规则序对调（穷尽性 ≠ 选择性）
N3_SWAP_OLD = ('    ("单日累计", "limit_daily_exceeded"),\n'
               '    ("超过上限", "limit_exceeded"),')
N3_SWAP_NEW = ('    ("超过上限", "limit_exceeded"),\n'
               '    ("单日累计", "limit_daily_exceeded"),')

PROBE = r'''
import datetime, json, os, sys
sys.path.insert(0, %r)
os.environ.pop("TG_MAX_NOTIONAL", None)
os.environ["TG_MAX_DAILY"] = "6481.50"
import positions_server as ps
ledger = %r
ps.ORDER_LOG = ledger
ps._recent_orders.clear()
today = datetime.datetime.now().strftime("%%Y-%%m-%%dT%%H:%%M:%%S")
with open(ledger, "w", encoding="utf-8") as f:
    f.write(json.dumps({"mode": "submit", "symbol": "GLD", "side": "BUY", "qty": 1,
                        "price": 4321.0, "result": "placed", "notional": 4321.0,
                        "order_id": "SEED-N3", "ts": today}, ensure_ascii=False) + "\n")
ps._recent_orders.clear()
try:
    ps._order_check("GLD", "BUY", 1, 2592.6)
    print("NO_REJECT")
except ps.OrderError as e:
    print("REJECT:" + str(e))
    print("CODE:" + ps._reason_of(str(e)))
'''


def probe_code(sbx: Path) -> str:
    with tempfile.NamedTemporaryFile(suffix=".jsonl", delete=False) as f:
        led = f.name
    try:
        r = subprocess.run([PY, "-c", PROBE % (str(sbx / "web"), led)],
                           capture_output=True, text=True)
        for line in r.stdout.splitlines():
            if line.startswith("CODE:"):
                return line.split(":", 1)[1]
        raise AssertionError("探针无 CODE 输出：%s %s" % (r.stdout[:200], r.stderr[:200]))
    finally:
        os.unlink(led)


def n3(sbx: Path):
    base_code = probe_code(sbx)
    mutate(sbx / SRV, N3_SWAP_OLD, N3_SWAP_NEW, "_REASON_RULES 序对调")
    swapped_code = probe_code(sbx)
    rc_l, j_l, out_l, err_l = run_gate(sbx, GATE_LIMITS)
    rc_a, j_a, out_a, err_a = run_gate(sbx, GATE_AUDIT)
    bad = []
    if base_code != "limit_daily_exceeded":
        bad.append("基线精确码应为 limit_daily_exceeded，实际 %r" % base_code)
    if swapped_code != "limit_exceeded":
        bad.append("对调后精确码应落到错误码 limit_exceeded，实际 %r" % swapped_code)
    # 盲点证明：两个穷尽性门禁在对调后仍全绿（覆盖了所有输入 ≠ 每个输入落到对的格）
    if rc_l != 0 or (j_l and j_l.get("passed") != j_l.get("total")):
        bad.append("gate_order_limits 在对调后应变绿（盲点），实际 rc=%s" % rc_l)
    if rc_a != 0 or (j_a and j_a.get("passed") != j_a.get("total")):
        bad.append("gate_order_audit 在对调后应变绿（盲点），实际 rc=%s" % rc_a)
    return 0, bad, ("基线精确码=%s → 对调后=%s；两穷尽性门禁仍全绿（rc=%s/%s）"
                    % (base_code, swapped_code, rc_l, rc_a))


def main() -> int:
    check_env()
    log("=== TSK-DEL-0482 负控（判据能红）===")
    log("解释器：%s" % PY)
    log("布局：每次现建 sandbox（%s），repo 真件零改动" % "临时目录")
    results = []
    with tempfile.TemporaryDirectory(prefix="negctl-0482-") as td:
        for i, (name, fn) in enumerate((("N1", n1), ("N2", n2), ("N3", n3))):
            sbx = Path(td) / ("sbx%d" % i)
            make_sandbox(sbx)
            log("\n[%s] %s" % (name, fn.__doc__ or ""))
            _, bad, expect = fn(sbx)
            ok = not bad
            log("  期望：%s" % expect)
            if ok:
                log("  结果：按预期红 ✓")
            else:
                for b in bad:
                    log("  ✗ %s" % b)
            results.append((name, ok))
    log("\n=== 汇总 ===")
    for name, ok in results:
        log("  [%s] %s" % ("PASS" if ok else "FAIL", name))
    all_ok = all(ok for _, ok in results)
    log("\n%s" % ("负控全过：判据能红，红指纹可复算" if all_ok
                else "负控有红项未按预期 ⇒ 判据或模块已坏，禁止交付"))
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
