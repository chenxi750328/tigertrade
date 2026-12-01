#!/usr/bin/env python3
"""老虎证券风格 · 持仓与操作只读页面服务（自建）。

- 数据真源: tigeropen API；**账户不写死在代码里**，来自 accounts.json / 本地 openapicfg* 配置
- 账户档案: 页面顶部可切换（真实账户 / DEMO 模拟盘 / 其它本地配置文件）
- 红线: 未选择档案时拒绝一切查询与下单；自动发现的配置默认只读
- 端口: 8791（避开已占用的 8766/8767/8768）
- 运行: /root/miniconda3/envs/emb-ai/bin/python web/positions_server.py
"""
import json
import os
import socket
import sys
import threading
import time
import traceback
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import urllib3

import tgauth

# 账户号一律不写死在代码里：见 accounts.json（本地，已 gitignore）与页面顶部切换器。
CONFIG_DIR = os.environ.get("TG_CONFIG_DIR", "/home/cx/openapicfg_dem")  # 仅作扫描根缺省参考
PORT = int(os.environ.get("PORT", "8791"))
WEB_DIR = os.path.dirname(os.path.abspath(__file__))


def _default_gateway():
    """WSL 下 Windows 宿主 = 默认网关；宿主的 7890 是美线代理。"""
    try:
        with open("/proc/net/route", "r", encoding="utf-8") as f:
            for line in f.readlines()[1:]:
                parts = line.split()
                if len(parts) > 2 and parts[1] == "00000000":
                    h = int(parts[2], 16)
                    return ".".join(str((h >> s) & 0xFF) for s in (0, 8, 16, 24))
    except Exception:  # noqa: BLE001
        pass
    return ""


def _pick_proxy():
    env = (os.environ.get("TG_PROXY") or "").strip()
    if env:
        return env
    if (os.environ.get("TG_NO_PROXY") or "").strip() in ("1", "true", "yes"):
        return ""
    gw = _default_gateway()
    return "http://%s:7890" % gw if gw else ""


def _proxy_alive(proxy):
    """代理端口能不能连上（连不上就回落直连，并大声报警）。"""
    try:
        host, _, port = proxy.split("//", 1)[1].partition(":")
        with socket.create_connection((host, int(port or 80)), timeout=3):
            return True
    except Exception:  # noqa: BLE001
        return False


PROXY = _pick_proxy()
if PROXY and _proxy_alive(PROXY):
    EGRESS = "proxy(%s)" % PROXY
elif PROXY:
    EGRESS = "DIRECT(!) 代理 %s 不可达，已回落直连" % PROXY
    PROXY = ""
else:
    EGRESS = "DIRECT"

_EGRESS_POOL_READY = False


def _ensure_egress_pool():
    """把 tigeropen 的 http_pool 换成代理池（懒加载 import，2026-12-01 TSK-DEL-0482）。

    原来在模块顶层换：模块顶层的 5 个 tigeropen import 会让只依赖 _order_check /
    _reason_of 的判据/门禁层在干净解释器下 import 失败，「环境死」与「判据红」
    不可区分（CTO 红线：红证必须住在可重建环境里）。
    urllib3 的 PoolManager 不读 HTTP_PROXY 环境变量，必须显式换成 ProxyManager，
    否则请求直连出境（国内 IP），券商按“境内投资者”限制只允许平仓/减仓。
    线程安全：_clients_for 在 _LOCK 内调用；--egress 探针单线程调用。
    """
    global _EGRESS_POOL_READY
    if _EGRESS_POOL_READY:
        return
    _EGRESS_POOL_READY = True
    if PROXY:
        import tigeropen.common.util.web_utils as _wu
        _wu.http_pool = urllib3.ProxyManager(PROXY, timeout=urllib3.Timeout(connect=10, read=30))

# ================= 账户档案（多账户 / 本地配置文件选择）=================
# 设计口径（2026-11-24）：
#   1. 真实账号**不写进代码**，一律来自 accounts.json 或本地 properties 原文；
#   2. profiles 只从**白名单根目录下的 openapicfg* 目录**发现，页面不接受任意路径输入
#      （避免路径穿越 / 读到任意文件）；
#   3. 当前选中档案是**服务端全局状态**（单用户本地页），并显示在页面顶部横幅；
#      clients 按 props 路径缓存，切换档案不重建进程。
PROFILES_FILE = os.path.join(WEB_DIR, "accounts.json")
ACTIVE_FILE = os.path.join(WEB_DIR, ".active-profile.json")
SCAN_ROOTS = [r.strip() for r in
              (os.environ.get("TG_SCAN_ROOTS") or "/home/cx,/home/cx/tigertrade").split(",")
              if r.strip()]

_LOCK = threading.RLock()
_CLIENTS = {}                                  # props_path -> (TradeClient, QuoteClient)
_STATE = {"profiles": [], "active": None}


def _read_props(props_path):
    """从 properties **原文**读 env/account/tiger_id。

    注意：不能从 cfg 对象读 —— 实测 getattr(cfg,'env') 恒为 None（文件里有 env=PROD，
    对象上没解析出来），从对象读会被误读成「未配置环境」。
    """
    meta = {}
    p = os.path.join(props_path, "tiger_openapi_config.properties")
    try:
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                k = k.strip()
                if k in ("env", "account", "tiger_id"):
                    meta[k] = v.strip()
    except Exception:  # noqa: BLE001
        pass
    return meta


def _discover_configs():
    """白名单根目录下扫描 openapicfg* 目录（只读 properties，不执行任何东西）。"""
    found = []
    for root in SCAN_ROOTS:
        try:
            names = sorted(os.listdir(root))
        except Exception:  # noqa: BLE001
            continue
        for n in names:
            if not n.startswith("openapicfg") or "example" in n.lower():
                continue          # example 占位件不是可用配置，且不得当证据
            p = os.path.join(root, n)
            if not os.path.isdir(p):
                continue
            meta = _read_props(p)
            if not meta.get("tiger_id"):
                continue
            found.append({
                "id": "cfg:" + n,
                "label": "%s（%s · 账户 %s）" % (n, meta.get("env") or "?",
                                                meta.get("account") or "?"),
                "props": p,
                "account": meta.get("account") or "",
                "env": meta.get("env") or "",
                "tiger_id": meta.get("tiger_id") or "",
                "allow_order": False,          # 自动发现的配置默认只读
                "source": "扫描本地配置",
            })
    return found


