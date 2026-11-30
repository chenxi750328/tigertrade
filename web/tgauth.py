#!/usr/bin/env python3
"""极简登录认证（纯标准库，无第三方依赖）。

设计：
- 密码：PBKDF2-HMAC-SHA256(120k 轮) + 随机盐，存 .auth/password.txt（0600）
- 会话：HMAC-SHA256 签名 Cookie `tg_sess=v1|user|exp|sig`，默认 12 小时
- 限速：内存 per-IP 失败计数，300s 窗口内 8 次失败 → 429
- 单用户；用户名不参与鉴权（只做展示），密码是唯一凭证

用法：
    python3 positions_server.py --set-password 'xxx'     # 设置/重置密码
"""
import hashlib
import hmac
import os
import secrets
import time

WEB_DIR = os.path.dirname(os.path.abspath(__file__))
AUTH_DIR = os.path.join(WEB_DIR, ".auth")
PW_FILE = os.path.join(AUTH_DIR, "password.txt")
KEY_FILE = os.path.join(AUTH_DIR, "session.key")

COOKIE = "tg_sess"
USER = os.environ.get("TG_USER", "tiger")
TTL = 12 * 3600
ITER = 120_000
WIN = 300
MAX_FAIL = 8

_fails = {}


def _ensure_dir():
    os.makedirs(AUTH_DIR, exist_ok=True)


def secret():
    """会话签名密钥（首次自动生成并落盘 0600）。"""
    _ensure_dir()
    if not os.path.exists(KEY_FILE):
        with open(KEY_FILE, "w", encoding="utf-8") as f:
            f.write(secrets.token_hex(32))
        os.chmod(KEY_FILE, 0o600)
    with open(KEY_FILE, encoding="utf-8") as f:
        return f.read().strip()


def has_password():
    return os.path.exists(PW_FILE) and os.path.getsize(PW_FILE) > 0


def set_password(pw):
    _ensure_dir()
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt.encode("utf-8"), ITER).hex()
    with open(PW_FILE, "w", encoding="utf-8") as f:
        f.write("pbkdf2_sha256$%d$%s$%s\n" % (ITER, salt, dk))
    os.chmod(PW_FILE, 0o600)


def check_password(pw):
    if not pw or not has_password():
        return False
    try:
        with open(PW_FILE, encoding="utf-8") as f:
            algo, it, salt, dk = f.read().strip().split("$")
        if algo != "pbkdf2_sha256":
            return False
        calc = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt.encode("utf-8"), int(it)).hex()
    except Exception:  # noqa: BLE001
        return False
    return hmac.compare_digest(calc, dk)


