#!/usr/bin/env python3
"""探针守卫：任何「注入 / 打桩 / 选路由」动作之后，先断言注入确实生效。

来历：2026-11-27 一晚四次「注入打错目标」，同一形态——
  1) 变异短路了 /api/profile 的守卫，我要改的是 /api/order 的
  2) 注入了不存在的锚（文件里根本没那个字符串），替换没匹配，文件没变
  3) preview 用 POST 打，它是 do_GET 路由 ⇒ 404，差点当成产品缺陷上报
  4) G8 插入命中占位分支里的同名锚（两个分支都有同一个锚）
共同点：**探针不是产品，探针自带一套环境假设，而产品的环境假设不同。**
所以不能靠"记得检查"，要机械断言。本模块就干这件事。

三类断言对应三次事故：
  require_file_changed  —— 注入是否真的落盘（治 2）
  require_patched       —— 打桩是否真的替换了那个对象（治 1）
  require_route         —— 这个方法是不是真的处理那个路径（治 3、4）

用法：
    from probe_guard import snapshot, require_file_changed, require_patched, require_route
    before = snapshot(PATH)
    ... 改动 ...
    require_file_changed(PATH, before, "变异：把文案写死")

    orig = ps._order_enabled
    ps._order_enabled = lambda: (True, "drill")
    require_patched(ps, "_order_enabled", orig, "演练：打开功能开关")

    require_route(ps, "/api/order/preview", "GET", "演练：试算请求")

失败抛 ProbeNotApplied —— 与产品缺陷要区分开，它表示**这次测试本身无效**，
而不是被测物有错。调用方应把它当成环境/脚本错误（退出码 4），不要当成红项。
"""


class ProbeNotApplied(RuntimeError):
    """探针没打到被测物上。不是产品缺陷，是这次测试无效。"""


def snapshot(path):
    """文件内容指纹；文件不存在返回 None（存在性变化也算变化）。"""
    import hashlib
    try:
        return hashlib.sha256(open(path, "rb").read()).hexdigest()
    except FileNotFoundError:
        return None


def require_file_changed(path, before, label=""):
    """断言注入真的落盘了。before 必须是 snapshot(path) 的原返回值。"""
    after = snapshot(path)
    if after == before:
        raise ProbeNotApplied(
            "%s：注入未落盘 —— %s 的 sha256 前后相同（%s）。"
            "常见原因：锚字符串在文件里不存在，replace 静默无效。"
            % (label or "注入", path, str(before)[:12]))


def require_unique_anchor(source, anchor, label=""):
    """断言要替换的锚在源文本里**恰好出现 1 次**。

    治「锚不唯一」这一类：同一行/同一句在多个分支里都出现时，`str.replace(..., 1)`
    会改到第一个 —— 而第一个往往不是你要改的那个分支。
    症状与前一类不同：锚不存在是**静默**（文件没变、rc 全绿），
    锚不唯一是**报一个不相干的错**（如 UnboundLocalError）。
    后者好发现一点，但前提是你知道「这个错不该出现在这里」本身就是线索。
    """
    n = source.count(anchor)
    if n == 1:
        return 1
    if n == 0:
        raise ProbeNotApplied(
            "%s：锚不存在 —— 待替换文本在源文件里出现 0 次，"
            "replace 会静默无效（文件不变、判据照常跑、什么都不报）。锚前 60 字：%r"
            % (label or "注入", anchor[:60]))
    raise ProbeNotApplied(
        "%s：锚不唯一 —— 该文本出现 %d 次，str.replace(..., 1) 会改到第一处，"
        "而第一处未必是你要改的分支。请用更长的上下文把锚唯一化。"
        % (label or "注入", n))


def require_patched(module, name, original, label=""):
    """断言打桩真的替换了目标对象。original 必须是打桩前取到的值。"""
    now = getattr(module, name, "<缺失>")
    if now is original or now == original and now is not original:
        # 同一对象 ⇒ 没替换；相等但不是同一对象 ⇒ 允许（如换成等值新对象）
        pass
    if now is original:
        raise ProbeNotApplied(
            "%s：打桩未生效 —— %s.%s 仍是原对象。"
            "常见原因：改的是同名但不同模块/不同类的属性。"
            % (label or "打桩", getattr(module, "__name__", module), name))
    return now


def require_route(module, path, method, label=""):
    """断言 path 确实由 Handler.do_<METHOD> 处理（而不是同名路径出现在别的方法里）。

    这是治「按第一处同名落点改」的那一类：一个路径字符串可能在多个 do_* 里出现，
    也可能在注释/文档里出现；只有对应方法的源码里有 `path == "<path>"` 才算数。
    """
    import inspect
    hname = "do_%s" % method.upper()
    handler = getattr(module, "Handler", None)
    if handler is None:
        raise ProbeNotApplied("%s：模块里没有 Handler 类" % (label or "路由"))
    fn = getattr(handler, hname, None)
    if fn is None:
        raise ProbeNotApplied("%s：Handler 没有 %s" % (label or "路由", hname))
    try:
        src = inspect.getsource(fn)
    except OSError as exc:
        raise ProbeNotApplied("%s：读不到 %s 源码（%s）" % (label or "路由", hname, exc))
    if ('path == "%s"' % path) not in src:
        raise ProbeNotApplied(
            "%s：%s 并不是由 %s 处理的 —— %s 源码里没有 path == \"%s\"。"
            "换个方法打会得到 404，而 404 很容易被误判成产品缺陷。"
            % (label or "路由", path, hname, hname, path))
    return True
