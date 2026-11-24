#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""策略 worker —— 独立进程，只做「算信号」，绝不下单。

为什么要独立进程：策略依赖 torch/pandas，模型加载几十秒、内存吃紧。
塞进 positions_server 里，模型一炸就把看钱的页面一起拖死。
本进程只持有 QuoteClient（行情），**不持有 TradeClient**——物理上没有下单能力。

对外接口（127.0.0.1:8792，仅供本机页面服务调用）：
  GET  /health                      worker 状态 + 已装策略 + 模型元数据
  GET  /signal?strategy=&symbol=    现算一个信号
  GET  /audit?n=                    最近 N 条信号记录

设计红线：
  - 只读：不下单、不撤单、不改账户档案
  - 默认只监听 127.0.0.1
  - 每次信号落 .strategy.jsonl（追加），事后可复盘
"""

import json
import os
import sys
import threading
import time
import traceback
import urllib3
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

WEB_DIR = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(WEB_DIR)
sys.path.insert(0, REPO)

PROXY = os.environ.get("TG_PROXY", "http://172.28.16.1:7890")
PORT = int(os.environ.get("TG_WORKER_PORT", "8792"))
AUDIT = os.path.join(WEB_DIR, ".strategy.jsonl")
DEFAULT_STRATEGY = os.environ.get("TG_STRATEGY", "moe_sil2612")

if PROXY:
    urllib3.disable_warnings()
    import tigeropen.common.util.web_utils as _wu
    _wu.http_pool = urllib3.ProxyManager(PROXY, timeout=urllib3.Timeout(connect=10, read=45))

from tigeropen.tiger_open_config import TigerOpenClientConfig   # noqa: E402
from tigeropen.quote.quote_client import QuoteClient            # noqa: E402

_LOCK = threading.Lock()
_STATE = {"ready": False, "error": None, "strategy": None, "symbol": None,
          "model_meta": {}, "props": None, "loaded_at": None, "last_signal": None}


def _props_path():
    """跟随页面选中的账户档案（只取行情配置，不碰交易账户）。"""
    active = os.path.join(WEB_DIR, ".active-profile.json")
    pid = "real"
    try:
        with open(active, "r", encoding="utf-8") as f:
            pid = (json.load(f) or {}).get("id") or "real"
    except Exception:  # noqa: BLE001
        pass
    try:
        with open(os.path.join(WEB_DIR, "accounts.json"), "r", encoding="utf-8") as f:
            for p in (json.load(f) or {}).get("profiles", []):
                if p.get("id") == pid and p.get("props"):
                    return p["props"]
    except Exception:  # noqa: BLE001
        pass
    return os.environ.get("TG_CONFIG_DIR", "/home/cx/openapicfg_dem")


def _model_meta(name):
    """读训练落盘的元数据，用来在页面上诚实标注模型水平。"""
    cands = [os.path.join(REPO, "models", f"{name}_v2.json"),
             os.path.join(REPO, "models", f"{name}.json")]
    for c in cands:
        try:
            with open(c, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:  # noqa: BLE001
            continue
    return {}


def boot():
    """加载行情客户端 + 策略。失败不抛，写进 state 供页面显示。"""
    with _LOCK:
        if _STATE["ready"]:
            return
        try:
            props = _props_path()
            cfg = TigerOpenClientConfig(props_path=props)
            qc = QuoteClient(cfg)
            from src import tiger1 as t1
            t1.quote_client = qc                      # 策略内部靠这个全局取 K 线
            symbol = t1.FUTURE_SYMBOL
            from src.strategies.moe_sil2612_strategy import MoESil2612Strategy
            st = MoESil2612Strategy(symbol=symbol)
            _STATE.update({"ready": True, "error": None, "strategy": st,
                           "symbol": symbol, "props": props,
                           "model_meta": _model_meta("moe_sil2612"),
                           "loaded_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
        except Exception as e:  # noqa: BLE001
            _STATE["error"] = "%s: %s" % (type(e).__name__, e)
            traceback.print_exc()


ACTIONS = {0: "观望", 1: "做多", 2: "做空"}


CACHE_TTL = int(os.environ.get("TG_SIGNAL_TTL", "90"))


def compute_signal(symbol=None, force=False):
    st = _STATE["strategy"]
    if not _STATE["ready"] or st is None:
        return {"ok": False, "error": _STATE["error"] or "策略未就绪"}
    sym = symbol or _STATE["symbol"]
    # 同一根 1 分钟 K 线内重复算没有意义，缓存 90 秒（页面刷新/多开都只算一次）
    last = _STATE.get("last_signal")
    if (not force and last and last.get("symbol") == sym
            and time.time() - last.get("_t", 0) < CACHE_TTL):
        return {k: v for k, v in dict(last, cached=True).items() if not k.startswith("_")}
    t0 = time.time()
    action, conf, price = st.predict_action({})
    out = {
        "ok": True,
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "strategy": st.strategy_name,
        "symbol": sym,
        "action": int(action),
        "action_text": ACTIONS.get(int(action), "?"),
        "confidence": round(float(conf), 4),
        "threshold": getattr(st, "confidence_threshold", None),
        "above_threshold": bool(conf >= getattr(st, "confidence_threshold", 0)),
        "target_price": price,
        "elapsed_ms": int((time.time() - t0) * 1000),
        "model": {k: _STATE["model_meta"].get(k) for k in ("val_acc", "input_sensitivity")},
        "model_holdout": (_STATE["model_meta"].get("holdout") or {}),
        "disclaimer": "模型信号仅作参考；本进程无下单能力。",
    }
    out["_t"] = time.time()
    _STATE["last_signal"] = out
    try:
        with open(AUDIT, "a", encoding="utf-8") as f:
            f.write(json.dumps({k: out[k] for k in
                                ("ts", "strategy", "symbol", "action", "confidence", "elapsed_ms")},
                               ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass
    return out


def health():
    st = _STATE["strategy"]
    meta = _STATE["model_meta"] or {}
    hold = meta.get("holdout") or {}
    return {
        "ok": _STATE["ready"],
        "error": _STATE["error"],
        "props": _STATE["props"],
        "symbol": _STATE["symbol"],
        "loaded_at": _STATE["loaded_at"],
        "strategies": [{
            "name": getattr(st, "strategy_name", None),
            "loaded": bool(getattr(st, "_loaded", False)),
            "threshold": getattr(st, "confidence_threshold", None),
            "val_acc": meta.get("val_acc"),
            "holdout_trades": hold.get("trades"),
            "holdout_win_rate": hold.get("win_rate"),
            "holdout_return_pct": hold.get("return_pct"),
            "holdout_max_dd": hold.get("max_drawdown"),
        }] if st else [],
        "can_trade": False,
        "note": "本进程只算信号，物理上没有下单能力",
    }


def recent(n=20):
    rows = []
    try:
        with open(AUDIT, "r", encoding="utf-8") as f:
            for line in f.readlines()[-n:]:
                line = line.strip()
                if line:
                    rows.append(json.loads(line))
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "rows": rows}


class H(BaseHTTPRequestHandler):
    def log_message(self, fmt, *a):  # 静音
        pass

    def _send(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path == "/health":
                return self._send(200, health())
            if u.path == "/signal":
                return self._send(200, compute_signal(q.get("symbol"),
                                                      force=q.get("force") == "1"))
            if u.path == "/audit":
                return self._send(200, recent(int(q.get("n", 20))))
            return self._send(404, {"error": "not found"})
        except Exception as e:  # noqa: BLE001
            return self._send(500, {"ok": False, "error": str(e),
                                    "trace": traceback.format_exc()[-800:]})


def main():
    boot()                      # 先加载（慢），再开端口，页面一探就绪
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    print("[strategy-worker] listen http://127.0.0.1:%d  symbol=%s  ready=%s"
          % (PORT, _STATE["symbol"], _STATE["ready"]), flush=True)
    if _STATE["error"]:
        print("[strategy-worker] 启动告警:", _STATE["error"], flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