def _sign(payload):
    return hmac.new(secret().encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def make_token(user=USER):
    exp = int(time.time()) + TTL
    payload = "v1|%s|%d" % (user, exp)
    return "%s|%s" % (payload, _sign(payload))


def verify_token(tok):
    """合法且未过期 → 返回用户名；否则 None。"""
    if not tok:
        return None
    parts = tok.split("|")
    if len(parts) != 4 or parts[0] != "v1":
        return None
    payload = "|".join(parts[:3])
    try:
        if not hmac.compare_digest(_sign(payload), parts[3]):
            return None
        if int(parts[2]) < time.time():
            return None
    except Exception:  # noqa: BLE001
        return None
    return parts[1]


def blocked(ip):
    now = time.time()
    arr = [t for t in _fails.get(ip, []) if now - t < WIN]
    _fails[ip] = arr
    return len(arr) >= MAX_FAIL


def note_fail(ip):
    _fails.setdefault(ip, []).append(time.time())


def clear_fail(ip):
    _fails.pop(ip, None)


def cookie_header(tok):
    return "%s=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=%d" % (COOKIE, tok, TTL)


def clear_cookie_header():
    return "%s=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0" % COOKIE


_PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1">
<title>登录 · 老虎证券 账户 683505</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Helvetica Neue",Arial,sans-serif;
background:#f4f5f7;color:#1b1f27;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:24px}
.card{width:100%;max-width:360px;background:#fff;border-radius:16px;box-shadow:0 8px 28px rgba(20,30,80,.10);overflow:hidden}
.hd{background:linear-gradient(160deg,#2440b3 0%,#1a2f8c 100%);color:#fff;padding:22px 20px 26px}
.hd .brand{display:flex;align-items:center;gap:9px;font-size:14px;font-weight:600;opacity:.95}
.hd .logo{width:24px;height:24px;border-radius:7px;background:rgba(255,255,255,.18);display:flex;
align-items:center;justify-content:center;font-size:13px}
.hd h1{font-size:19px;margin-top:14px;font-weight:700}
.hd p{font-size:12px;opacity:.85;margin-top:5px}
.body{padding:20px}
label{display:block;font-size:12px;color:#6b7280;margin:12px 0 6px}
input{width:100%;height:42px;border:1px solid #e3e5ea;border-radius:10px;padding:0 12px;font-size:14px;
background:#fafbfc;outline:none;transition:border-color .15s}
input:focus{border-color:#2440b3;background:#fff}
button{width:100%;height:44px;margin-top:18px;border:none;border-radius:10px;font-size:15px;font-weight:600;
color:#fff;background:linear-gradient(160deg,#2440b3,#1a2f8c);cursor:pointer}
button:active{opacity:.9}
.err{margin-top:14px;font-size:12.5px;color:#cf1322;background:#fff1f0;border:1px solid #ffccc7;
border-radius:8px;padding:9px 11px;line-height:1.5}
.tip{margin-top:14px;font-size:11.5px;color:#8a909b;line-height:1.6}
code{background:#f0f1f3;border-radius:4px;padding:1px 5px;font-size:11px;color:#3d434d}
</style></head><body>
<div class="card">
  <div class="hd">
    <div class="brand"><span class="logo">虎</span> 老虎证券 · 账户</div>
    <h1>综合账户 683505</h1>
    <p>登录后可查看持仓、组合策略与委托记录</p>
  </div>
  <div class="body">
    __BODY__
  </div>
</div>
</body></html>
"""

_FORM = """<form method="post" action="/api/login">
  <label>用户名</label>
  <input name="user" value="__USER__" autocomplete="username" autofocus>
  <label>密码</label>
  <input name="password" type="password" autocomplete="current-password" placeholder="请输入访问密码">
  <button type="submit">登录</button>
</form>
__ERR__
<div class="tip">⚠️ 登录仅放行数据访问；下单需功能开关开启 + 二次确认密码，且受单笔/单日限额约束（超限会被拒并说明原因）。</div>"""

_SETUP = """<div class="err">首次使用：先给本页设一个访问密码。</div>
<form method="post" action="/api/setup">
  <label>设置密码（至少 6 位）</label>
  <input name="password" type="password" autocomplete="new-password" placeholder="至少 6 位" autofocus>
  <label>再输一次</label>
  <input name="password2" type="password" autocomplete="new-password" placeholder="确认密码">
  <button type="submit">设置并进入</button>
</form>
__ERR__
<div class="tip">密码只在登录时用；服务端只存 PBKDF2 哈希，不存明文。<br>
事后重置：<code>python3 positions_server.py --set-password '新密码'</code></div>"""

_SETUP_ERR = '<div class="err">__MSG__</div>'

_THROTTLED = """<div class="err">密码错误次数过多，请 5 分钟后再试。</div>
<div class="tip">窗口 300 秒 / 上限 8 次失败；限速按来源 IP 计数。</div>"""


def login_page(error=False, throttled=False, setup_error=""):
    """error=True: 用户名/密码错；setup_error: 首次设置密码校验失败原因。"""
    if throttled:
        body = _THROTTLED
    elif not has_password():
        err = _SETUP_ERR.replace("__MSG__", setup_error) if setup_error else ""
        body = _SETUP.replace("__ERR__", err)
    else:
        err = '<div class="err">用户名或密码不正确。</div>' if error else ""
        body = _FORM.replace("__USER__", USER).replace("__ERR__", err)
    return _PAGE.replace("__BODY__", body)