def _load_manifest():
    try:
        with open(PROFILES_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data.get("profiles") or []
    except FileNotFoundError:
        return []
    except Exception as e:  # noqa: BLE001
        print("[profiles] accounts.json 解析失败：%s" % e, file=sys.stderr)
        return []


def _worker_get(path, timeout=60):
    """转发到策略 worker（独立进程）。worker 没起来也不影响页面本身。"""
    import urllib.request
    url = "http://127.0.0.1:%s%s" % (os.environ.get("TG_WORKER_PORT", "8792"), path)
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": "策略 worker 未运行（%s）: %s" % (url, e)}


def strategy_health():
    return _worker_get("/health", 10)


def strategy_signal():
    return _worker_get("/signal", 90)


def reload_profiles():
    """显式档案（accounts.json）在前，自动发现的本地配置在后；同 props 以显式档案为准。"""
    with _LOCK:
        profiles, seen = [], set()
        for raw in _load_manifest():
            props = str(raw.get("props") or "").strip()
            if not props or not os.path.isdir(props):
                continue
            meta = _read_props(props)
            profiles.append({
                "id": str(raw.get("id") or ("cfg:" + os.path.basename(props))),
                "label": str(raw.get("label") or os.path.basename(props)),
                "props": props,
                "account": str(raw.get("account") or meta.get("account") or ""),
                "env": meta.get("env") or "",
                "tiger_id": meta.get("tiger_id") or "",
                "allow_order": bool(raw.get("allow_order", False)),
                "default": bool(raw.get("default", False)),
                "source": "accounts.json",
            })
            seen.add(props)
        for path in _load_custom():
            try:
                prof = _profile_from_path(path)
            except Exception:  # noqa: BLE001
                continue
            if prof["props"] in seen:
                continue
            profiles.append(prof)
            seen.add(prof["props"])
        for prof in _discover_configs():
            if prof["props"] in seen:
                continue
            profiles.append(prof)
            seen.add(prof["props"])

        try:
            with open(ACTIVE_FILE, "r", encoding="utf-8") as f:
                want = (json.load(f) or {}).get("id")
        except Exception:  # noqa: BLE001
            want = None
        if not want:
            want = next((p["id"] for p in profiles if p.get("default")), None)
        active = next((p for p in profiles if p["id"] == want), None) or (profiles[0] if profiles else None)

        _STATE["profiles"], _STATE["active"] = profiles, active
        return active


def _profile():
    """当前档案；没有档案就抛错 —— **绝不回落到代码里写死的账号**。"""
    prof = _STATE.get("active")
    if not prof:
        raise OrderError("未选择账户档案：请在页面顶部选择账户 / 本地配置文件")
    return prof


def _acct():
    return _profile()["account"]


def _clients_for(prof):
    with _LOCK:
        key = prof["props"]
        if key not in _CLIENTS:
            from tigeropen.tiger_open_config import TigerOpenClientConfig
            from tigeropen.trade.trade_client import TradeClient
            from tigeropen.quote.quote_client import QuoteClient
            _ensure_egress_pool()
            cfg = TigerOpenClientConfig(props_path=key)
            _CLIENTS[key] = (TradeClient(cfg), QuoteClient(cfg))
        return _CLIENTS[key]


def _tc():
    return _clients_for(_profile())[0]


def _qc():
    return _clients_for(_profile())[1]


def public_profiles():
    with _LOCK:
        return {"active": (_STATE.get("active") or {}).get("id"),
                "profiles": [{"id": p["id"], "label": p["label"], "account": p["account"],
                              "env": p["env"], "props": p["props"],
                              "allow_order": p["allow_order"], "source": p["source"]}
                             for p in _STATE["profiles"]]}


def set_active_profile(pid):
    with _LOCK:
        for p in _STATE["profiles"]:
            if p["id"] == pid:
                _STATE["active"] = p
                try:
                    with open(ACTIVE_FILE, "w", encoding="utf-8") as f:
                        json.dump({"id": pid}, f)
                except Exception:  # noqa: BLE001
                    pass
                return p
    raise OrderError("未知的账户档案：%s" % pid)



CUSTOM_FILE = os.path.join(WEB_DIR, ".custom-profiles.json")


def _under_allowed(path):
    """只允许白名单根目录下的路径（防路径穿越 / 任意文件读取）。"""
    rp = os.path.realpath(path)
    for root in SCAN_ROOTS:
        rr = os.path.realpath(root)
        if rp == rr or rp.startswith(rr + os.sep):
            return True
    return False


def _load_custom():
    try:
        with open(CUSTOM_FILE, "r", encoding="utf-8") as f:
            return [x for x in (json.load(f) or []) if isinstance(x, str)]
    except Exception:  # noqa: BLE001
        return []


def _save_custom(paths):
    try:
        with open(CUSTOM_FILE, "w", encoding="utf-8") as f:
            json.dump(sorted(set(paths)), f, ensure_ascii=False, indent=1)
    except Exception:  # noqa: BLE001
        pass


def _profile_from_path(props, source="手动选择", allow_order=False):
    meta = _read_props(props)
    if not meta.get("tiger_id"):
        raise OrderError("该目录没有 tiger_openapi_config.properties，或缺少 tiger_id")
    base = os.path.basename(props.rstrip("/")) or props
    return {"id": "path:" + os.path.realpath(props), "label": "%s（%s · 账户 %s）"
            % (base, meta.get("env") or "?", meta.get("account") or "?"),
            "props": os.path.realpath(props), "account": meta.get("account") or "",
            "env": meta.get("env") or "", "tiger_id": meta.get("tiger_id") or "",
            "allow_order": bool(allow_order), "source": source}


def browse(q=None):
    """浏览本地配置文件（只在白名单根目录内）。返回子目录 + 哪些是可用配置。"""
    path = (q or {}).get("path") if isinstance(q, dict) else q
    target = os.path.realpath(path or (SCAN_ROOTS[0] if SCAN_ROOTS else "/home/cx"))
    if not _under_allowed(target):
        raise OrderError("路径不在允许范围内：%s" % target)
    if not os.path.isdir(target):
        raise OrderError("不是目录：%s" % target)
    meta = _read_props(target)
    dirs = []
    try:
        names = sorted(os.listdir(target))
    except Exception:  # noqa: BLE001
        names = []
    for n in names:
        if n.startswith("."):
            continue
        fp = os.path.join(target, n)
        try:
            if not os.path.isdir(fp):
                continue
        except OSError:
            continue
        m = _read_props(fp)
        dirs.append({"name": n, "path": fp, "is_config": bool(m.get("tiger_id")),
                     "env": m.get("env") or "", "account": m.get("account") or ""})
    parent = os.path.dirname(target)
    return {"path": target,
            "parent": parent if parent != target and _under_allowed(parent) else "",
            "roots": SCAN_ROOTS,
            "is_config": bool(meta.get("tiger_id")),
            "env": meta.get("env") or "", "account": meta.get("account") or "",
            "dirs": dirs[:300]}


def add_profile(path):
    """把用户选定的本地配置加入档案列表并立即切换（自动发现的仍默认只读）。"""
    if not path:
        raise OrderError("未提供配置路径")
    rp = os.path.realpath(str(path))
    if os.path.isfile(rp) and rp.endswith(".properties"):
        rp = os.path.dirname(rp)
    if not _under_allowed(rp):
        raise OrderError("路径不在允许范围内：%s" % rp)
    prof = _profile_from_path(rp)
    with _LOCK:
        # 同一份配置 + 同一账户已在列表里 ⇒ 不重复添加，直接切过去
        dup = next((x for x in _STATE["profiles"]
                    if os.path.realpath(x["props"]) == prof["props"]
                    and x["account"] == prof["account"]), None)
        if dup is not None:
            _STATE["active"] = dup
            with open(ACTIVE_FILE, "w", encoding="utf-8") as f:
                json.dump({"id": dup["id"]}, f)
            return dup
        if not any(x["id"] == prof["id"] for x in _STATE["profiles"]):
            _STATE["profiles"].insert(0, prof)
        paths = [x for x in _load_custom() if x != rp]
        paths.append(rp)
        _save_custom(paths)
        _STATE["active"] = next(x for x in _STATE["profiles"] if x["id"] == prof["id"])
        with open(ACTIVE_FILE, "w", encoding="utf-8") as f:
            json.dump({"id": prof["id"]}, f)
    return prof


reload_profiles()

def _num(v):
    """转 float；None/非数值/非有限值（inf/nan，tigeropen 未赋值字段为 inf）一律 None。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    import math
    return f if math.isfinite(f) else None


def _safe(fn, *a, **kw):
    try:
        return fn(*a, **kw), None
    except Exception as e:  # noqa: BLE001
        return None, f"{type(e).__name__}: {e}"


_SEG_LABEL = {"S": "美股证券 S", "C": "美商品 C"}


def get_summary():
    """get_assets(account) -> [PortfolioAccount]；.summary 是 Account 对象，.segments 是 {S:..,C:..} 映射。

    tigeropen 对账户级未赋字段返回 inf（initial_margin_requirement 等），
    这里 summary 值非有限时回落到分段聚合，避免前端拿到 Infinity。
    """
    out = {"account": _acct(), "fetched_at": datetime.now().isoformat(timespec="seconds"), "errors": []}
    assets, err = _safe(_tc().get_assets, account=_acct())
    if err:
        out["errors"].append(f"get_assets: {err}")
        return out
    if isinstance(assets, (list, tuple)):
        assets = assets[0] if assets else None
    if assets is None:
        out["errors"].append("get_assets: 空结果")
        return out

    s = getattr(assets, "summary", None)
    segmap = getattr(assets, "segments", None) or {}
    if not hasattr(segmap, "get"):
        segmap = {}
    segs = [(code, segmap.get(code)) for code in ("S", "C")]
    segs = [(code, seg) for code, seg in segs if seg is not None]

    def sum_seg(attr, absolute=False):
        vals = []
        for _c, seg in segs:
            v = _num(getattr(seg, attr, None))
            if v is not None:
                vals.append(abs(v) if absolute else v)
        return sum(vals) if vals else None

    def pick(attr, seg_attr=None, absolute=False):
        v = _num(getattr(s, attr, None)) if s is not None else None
        return v if v is not None else sum_seg(seg_attr or attr, absolute)

    out["net_liquidation"] = _num(getattr(s, "net_liquidation", None))
    out["total_assets"] = pick("equity_with_loan")
    out["buying_power"] = _num(getattr(s, "buying_power", None))
    out["available_cash"] = pick("available_funds", "available_funds")
    out["cash"] = _num(getattr(s, "cash", None))
    out["gross_position_value"] = pick("gross_position_value", "gross_position_value", absolute=True)
    out["initial_margin"] = pick("initial_margin_requirement", "initial_margin_requirement")
    out["maintenance_margin"] = pick("maintenance_margin_requirement", "maintenance_margin_requirement")
    out["unrealized_pnl"] = _num(getattr(s, "unrealized_pnl", None))
    out["realized_pnl"] = _num(getattr(s, "realized_pnl", None))
    out["currency"] = getattr(s, "currency", None) or "USD"
    out["segments"] = [_seg(seg, code) for code, seg in segs]
    return out


def _seg(seg, code):
    title = getattr(seg, "title", None) or ""
    return {
        "code": code,
        "label": _SEG_LABEL.get(code, code) + (f" · {title}" if title else ""),
        "cash": _num(getattr(seg, "cash", None)),
        "equity": _num(getattr(seg, "equity_with_loan", None)),
        "gross_pos": _num(getattr(seg, "gross_position_value", None)),
        "net_liq": _num(getattr(seg, "net_liquidation", None)),
        "margin": _num(getattr(seg, "initial_margin_requirement", None)),
        "available_funds": _num(getattr(seg, "available_funds", None)),
        "leverage": _num(getattr(seg, "leverage", None)),
    }


def _pos_row(p, sec_type):
    cd = {}
    try:
        cd = p.contract.to_dict() or {}
    except Exception:
        pass
    row = {
        "sec_type": sec_type,
        "symbol": cd.get("symbol") or getattr(p.contract, "symbol", None),
        "name": cd.get("name"),
        "exchange": cd.get("exchange"),
        "market": cd.get("market"),
        "currency": cd.get("currency"),
        "qty": _num(p.position_qty),
        "salable": _num(p.salable),
        "avg_cost": _num(p.average_cost),
        "market_price": _num(p.market_price) if _num(p.market_price) is not None else _num(p.last_close_price),
        "market_value": _num(p.market_value),
        "unrealized_pnl": _num(p.unrealized_pnl),
        "unrealized_pnl_percent": _num(p.unrealized_pnl_percent),
        "realized_pnl": _num(p.realized_pnl),
        "today_pnl": _num(p.today_pnl),
        "yesterday_pnl": _num(p.yesterday_pnl),
    }
    if sec_type == "OPT":
        row.update({
            "put_call": cd.get("put_call"),
            "strike": _num(cd.get("strike")),
            "expiry": cd.get("expiry"),
        })
    # 期货 market_value 是合约币种（如 CNH）的名义金额 = qty*price*multiplier；
    # 除以 market_price 得到美元名义，便于与股票/期权同币种汇总
    mv, mp, cur = row["market_value"], row["market_price"], (row["currency"] or "USD")
    if sec_type == "FUT" and mv is not None and mp:
        row["mv_usd"] = round(mv / mp, 2)
        row["mv_native"] = mv
    else:
        row["mv_usd"] = mv
        row["mv_native"] = mv
    row["currency"] = cur
    return row


_POS_CACHE = {"at": 0.0, "data": None}


def get_positions(fresh=False, ttl=60.0):
    """带短缓存的持仓快照：/api/positions 强制刷新，/api/payoff 复用同一份。"""
    now = time.time()
    c = _POS_CACHE
    if not fresh and c["data"] is not None and now - c["at"] < ttl:
        return c["data"]
    out = {"account": _acct(), "fetched_at": datetime.now().isoformat(timespec="seconds"),
           "stk": [], "opt": [], "fut": [], "errors": []}
    for st in ("STK", "OPT", "FUT"):
        rows, err = _safe(_tc().get_positions, account=_acct(), sec_type=st)
        if err:
            out["errors"].append(f"get_positions({st}): {err}")
            continue
        for p in (rows or []):
            try:
                out[st.lower()].append(_pos_row(p, st))
            except Exception as e:  # noqa: BLE001
                out["errors"].append(f"pos_row({st}): {e}")
    c["data"], c["at"] = out, time.time()
    return out


def _ts(v):
    """tigeropen order times are epoch **milliseconds** ints."""
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    if f <= 0:
        return None
    if f > 1e11:  # ms
        f /= 1000.0
    try:
        return datetime.fromtimestamp(f).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return None


def _order_row(o):
    d = {}
    try:
        d = o.to_dict() or {}
    except Exception:
        pass

    def g(k):
        return d.get(k, getattr(o, k, None))

    c = d.get("contract")
    if c is not None and not isinstance(c, dict):
        try:
            c = c.to_dict()
        except Exception:
            c = None
    c = c or {}
    lp = _num(g("limit_price"))
    if lp is None:
        lp = _num(g("aux_price"))
    return {
        # 订单主键是 17 位整数，超过 JS Number 安全范围（2^53），必须转字符串
        "order_id": str(g("id") or g("order_id") or ""),
        "symbol": c.get("symbol") or g("symbol"),
        "sec_type": c.get("sec_type") or g("sec_type"),
        "market": c.get("market") or g("market"),
        "side": g("action") or g("side"),
        "order_type": g("order_type"),
        "price": lp,
        "qty": _num(g("quantity")),
        "filled": _num(g("filled")),
        "avg_fill_price": _num(g("avg_fill_price")),
        "status": g("status"),
        "currency": c.get("currency") or g("currency"),
        "put_call": c.get("put_call"),
        "strike": _num(c.get("strike")),
        "expiry": c.get("expiry"),
        "time_in_force": g("time_in_force"),
        "created_time": _ts(g("order_time") or g("created_time")),
        "updated_time": _ts(g("trade_time") or g("update_time")),
    }


def get_orders(days=30):
    from tigeropen.common.consts import Market
    now = datetime.now()
    start = (now - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    end = now.strftime("%Y-%m-%d %H:%M:%S")
    out = {"account": _acct(), "fetched_at": now.isoformat(timespec="seconds"),
           "range": [start, end], "filled": [], "open": [], "cancelled": [], "errors": []}
    for key, fn in (("filled", _tc().get_filled_orders),
                    ("open", _tc().get_open_orders),
                    ("cancelled", _tc().get_cancelled_orders)):
        rows, err = _safe(fn, account=_acct(), start_time=start, end_time=end, market=Market.ALL)
        if err:
            out["errors"].append(f"{key}: {err}")
            continue
        for o in (rows or [])[:200]:
            try:
                out[key].append(_order_row(o))
            except Exception as e:  # noqa: BLE001
                out["errors"].append(f"{key}_row: {e}")
    for k in ("filled", "cancelled"):
        out[k].sort(key=lambda r: r.get("created_time") or "", reverse=True)
    return out


# ===== 策略盈亏曲线 + 概率（对标老虎 APP 组合策略分析）=====
import math

RISK_FREE = float(os.environ.get("TG_RATE", "0.04"))


def _N(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _bs(S, K, T, r, sig, is_call):
    """返回 (理论价, N(d2)=ITM 概率, delta)。"""
    if T <= 0 or sig <= 0:
        intr = max(0.0, S - K) if is_call else max(0.0, K - S)
        return intr, (1.0 if intr > 0 else 0.0), (1.0 if (is_call and S > K) else 0.0)
    sq = sig * math.sqrt(T)
    d1 = (math.log(S / K) + (r + sig * sig / 2) * T) / sq
    d2 = d1 - sq
    if is_call:
        return S * _N(d1) - K * math.exp(-r * T) * _N(d2), _N(d2), _N(d1)
    return K * math.exp(-r * T) * _N(-d2) - S * _N(-d1), _N(-d2), -_N(-d1)


def _solve_iv(price, S, K, T, is_call):
    if not price or price <= 0 or T <= 0 or S <= 0 or K <= 0:
        return None
    lo, hi = 1e-4, 5.0
    for _ in range(90):
        m = (lo + hi) / 2
        if _bs(S, K, T, RISK_FREE, m, is_call)[0] > price:
            hi = m
        else:
            lo = m
    return (lo + hi) / 2


def _dte(exp):
    """到期日 → 剩余年数。"""
    if not exp:
        return None
    try:
        if isinstance(exp, str):
            e = exp[:10].replace("/", "-").strip()
            d = None
            for f in ("%Y-%m-%d", "%Y%m%d", "%Y-%m-%d %H:%M:%S"):
                try:
                    d = datetime.strptime(e, f)
                    break
                except ValueError:
                    continue
            if d is None:
                return None
        elif isinstance(exp, datetime):
            d = exp
        else:
            d = datetime.combine(exp, datetime.min.time())
    except Exception:  # noqa: BLE001
        return None
    return max(0.0, (d - datetime.now()).total_seconds() / 86400.0 / 365.0)


def _payoff_block(symbol, expiry, legs, s0, with_prob=True, label="", wide=False):
    """legs 含正股 + 该到期日的期权腿；返回盈亏曲线与概率。"""
    def pnl_at(s):
        v = 0.0
        for r in legs:
            q = r.get("qty") or 0
            c = r.get("avg_cost") or 0
            if r["sec_type"] == "STK":
                v += q * (s - c)
            else:
                K = r.get("strike") or 0
                intr = max(0.0, s - K) if r.get("put_call") == "CALL" else max(0.0, K - s)
                v += q * 100 * (intr - c)
        return v

    T = _dte(expiry) if expiry else 0.0
    # σ：用各期权腿的现价反解 IV，按持仓量加权；无期权或反解失败则退化为 35%
    ivs = []
    for r in legs:
        if r["sec_type"] != "OPT":
            continue
        K = r.get("strike") or 0
        iv = _solve_iv(r.get("market_price"), s0, K, T, r.get("put_call") == "CALL")
        if iv and 0.02 < iv < 4:
            ivs.append((iv, abs(r.get("qty") or 1)))
    if ivs:
        sigma = sum(i * w for i, w in ivs) / sum(w for _, w in ivs)
    else:
        sigma = 0.35
    sigma = min(max(sigma, 0.05), 2.5)

    # 曲线网格：以现价为中心，覆盖全部行权价
    strikes = [r.get("strike") or s0 for r in legs if r["sec_type"] == "OPT"]
    costs = [r.get("avg_cost") for r in legs if r["sec_type"] == "STK" and r.get("avg_cost")]
    lo = min([s0 * 0.55] + [k * 0.75 for k in strikes] + [c * 0.7 for c in costs])
    hi = max([s0 * 1.45] + [k * 1.25 for k in strikes] + [c * 1.3 for c in costs])
    if wide:                     # 只看期权尾部 payoff 的分段（如"剩余敞口"）才铺到 0
        lo = 0.01
    lo, hi = max(lo, 0.01), max(hi, lo * 1.2)
    n = 61
    grid = [lo + (hi - lo) * i / (n - 1) for i in range(n)]
    pnl = [round(pnl_at(s), 2) for s in grid]

    # 盈亏平衡点：变号处二分
    bes = []
    step = (hi - lo) / 2000
    prev_s, prev_v = lo, pnl_at(lo)
    s = lo + step
    while s <= hi:
        v = pnl_at(s)
        if prev_v == 0:
            bes.append(round(prev_s, 2))
        elif prev_v * v < 0:
            a, b = prev_s, s
            for _ in range(60):
                m = (a + b) / 2
                if pnl_at(a) * pnl_at(m) <= 0:
                    b = m
                else:
                    a = m
            bes.append(round((a + b) / 2, 2))
        prev_s, prev_v = s, v
        s += step
    bes = sorted(set(bes))

    # 到期分布（对数正态）：P(S_T<=x)=N((ln(x/S)-(r-σ²/2)T)/(σ√T))
    def cdf(x):
        if x <= 0:
            return 0.0
        if T <= 0 or sigma <= 0:
            return 1.0 if x >= s0 else 0.0
        z = (math.log(x / s0) - (RISK_FREE - sigma * sigma / 2) * T) / (sigma * math.sqrt(T))
        return _N(z)

    # 分段常数符号 → 盈利概率
    edges = [0.0] + bes + [float("inf")]
    p_profit = 0.0
    zones = []
    for i in range(len(edges) - 1):
        a, b = edges[i], edges[i + 1]
        mid = (a + b) / 2 if b != float("inf") else max(a * 1.5, a + 1)
        if a == 0.0:
            mid = min(b / 2, s0 * 0.5) if b != float("inf") else s0 * 0.5
        pos = pnl_at(mid) > 0
        prob = cdf(b) - cdf(a) if b != float("inf") else 1 - cdf(a)
        if pos:
            p_profit += prob
        zones.append({"lo": round(a, 2), "hi": (round(b, 2) if b != float("inf") else None),
                      "prob": round(prob, 4), "win": pos,
                      "pnl_mid": round(pnl_at(mid), 0)})

    # 期望盈亏：对数正态数值积分（同时累计盈亏两侧的条件均值，用于分布指标）
    exp_pnl = 0.0
    p_win = 0.0          # 概率加权后的盈利概率
    win_sum = 0.0        # 盈利侧概率加权金额
    loss_sum = 0.0       # 亏损侧概率加权金额
    loss_prob = 0.0
    zs, dz = 4000, 10.0 / 4000
    for i in range(zs):
        z = -5 + (i + 0.5) * dz
        s_ = s0 * math.exp((RISK_FREE - sigma * sigma / 2) * T + sigma * math.sqrt(T) * z)
        w = math.exp(-z * z / 2) * dz / math.sqrt(2 * math.pi)   # 落在该价位的概率
        p_ = pnl_at(s_)
        exp_pnl += p_ * w
        if p_ > 0:
            p_win += w
            win_sum += p_ * w
        else:
            loss_prob += w
            loss_sum += p_ * w
    avg_win = (win_sum / p_win) if p_win > 1e-9 else 0.0
    avg_loss = (loss_sum / loss_prob) if loss_prob > 1e-9 else 0.0
    # 盈亏比 = 平均盈利 / |平均亏损|；无亏损侧时为 None（无穷好）
    payoff_ratio = (abs(avg_win / avg_loss) if avg_loss < -1e-9 else None)

    # 到期价格分布（按网格分桶，用于画直方图）
    dist = []
    for i, g in enumerate(grid):
        half = (grid[1] - grid[0]) / 2 if len(grid) > 1 else 1.0
        p_ = cdf(g + half) - cdf(g - half)
        dist.append({"s": round(g, 2), "p": round(max(p_, 0.0), 5), "pnl": pnl[i]})

    # 极值：在 kink（行权价/平衡点）+ 网格点 + 归零处取；右端斜率判定是否无限
    evals = [pnl_at(x) for x in grid] + [pnl_at(0.01)]
    evals += [pnl_at(k) for k in strikes if k and k > 0]
    evals += [pnl_at(b) for b in bes]
    best, worst = max(evals), min(evals)
    # 解析判定上界：S→∞ 时只有正股与看涨期权还有斜率（看跌到期归零、看涨内在值线性）
    slope_inf = sum((r.get("qty") or 0) * (1 if r["sec_type"] == "STK" else 100)
                    for r in legs if r["sec_type"] == "STK" or r.get("put_call") == "CALL")
    # S→0 方向的上界是有限的（正股归零、看跌内在值封顶在 K），已由 pnl_at(0.01) 覆盖
    max_profit = None if slope_inf > 1e-6 else round(best, 0)
    max_loss = None if slope_inf < -1e-6 else round(worst, 0)

    return {
        "symbol": symbol, "expiry": expiry, "s0": round(s0, 4), "sigma": round(sigma, 4),
        "dte_days": round((T or 0) * 365, 1),
        "grid": [round(g, 2) for g in grid], "pnl": pnl,
        "breakevens": bes, "p_profit": round(p_profit, 4),
        "expect": round(exp_pnl, 0),
        "max_profit": max_profit, "max_loss": max_loss,
        "zones": zones,
        "dist": dist,
        "stats": {"p_win": round(p_win, 4), "p_loss": round(loss_prob, 4),
                  "avg_win": round(avg_win, 0), "avg_loss": round(avg_loss, 0),
                  "payoff_ratio": (round(payoff_ratio, 3) if payoff_ratio is not None else None)},
        "kprob": [{"k": round(k, 2), "p_above": round(1 - cdf(k), 4)}
                  for k in sorted(set(strikes)) if k and k > 0],
        "legs": [{"t": r["sec_type"], "q": r.get("qty"), "k": r.get("strike"),
                  "pc": r.get("put_call"), "e": r.get("expiry")} for r in legs],
    }


def get_payoff():
    """每个 (标的, 到期日) 一条曲线；正股并入同一标的的每个到期日。"""
    pos = get_positions()
    out = {"blocks": [], "errors": pos.get("errors") or [], "fetched_at": pos.get("fetched_at")}
    by_sym = {}
    for r in (pos.get("stk") or []):
        by_sym.setdefault(r.get("symbol"), {"stk": [], "opt": {}})
        by_sym[r["symbol"]]["stk"].append(r)
    for r in (pos.get("opt") or []):
        by_sym.setdefault(r.get("symbol"), {"stk": [], "opt": {}})
        e = (r.get("expiry") or "")[:10]
        by_sym[r["symbol"]]["opt"].setdefault(e, []).append(r)

    quotes = get_quotes([sym for sym in by_sym if sym])
    out["quotes"] = quotes

    for sym, g in by_sym.items():
        if not sym:
            continue
        stk = g["stk"]
        s0 = (quotes.get(sym) or {}).get("price")      # 优先实时价
        if not s0:
            for r in stk:
                if r.get("market_price"):
                    s0 = r["market_price"]
                    break
        if not s0:
            # 无正股 → 用最接近平值的行权价近似（标注 approx）
            ks = [r.get("strike") for r in (pos.get("opt") or []) if r.get("symbol") == sym and r.get("strike")]
            s0 = sorted(ks)[len(ks) // 2] if ks else None
        if not s0:
            continue
        if not g["opt"]:
            blk0 = _payoff_block(sym, None, stk, s0)
            blk0["pnl_split"] = _pnl_block(stk, [], stk, [])
            out["blocks"].append(blk0)
            continue
        for e, legs in g["opt"].items():
            try:
                blk = _payoff_block(sym, e, stk + legs, s0)
                sp = _split_collar(stk + legs, sym)
                if sp:
                    core, extra = sp
                    parts = {"core": _payoff_block(sym, e, core, s0, label="core")}
                    if extra:
                        parts["extra"] = _payoff_block(sym, e, extra, s0, with_prob=False, label="extra", wide=True)
                    blk["parts"] = parts
                blk["pnl_split"] = _pnl_block(stk, legs,
                                              *(sp if sp else ([], [])))
                blk["pnl_split"]["sym_total"] = round(
                    sum(_leg_pnl(r) for r in stk) +
                    sum(_leg_pnl(r) for r in (pos.get("opt") or []) if r.get("symbol") == sym), 2)
                out["blocks"].append(blk)
            except Exception as ex:  # noqa: BLE001
                out["errors"].append(f"payoff({sym},{e}): {ex}")
    return out


_ROLL_CACHE = {"at": 0.0, "key": "", "data": None}


def _fmt_exp(e):
    """到期日统一成 YYYY-MM-DD（接口吃这个格式）。"""
    e = str(e or "")
    if len(e) == 8 and e.isdigit():
        return "%s-%s-%s" % (e[:4], e[4:6], e[6:])
    return e[:10]


def _chain_calls(symbol, expiry):
    """取某到期日的看涨合约报价 {strike: (bid, ask)}。"""
    ch = _qc().get_option_chain(symbol, _fmt_exp(expiry))
    out = {}
    try:
        ch = ch.assign(K=ch.strike.astype(float))
        for _, r in ch[ch.put_call == "CALL"].iterrows():
            bid, ask = r.get("bid_price"), r.get("ask_price")
            bid = float(bid) if bid == bid and bid else 0.0     # NaN 检查
            ask = float(ask) if ask == ask and ask else 0.0
            out[float(r["K"])] = (bid, ask)
    except Exception:  # noqa: BLE001
        return {}
    return out


def get_roll(query):
    """上移报价：买回现卖购 + 卖出更高行权价，逐格给出净成本与新封顶。"""
    sym = (query.get("symbol") or ["GLD"])[0].upper()
    key = sym
    now = time.time()
    c = _ROLL_CACHE
    if c["data"] is not None and c["key"] == key and now - c["at"] < 120:
        return c["data"]

    pos = get_positions()
    sc = next((r for r in (pos.get("opt") or [])
               if r.get("symbol") == sym and r.get("put_call") == "CALL" and (r.get("qty") or 0) < 0), None)
    if not sc:
        return {"symbol": sym, "error": "该标的没有卖出看涨腿"}
    stk = next((r for r in (pos.get("stk") or []) if r.get("symbol") == sym), None)
    lp = next((r for r in (pos.get("opt") or [])
               if r.get("symbol") == sym and r.get("put_call") == "PUT" and (r.get("qty") or 0) > 0), None)
    spot = (get_quotes([sym]).get(sym) or {}).get("price") or (stk or {}).get("market_price") or 0

    cur_exp = str(sc.get("expiry") or "").replace("-", "")
    strike0 = float(sc.get("strike") or 0)
    collected = abs(float(sc.get("avg_cost") or 0))
    contracts = abs(sc.get("qty") or 1)
    shares = min(abs((stk or {}).get("qty") or 0), contracts * 100)
    stk_cost = float((stk or {}).get("avg_cost") or 0)
    put_cost = abs(float((lp or {}).get("avg_cost") or 0))

    cur = _chain_calls(sym, cur_exp)
    close_ask = None
    for k, (b, a) in cur.items():
        if abs(k - strike0) < 0.51:
            close_ask = a or b
    if not close_ask:
        close_ask = abs(float(sc.get("market_price") or 0))

    # 候选到期日：未来 120 天内，最多 5 个
    exps = []
    try:
        df = _qc().get_option_expirations(sym)
        for d in list(df["date"]):
            ds = str(d)[:10]
            try:
                dd = datetime.strptime(ds, "%Y-%m-%d")
            except ValueError:
                continue
            days = (dd - datetime.now()).days
            if 3 <= days <= 120:
                exps.append((ds, days))
    except Exception:  # noqa: BLE001
        pass
    # 从近到远取 5 个有代表性的到期日（对齐 2/3/5/8/12 周），排除当前到期日
    cur_iso = _fmt_exp(cur_exp)
    exps = [x for x in exps if x[0] != cur_iso]
    picked = []
    for target in (14, 21, 35, 56, 84):
        cand = [x for x in exps if x[0] not in {y[0] for y in picked}]
        if not cand:
            continue
        picked.append(min(cand, key=lambda x: abs(x[1] - target)))
    exps = sorted(picked)

    # 候选行权价：现价附近往上，5 点一档
    base = int(spot // 5 * 5)
    strikes = [base + 5 * i for i in range(0, 6)]

    cells = {}
    for ds, days in exps:
        e8 = ds.replace("-", "")
        try:
            cc = _chain_calls(sym, e8)
        except Exception:  # noqa: BLE001
            continue
        row = {}
        for k in strikes:
            if k not in cc:
                continue
            bid = cc[k][0]
            net = close_ask - bid                       # 每股净付（正=付出）
            prem = collected - close_ask + bid          # 卖出看涨累计净收入
            cap = k + prem - put_cost
            pl = (cap - stk_cost) * shares
            row[str(k)] = {"bid": round(bid, 2), "net": round(net, 2),
                           "net_total": round(net * shares, 0),
                           "cap": round(cap, 2), "pl": round(pl, 0)}
        cells[ds] = row

    base = _collar_baseline(sym) or {}
    base_cost = float(base.get("cost_basis") or stk_cost)
    cap_now = strike0 + collected - put_cost
    out = {"symbol": sym, "spot": round(spot, 2), "strike": strike0, "expiry": cur_exp,
           "cap_now": round(cap_now, 2), "pl_now": round((cap_now - base_cost) * shares, 0),
           "base_cost": round(base_cost, 4),
           "collected": round(collected, 2), "close_ask": round(close_ask, 2),
           "close_cost": round(close_ask * shares, 0), "shares": shares,
           "stk_cost": round(stk_cost, 4), "put_cost": round(put_cost, 4),
           "expiries": [{"e": ds, "days": days} for ds, days in exps],
           "strikes": strikes, "cells": cells}
    _ROLL_CACHE.update({"at": now, "key": key, "data": out})
    return out


def get_quotes_route(query):
    syms = (query.get("symbols") or [""])[0]
    return {"quotes": get_quotes([x.strip().upper() for x in syms.split(",") if x.strip()])}


get_quotes_route._want_query = True
get_roll._want_query = True


def get_quotes(symbols):
    """美股实时快照（usQuoteBasic：最新价 + 昨收）。失败返回 {}。"""
    symbols = [x for x in dict.fromkeys(symbols or []) if x]
    if not symbols:
        return {}
    out = {}
    try:
        rows = _qc().get_briefs(symbols)
    except Exception:  # noqa: BLE001
        return {}
    for r in rows or []:
        try:
            out[r.symbol] = {"price": r.latest_price,
                             "prev_close": getattr(r, "prev_close", None),
                             "name": getattr(r, "name", "") or "",
                             "ts": getattr(r, "latest_time", None)}
        except Exception:  # noqa: BLE001
            continue
    return out


COLLAR_FILE = os.path.join(WEB_DIR, ".collar.json")


def _leg_pnl(leg):
    """单腿浮动盈亏：(现价 − 成本) × 数量 × 乘数。"""
    mult = 100 if leg.get("sec_type") == "OPT" else 1
    q = float(leg.get("qty") or 0)
    c = float(leg.get("avg_cost") or 0)
    m = float(leg.get("market_price") or 0)
    return (m - c) * q * mult


def _leg_label(leg):
    if leg.get("sec_type") == "STK":
        return "正股 %s 股" % int(abs(leg.get("qty") or 0))
    nm = "买沽" if leg.get("put_call") == "PUT" else "卖购"
    if (leg.get("put_call") == "PUT" and (leg.get("qty") or 0) < 0) or \
       (leg.get("put_call") == "CALL" and (leg.get("qty") or 0) > 0):
        nm = "看涨" if leg.get("put_call") == "CALL" else "看跌"
    return "%s K%s ×%d" % (nm, int(float(leg.get("strike") or 0)), abs(int(float(leg.get("qty") or 0))))


def _pnl_block(stk, legs, core, extra):
    """把同一标的的持仓按「领口组 / 领口外 / 其他」分组算浮动盈亏，再汇总。"""
    def row(leg):
        return {"label": _leg_label(leg), "qty": float(leg.get("qty") or 0),
                "avg": round(float(leg.get("avg_cost") or 0), 4),
                "mkt": round(float(leg.get("market_price") or 0), 4),
                "pnl": round(_leg_pnl(leg), 2)}

    groups = []
    solo = (not core and not extra)
    if solo and legs:
        rows = [row(x) for x in legs]
        groups.append({"key": "all", "label": "本组持仓",
                       "sub": " + ".join(_leg_label(x) for x in legs),
                       "rows": rows, "pnl": round(sum(r["pnl"] for r in rows), 2)})
    for key, label, sub, members in (
        ("core", "领口策略组", "", core),
        ("extra", "领口外", "", extra),
    ):
        if not members:
            continue
        rows = [row(x) for x in members]
        groups.append({"key": key, "label": label,
                       "sub": " + ".join(_leg_label(x) for x in members),
                       "rows": rows, "pnl": round(sum(r["pnl"] for r in rows), 2)})

    # 剩下的腿（不在领口里的期权等）
    used = sum(abs(float(x.get("qty") or 0)) for x in (core + extra) if x.get("sec_type") == "OPT")
    used_stk = sum(abs(float(x.get("qty") or 0)) for x in (core + extra) if x.get("sec_type") == "STK")
    rest = []
    for l in ([] if solo else legs):
        if l.get("sec_type") == "OPT" and used > 0:
            q = abs(float(l.get("qty") or 0))
            if used > 0 and q <= used:
                used -= q
                continue
        r = row(l)
        if abs(r["pnl"]) >= 0.01:
            rest.append(r)
    if rest:
        groups.append({"key": "other", "label": "其他持仓", "sub": "",
                       "rows": rest, "pnl": round(sum(r["pnl"] for r in rest), 2)})

    by_kind = {"stock": 0.0, "call": 0.0, "put": 0.0, "other": 0.0}
    for l in stk:
        by_kind["stock"] += _leg_pnl(l)
    for l in legs:
        if l.get("put_call") == "CALL":
            by_kind["call"] += _leg_pnl(l)
        elif l.get("put_call") == "PUT":
            by_kind["put"] += _leg_pnl(l)
        else:
            by_kind["other"] += _leg_pnl(l)
    total = sum(g["pnl"] for g in groups)
    return {"groups": groups,
            "by_kind": {k: round(v, 2) for k, v in by_kind.items()},
            "total": round(total, 2),
            "used_stk": used_stk}


def _collar_baseline(symbol):
    try:
        with open(COLLAR_FILE, encoding="utf-8") as f:
            return (json.load(f) or {}).get(symbol)
    except Exception:  # noqa: BLE001
        return None


def _split_collar(legs, symbol=""):
    """正股+卖出看涨+买入看跌 → (领口主体, 剩余敞口)。

    主体 = 卖购覆盖的那部分正股 + 卖购 + 每张卖购配 1 张买沽。
    剩余 = 未被覆盖的正股（裸多）+ 多出来的买沽（实质是裸买看跌）。
    """
    stk = next((r for r in legs if r["sec_type"] == "STK"), None)
    sc = next((r for r in legs if r["sec_type"] == "OPT"
               and r.get("put_call") == "CALL" and (r.get("qty") or 0) < 0), None)
    lp = next((r for r in legs if r["sec_type"] == "OPT"
               and r.get("put_call") == "PUT" and (r.get("qty") or 0) > 0), None)
    if not (stk and sc and lp):
        return None
    shares = abs(stk.get("qty") or 0)
    calls = abs(sc.get("qty") or 0)
    puts = abs(lp.get("qty") or 0)
    covered = min(shares, calls * 100)
    if covered <= 0:
        return None
    core = [dict(stk, qty=covered), dict(sc), dict(lp, qty=min(puts, calls))]
    extra = []
    if shares > covered:
        extra.append(dict(stk, qty=shares - covered))
    if puts > calls:
        extra.append(dict(lp, qty=puts - calls))

    # 领口基准：核心按建仓成本算，加仓的股不摊薄领口（否则封顶利润会随加仓漂移）
    b = _collar_baseline(symbol)
    if b and b.get("shares"):
        b_sh = min(float(b["shares"]), shares)
        b_cost = float(b.get("cost_basis") or 0)
        if b_sh > 0 and b_cost > 0:
            stk_cost = float(stk.get("avg_cost") or 0)
            core[0] = dict(stk, qty=b_sh, avg_cost=b_cost)
            rest = [x for x in extra if x.get("sec_type") == "STK"]
            if rest and shares > b_sh:
                total = stk_cost * shares
                ec = (total - b_cost * b_sh) / (shares - b_sh)
                rest[0]["avg_cost"] = ec
    return core, extra


ROUTES = {
    "/api/summary": get_summary,
    "/api/positions": lambda: get_positions(fresh=True),
    "/api/orders": get_orders,
    "/api/payoff": get_payoff,
    "/api/quote": get_quotes_route,
    "/api/roll": get_roll,
    "/api/profiles": public_profiles,
    "/api/browse": browse,
    "/api/strategy/health": strategy_health,
    "/api/strategy/signal": strategy_signal,
}
browse._want_query = True

# ===== 下单通道（B 档：手工单 + 二次确认 + 限额）=====
ORDER_LOG = os.path.join(WEB_DIR, ".orders.jsonl")
# 限额数值由总裁给定后填入 config/order_limits.json（台账 note L7570：开发不得自拟）。
# 这里刻意不写任何数值默认值：缺键 / 占位符 / 非数字 一律拒绝下单，不得静默回落。
LIMITS_PATH = os.path.join(os.path.dirname(WEB_DIR.rstrip("/")), "config", "order_limits.json")
_LIMIT_ENV = {"single": "TG_MAX_NOTIONAL", "daily": "TG_MAX_DAILY"}
_LIMIT_KEY = {"single": "single_limit", "daily": "daily_limit"}
_PLACEHOLDER = "TBD_"
MAX_QTY = 1000
DUP_WINDOW = 60          # 同参数重复提交拦截窗口（秒）
_recent_orders = {}      # sig -> ts


class OrderError(ValueError):
    """下单前置校验失败（用户可见原因）。"""


def _parse_limit(raw, label):
    """限额只接受明确正数。缺值、占位符、非数字一律拒绝——不回落任何默认值。"""
    if raw is None:
        raise OrderError("限额 %s 未配置，禁止下单" % label)
    text = str(raw).strip()
    if not text:
        raise OrderError("限额 %s 为空，禁止下单" % label)
    if text.startswith(_PLACEHOLDER):
        raise OrderError("限额 %s 仍是占位符 %s，需总裁给定数值后方可下单" % (label, text))
    try:
        val = float(text)
    except ValueError:
        raise OrderError("限额 %s 不是数字（%r），禁止下单" % (label, text))
    if not (val > 0):
        raise OrderError("限额 %s 必须大于 0，当前 %r" % (label, text))
    return val


def _load_limit(kind):
    """读一个限额：环境变量优先，其次 config/order_limits.json。两者都没有 ⇒ 拒绝下单。"""
    env_name = _LIMIT_ENV[kind]
    if env_name in os.environ:
        return _parse_limit(os.environ[env_name], env_name)
    cfg = {}
    try:
        with open(LIMITS_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
    except FileNotFoundError:
        raise OrderError("限额配置文件不存在（%s），禁止下单" % LIMITS_PATH)
    except Exception as exc:  # noqa: BLE001
        raise OrderError("限额配置文件读取失败（%s）：%s" % (LIMITS_PATH, exc))
    key = _LIMIT_KEY[kind]
    return _parse_limit(cfg.get(key), "%s(%s)" % (env_name, key))


# 用户可见的三态文案：各只出现一次，避免改文案时留下第二份陈本
_MSG_NOT_LOGGED_IN = "未登录"
_MSG_BAD_PASSWORD = "密码不正确，未提交"
_MSG_SWITCH_OFF = "下单开关未开启"

TRADING_CFG = os.path.join(os.path.dirname(WEB_DIR.rstrip("/")), "config", "trading.json")


def _order_enabled():
    """功能开关 trading.order_enabled，返回 (是否开启, 说明)。

    fail-closed：文件不存在 / 读取失败 / 缺键 / 键整体不存在 ⇒ 一律按 False。
    只认 JSON 字面量 true（字符串 "true"、数字 1 都不算），避免配置写错被当成已开启。
    注意：本函数只判「按什么默认值处理」，不决定「要不要开」——开启需总裁签。
    """
    try:
        with open(TRADING_CFG, encoding="utf-8") as f:
            cfg = json.load(f)
    except FileNotFoundError:
        return False, "config/trading.json 不存在，按未开启处理"
    except Exception as exc:  # noqa: BLE001
        return False, "config/trading.json 读取失败（%s），按未开启处理" % exc
    val = cfg.get("order_enabled")
    if val is None:
        inner = cfg.get("trading")
        if isinstance(inner, dict):
            val = inner.get("order_enabled")
    return (val is True), "order_enabled=%r" % (val,)


_REASON_RULES = (
    # 具体规则必须排在泛化规则之前，否则会被更宽的针脚先吃掉
    ("限额配置文件不存在", "limit_config_missing"),
    ("限额配置文件读取失败", "limit_config_unreadable"),
    ("没有 tiger_openapi_config.properties", "config_missing"),
    ("未知的账户档案", "profile_unknown"),
    ("未选择账户档案", "profile_not_selected"),
    ("路径不在允许范围内", "path_not_allowed"),
    ("不是目录", "path_not_dir"),
    ("未提供配置路径", "path_missing"),
    ("重复提交拦截", "dup_blocked"),
    (_MSG_NOT_LOGGED_IN, "not_logged_in"),
    ("密码不正确", "bad_password"),
    ("开关未开启", "switch_off"),
    ("只读", "profile_readonly"),
    ("仍是占位符", "limit_placeholder"),
    ("未配置", "limit_missing"),
    ("为空", "limit_empty"),
    ("不是数字", "limit_not_number"),
    ("必须大于 0", "limit_not_positive"),
    # 「单日累计…超过上限…」同时含两个针脚，日累计（具体）必须排在「超过上限」（泛化）之前，
    # 否则日累计拒绝会被误记为 limit_exceeded（2026-11-30 TSK-DEL-0482 验收实测抓到）
    ("单日累计", "limit_daily_exceeded"),
    ("超过上限", "limit_exceeded"),
    ("只开放美股", "market_not_us"),
    ("找不到标的", "symbol_unknown"),
    ("代码不合法", "bad_symbol"),
    ("方向只能是", "bad_side"),
    ("数量/价格", "bad_number"),
    ("数量必须是整数股", "bad_qty_fraction"),
    ("数量须在", "bad_qty"),
    ("限价必须", "bad_price"),
    ("券商未放行", "broker_reject"),
    ("试算失败", "broker_preview_fail"),
    ("下单失败", "broker_place_fail"),
)


# 落到 rejected_other 的原文样本。默认分支必须可观测：新增上游异常时它会记下原文，
# gate_order_audit.py 的 B7 断言它在测试期间为空 —— 否则新异常会静默进「其他」而门禁仍绿。
_REASON_UNKNOWN = []


def _reason_of(text):
    """把异常原文压成可判读原因码。reason 是码，error 是原文，两者语义不同、失败时都要有。

    穷尽性保证：不靠「规则够多」，靠两项机械判据 ——
      ① gate B6 用 AST 枚举全仓每个 `raise OrderError(...)` 的字面量模板，逐个喂进本函数，
         必须不落 rejected_other ⇒ 新增抛出点当天门禁就红，逼着补规则
      ② gate B7 断言本函数在测试期间从未走默认分支（_REASON_UNKNOWN 为空）
    """
    t = str(text or "")
    for needle, code in _REASON_RULES:
        if needle in t:
            return code
    _REASON_UNKNOWN.append(t[:120])
    return "rejected_other"


def _audit(rec):
    rec = dict(rec)
    rec["ts"] = datetime.now().isoformat(timespec="seconds")
    with open(ORDER_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")


def _daily_notional():
    today = datetime.now().strftime("%Y-%m-%d")
    total = 0.0
    try:
        with open(ORDER_LOG, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                if (r.get("mode") == "submit" and r.get("result") == "placed"
                        and str(r.get("ts", "")).startswith(today)):
                    total += float(r.get("notional") or 0)
    except FileNotFoundError:
        pass
    return total


def _order_check(symbol, side, qty, price):
    """参数与前置换算：返回 (contract, qty_int, price_f, notional)。"""
    symbol = (symbol or "").strip().upper()
    side = (side or "").strip().upper()
    if not symbol or len(symbol) > 12 or not symbol.replace(".", "").isalnum():
        raise OrderError("代码不合法")
    if side not in ("BUY", "SELL"):
        raise OrderError("方向只能是 BUY / SELL")
    try:
        q_raw = float(qty)
        q = int(q_raw)
        p = float(price)
    except (TypeError, ValueError):
        raise OrderError("数量/价格必须是数字")
    if q_raw != q:
        # 不静默截断：10.7 股不是可成交数量，必须让用户知道（原来 int(float()) 会悄悄砍成 10）
        raise OrderError("数量必须是整数股，收到 %r" % qty)
    if q <= 0 or q > MAX_QTY:
        raise OrderError("数量须在 1~%d 之间" % MAX_QTY)
    if p <= 0:
        raise OrderError("限价必须大于 0（本通道只接限价单）")

    max_notional = _load_limit("single")
    max_daily = _load_limit("daily")
    notional = q * p
    if notional > max_notional:
        raise OrderError("单笔金额 $%.2f 超过上限 $%.2f" % (notional, max_notional))
    used = _daily_notional()
    if used + notional > max_daily:
        raise OrderError("单日累计 $%.2f + 本笔 $%.2f 超过上限 $%.2f"
                         % (used, notional, max_daily))

    # SDK import 放在所有限额/参数检查之后（2026-12-01 TSK-DEL-0482，陈正霞）：
    # 拒绝路径（单笔/单日限额、参数非法）语义上零 SDK 依赖，
    # 判据/门禁层可在无 tigeropen 的干净解释器下跑（「环境死」与「判据红」分离）。
    from tigeropen.common.consts import SecurityType
    contract, err = _safe(_tc().get_contract, symbol, SecurityType.STK)
    if err or contract is None:
        raise OrderError("找不到标的 %s（%s）" % (symbol, err or "无合约"))
    mkt = str(getattr(contract, "market", ""))
    if "US" not in mkt:
        raise OrderError("本通道只开放美股，%s 属于 %s" % (symbol, mkt or "未知市场"))

    sig = "%s|%s|%d|%.2f" % (symbol, side, q, p)
    now = time.time()
    if _recent_orders.get(sig, 0) > now - DUP_WINDOW:
        raise OrderError("重复提交拦截：同参数 %d 秒内已提交过" % DUP_WINDOW)
    return contract, q, p, notional


def _make_order(contract, side, qty, price):
    from tigeropen.trade.domain.order import Order
    return Order(account=_acct(), contract=contract, action=side, order_type="LMT",
                 quantity=qty, limit_price=round(price, 2), time_in_force="DAY")


def order_preview(symbol, side, qty, price, who="anonymous"):
    """只试算不提交（券商侧 preview_order，返回是否可通过/手续费/保证金）。"""
    prof = _profile()
    rec = {"mode": "preview", "symbol": symbol, "side": side, "qty": qty, "price": price,
           "account": prof["account"], "profile": prof["id"]}
    try:
        contract, q, p, notional = _order_check(symbol, side, qty, price)
        r, err = _safe(_tc().preview_order, _make_order(contract, side, q, p))
        if err:
            raise OrderError("试算失败：%s" % err)
        d = r.to_dict() if hasattr(r, "to_dict") else dict(r or {})
        rec.update({"result": "previewed", "notional": notional, "is_pass": d.get("is_pass"),
                    "who": who, "reason": "preview_pass" if d.get("is_pass") else "preview_blocked"})
        _audit(rec)
        return {
            "ok": True, "symbol": contract.symbol, "side": side, "qty": q, "price": p,
            "notional": round(notional, 2),
            "is_pass": bool(d.get("is_pass")),
            "message": (d.get("message") or "").strip(),
            "commission": d.get("commission"), "commission_currency": d.get("commission_currency"),
            "init_margin": d.get("init_margin"), "maint_margin": d.get("maint_margin"),
            "limits": {"max_notional": _load_limit("single"),
                       "max_daily": _load_limit("daily"),
                       "used_today": round(_daily_notional(), 2)},
        }
    except OrderError as e:
        rec.update({"result": "rejected", "error": str(e),
                    "who": who, "reason": _reason_of(e)})
        _audit(rec)
        raise


def place_order(symbol, side, qty, price, who="anonymous"):
    """真实下单。调用方必须先过密码二次确认。"""
    prof = _profile()
    if not prof.get("allow_order"):
        raise OrderError("当前账户档案「%s」为只读，已拒绝下单" % prof["label"])
    rec = {"mode": "submit", "symbol": symbol, "side": side, "qty": qty, "price": price,
           "account": prof["account"], "profile": prof["id"]}
    try:
        contract, q, p, notional = _order_check(symbol, side, qty, price)
        order = _make_order(contract, side, q, p)
        prev, perr = _safe(_tc().preview_order, order)
        if perr:
            raise OrderError("提交前试算失败：%s" % perr)
        pd = prev.to_dict() if hasattr(prev, "to_dict") else dict(prev or {})
        if not pd.get("is_pass"):
            raise OrderError("券商未放行：%s" % ((pd.get("message") or "").strip() or "无原因"))
        oid, err = _safe(_tc().place_order, order)
        if err or not oid:
            raise OrderError("下单失败：%s" % (err or "券商未返回订单号"))
        _recent_orders["%s|%s|%d|%.2f" % (contract.symbol, side, q, p)] = time.time()
        rec.update({"result": "placed", "notional": notional, "order_id": str(oid),
                    "who": who, "reason": "placed"})
        _audit(rec)
        return {"ok": True, "order_id": str(oid), "symbol": contract.symbol, "side": side,
                "qty": q, "price": p, "notional": round(notional, 2)}
    except OrderError as e:
        rec.update({"result": "rejected", "error": str(e),
                    "who": who, "reason": _reason_of(e)})
        _audit(rec)
        raise



class Handler(BaseHTTPRequestHandler):
    server_version = "TigerPositions/1.0"

    def log_message(self, fmt, *args):
        with open(os.path.join(WEB_DIR, "server.log"), "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (datetime.now().isoformat(timespec="seconds"), fmt % args))

    def _send(self, code, body, ctype, headers=None):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _redirect(self, loc, headers=None):
        h = {"Location": loc}
        h.update(headers or {})
        self.send_response(303)
        for k, v in h.items():
            self.send_header(k, v)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    # ---------- 认证 ----------
    def _who(self):
        """操作者身份：登录会话里的用户名；未登录一律字面量 anonymous。"""
        try:
            return tgauth.verify_token(self._cookie()) or "anonymous"
        except Exception:  # noqa: BLE001
            return "anonymous"

    def _cookie(self):
        raw = self.headers.get("Cookie", "") or ""
        for part in raw.split(";"):
            k, _, v = part.strip().partition("=")
            if k == tgauth.COOKIE:
                return v
        return ""

    def _authed(self):
        return tgauth.verify_token(self._cookie()) is not None

    def _ip(self):
        return self.client_address[0]

    def do_GET(self):
        u = urlsplit(self.path)
        path, query = u.path, parse_qs(u.query)
        t0 = time.time()

        if path == "/login":
            if self._authed():
                return self._redirect("/")
            throttled = tgauth.blocked(self._ip())
            html = tgauth.login_page(error="e" in query, throttled=throttled)
            self._send(429 if throttled else 200, html, "text/html; charset=utf-8")
            self.log_message("GET %s (login)", self.path)
            return

        if path == "/logout":
            self._redirect("/login", {"Set-Cookie": tgauth.clear_cookie_header()})
            self.log_message("GET /logout")
            return

        if path == "/favicon.ico":
            return self._send(204, b"", "image/x-icon")

        if not self._authed():
            if path.startswith("/api/"):
                return self._send(401, json.dumps({"error": "unauthorized"}),
                                  "application/json; charset=utf-8")
            return self._redirect("/login")

        if path == "/api/order/preview":
            q = {k: v[0] for k, v in query.items()}
            try:
                payload = order_preview(q.get("symbol", ""), q.get("side", ""),
                                        q.get("qty"), q.get("price"))
                code = 200
            except OrderError as e:
                payload, code = {"ok": False, "error": str(e)}, 400
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                payload, code = {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}, 500
            return self._send(code, json.dumps(payload, ensure_ascii=False, default=str),
                              "application/json; charset=utf-8")

        if path in ROUTES:
            fn = ROUTES[path]
            try:
                if getattr(fn, "_want_query", False):
                    payload = fn({k: v[0] for k, v in query.items()})
                else:
                    payload = fn()
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                payload = {"error": "server error", "trace": traceback.format_exc()[-800:]}
            self._send(200, json.dumps(payload, ensure_ascii=False, default=str),
                       "application/json; charset=utf-8")
        elif path in ("/", "/index.html"):
            with open(os.path.join(WEB_DIR, "index.html"), "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        else:
            self._send(404, b'{"error":"not found"}', "application/json")
        self.log_message("GET %s %.2fs", self.path, time.time() - t0)

    def do_POST(self):
        path = urlsplit(self.path).path
        if path not in ("/api/login", "/api/setup", "/api/order", "/api/profile", "/api/profile/add"):
            return self._send(404, b'{"error":"not found"}', "application/json")

        ip = self._ip()
        if tgauth.blocked(ip):
            return self._send(429, tgauth.login_page(throttled=True), "text/html; charset=utf-8")

        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        raw = self.rfile.read(min(n, 8192)).decode("utf-8", "replace") if n else ""

        # ---- 切换账户档案（服务端全局状态；页面顶部选择器调用）----
        if path == "/api/profile":
            if not self._authed():
                return self._send(401, json.dumps({"ok": False, "error": _MSG_NOT_LOGGED_IN},
                                                  ensure_ascii=False), "application/json; charset=utf-8")
            try:
                body = json.loads(raw or "{}")
            except Exception:  # noqa: BLE001
                return self._send(400, json.dumps({"ok": False, "error": "请求体不是合法 JSON"},
                                                  ensure_ascii=False), "application/json; charset=utf-8")
            try:
                prof = set_active_profile(str(body.get("id") or ""))
                out = {"ok": True, "active": prof["id"], "account": prof["account"],
                       "env": prof["env"], "label": prof["label"]}
                code = 200
                self.log_message("PROFILE switch -> %s account=%s env=%s",
                                 prof["id"], prof["account"], prof["env"])
            except OrderError as e:
                out, code = {"ok": False, "error": str(e)}, 400
            return self._send(code, json.dumps(out, ensure_ascii=False), "application/json; charset=utf-8")

        # ---- 手动选定本地配置文件（加入档案并切换）----
        if path == "/api/profile/add":
            if not self._authed():
                return self._send(401, json.dumps({"ok": False, "error": _MSG_NOT_LOGGED_IN},
                                                  ensure_ascii=False), "application/json; charset=utf-8")
            try:
                body = json.loads(raw or "{}")
                prof = add_profile(str(body.get("path") or ""))
                out = {"ok": True, "active": prof["id"], "account": prof["account"],
                       "env": prof["env"], "label": prof["label"], "props": prof["props"]}
                code = 200
                self.log_message("PROFILE add -> %s", prof["props"])
            except OrderError as e:
                out, code = {"ok": False, "error": str(e)}, 400
            return self._send(code, json.dumps(out, ensure_ascii=False), "application/json; charset=utf-8")

        # ---- 真实下单：需登录会话 + 二次密码 + 限额校验 ----
        if path == "/api/order":
            if not self._authed():
                # 未登录也是一次下单尝试，必须留痕：who 取字面量 anonymous（不是空串、不是会话 id）
                try:
                    _b = json.loads(raw or "{}")
                except Exception:  # noqa: BLE001
                    _b = {}
                _audit({"mode": "submit", "symbol": _b.get("symbol", ""), "side": _b.get("side", ""),
                        "qty": _b.get("qty"), "price": _b.get("price"), "result": "rejected",
                        "error": _MSG_NOT_LOGGED_IN, "reason": "not_logged_in",
                        "who": "anonymous"})
                return self._send(401, json.dumps({"ok": False, "error": _MSG_NOT_LOGGED_IN},
                                                  ensure_ascii=False), "application/json; charset=utf-8")
            try:
                body = json.loads(raw or "{}")
            except Exception:  # noqa: BLE001
                return self._send(400, json.dumps({"ok": False, "error": "请求体不是合法 JSON"},
                                                  ensure_ascii=False), "application/json; charset=utf-8")
            if not tgauth.check_password(str(body.get("password") or "")):
                tgauth.note_fail(ip)
                self.log_message("ORDER 403 bad-password ip=%s", ip)
                _audit({"mode": "submit", "symbol": body.get("symbol", ""), "side": body.get("side", ""),
                        "qty": body.get("qty"), "price": body.get("price"), "result": "rejected",
                        "error": _MSG_BAD_PASSWORD, "reason": "bad_password",
                        "who": self._who()})
                return self._send(403, json.dumps({"ok": False, "error": _MSG_BAD_PASSWORD},
                                                  ensure_ascii=False), "application/json; charset=utf-8")
            # 开关判定：独立分支，不复用上面的密码分支，文案也另起一句
            enabled, why = _order_enabled()
            if not enabled:
                _audit({"mode": "submit", "symbol": body.get("symbol", ""), "side": body.get("side", ""),
                        "qty": body.get("qty"), "price": body.get("price"), "result": "rejected",
                        "error": _MSG_SWITCH_OFF, "reason": "switch_off", "who": self._who()})
                return self._send(403, json.dumps({"ok": False, "error": _MSG_SWITCH_OFF,
                                                   "detail": why},
                                                  ensure_ascii=False), "application/json; charset=utf-8")
            try:
                out = place_order(body.get("symbol", ""), body.get("side", ""),
                                  body.get("qty"), body.get("price"), who=self._who())
                code = 200
            except OrderError as e:
                out, code = {"ok": False, "error": str(e)}, 400
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                out, code = {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}, 500
            self.log_message("ORDER %s %s %s x%s @%s -> %s",
                             out.get("symbol"), out.get("side"), code,
                             body.get("qty"), body.get("price"), out.get("error") or out.get("order_id"))
            return self._send(code, json.dumps(out, ensure_ascii=False, default=str),
                              "application/json; charset=utf-8")

        form = parse_qs(raw, keep_blank_values=True)
        pw = (form.get("password") or [""])[0]
        user = (form.get("user") or [""])[0]

        # 首次设置密码（仅在尚无密码时可用；服务只监听 127.0.0.1）
        if path == "/api/setup":
            if tgauth.has_password():
                return self._redirect("/login")
            pw2 = (form.get("password2") or [""])[0]
            if len(pw) < 6:
                return self._send(400, tgauth.login_page(setup_error="密码至少 6 位"),
                                  "text/html; charset=utf-8")
            if pw != pw2:
                return self._send(400, tgauth.login_page(setup_error="两次输入不一致"),
                                  "text/html; charset=utf-8")
            tgauth.set_password(pw)
            tgauth.clear_fail(ip)
            self.log_message("SETUP password set ip=%s", ip)
            return self._redirect("/", {"Set-Cookie": tgauth.cookie_header(tgauth.make_token())})

        if not tgauth.has_password():
            return self._send(400, tgauth.login_page(), "text/html; charset=utf-8")
        if not tgauth.check_password(pw):
            tgauth.note_fail(ip)
            self.log_message("LOGIN FAIL user=%r ip=%s", user, ip)
            return self._redirect("/login?e=1")

        tgauth.clear_fail(ip)
        self.log_message("LOGIN OK user=%r ip=%s", user or tgauth.USER, ip)
        self._redirect("/", {"Set-Cookie": tgauth.cookie_header(tgauth.make_token(user or tgauth.USER))})


def main():
    if "--set-password" in sys.argv:
        i = sys.argv.index("--set-password")
        pw = sys.argv[i + 1] if len(sys.argv) > i + 1 else ""
        if not pw:
            import getpass
            pw = getpass.getpass("new password: ")
        if len(pw) < 6:
            print("[auth] 密码至少 6 位", file=sys.stderr)
            return 2
        tgauth.set_password(pw)
        print("[auth] password set -> %s" % tgauth.PW_FILE, flush=True)
        return 0

    if "--egress" in sys.argv:
        # 打印真实出口 IP（确认走的是美线还是直连）
        try:
            _ensure_egress_pool()
            import tigeropen.common.util.web_utils as _wu
            body = _wu.http_pool.request("GET", "https://ifconfig.me", timeout=15).data.decode().strip()
        except Exception as e:  # noqa: BLE001
            body = "ERR %s: %s" % (type(e).__name__, e)
        print("[egress] mode=%s exit_ip=%s" % (EGRESS, body), flush=True)
        return 0

    # 后台预热：第一次拉持仓要 10s+（冷连接+token），别让用户等
    def _warm():
        time.sleep(1.5)
        try:
            get_positions(fresh=True)
            get_summary()
        except Exception:  # noqa: BLE001
            pass
    threading.Thread(target=_warm, daemon=True).start()

    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"[tiger-positions] listen http://127.0.0.1:{PORT}  account={_acct()}  "
          f"(read-only, auth={'on' if tgauth.has_password() else 'NO-PASSWORD'}, egress={EGRESS})",
          flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    sys.exit(main() or 0)
