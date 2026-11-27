#!/usr/bin/env python3
"""记录完整性检查：抓「shell 展开造成的残缺句」。

来历（2026-11-27 我自己的事故）：
  用 mem-write.py 写记忆时 --text 里带反引号，被 bash 当成命令替换执行，
  三处关键表达式被**静默删除**，而命令返回成功、stderr 只有噪声。
  写进文件后读起来像一句通顺但空洞的话：「差分断言的边界： 只在双射时成立」（主语没了）。

★ 为什么需要它：损坏的形状不是乱码，是**语法正确的残缺句**。
  乱码会被人一眼看出；残缺句能通过「非空 / 可解析 / 无控制字符」所有检查，
  只有人回头读才可能发现 —— 而「回头读」没有任何机制保证会发生。本脚本就是那个机制。

判据（每类给该红样本与不该红样本，见 --selftest）：
  R1 冒号/等号后紧跟多个空格再接文字（表达式位被清空）
  R2 空反引号对 `` 或反引号内只有空白
  R3 连续标点（句子被截断后粘连）
  （原 R4「虚词直接收尾」已删除 —— 注意：**不是"正则写得不够好"，是它问错了地方**。
   「没有主语」有两种成因，而**文本层区分不了**：
     ① 记录残缺：shell 吃掉了主语，主语本应存在；
     ② 事实残缺：主语本来就不存在（如那笔真实生产单确实没有 who）。
   两者在字面上是**同一个形状**。要区分只能靠**元信息**（写入是否经过 shell、结构化字段里有没有 who），
   不能靠读那句话。R4 命中的 `无法回答是谁下的。` 正是 ② 而非 ① —— 假红。
   ⇒ 后来者若想"把 R4 的正则改准一点"，方向就是错的：它要判的性质在文本里不存在。）
  R5 command-substitution 噪声痕迹（command not found / 未找到命令）

本判据**只读**，不改任何文件。退出码：0 干净 / 3 有可疑 / 4 环境错。
"""
import argparse
import re
import sys
from pathlib import Path

PATS = [
    ("R1 表达式位被清空（冒号/等号后多空格接文字）", re.compile(r"[：=]\s{2,}\S")),
    ("R2 空反引号对", re.compile(r"``")),
    ("R2b 反引号内只有空白", re.compile(r"`\s+`")),
    ("R3 连续标点（句子粘连）", re.compile(r"[，。；：、]\s{0,2}[，。；：、]")),
    ("R5 shell 替换噪声痕迹", re.compile(r"command not found|未找到命令")),
]


def scan(text, allow_noise=False):
    lines = text.splitlines()
    out = []
    for name, rx in PATS:
        if allow_noise and name.startswith("R5"):
            continue
        hits = [(i + 1, l) for i, l in enumerate(lines) if rx.search(l)]
        out.append((name, hits))
    return out, len(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("path", nargs="?")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--allow-noise", action="store_true",
                    help="允许 R5（用于检查本身引用了该噪声的更正条）")
    a = ap.parse_args()

    if a.selftest:
        dirty = ("差分断言的边界：  只在双射时成立。\n"
                 "我把 `` 写成等价式。\n"
                 "因为 `  ` 同属两域。\n"
                 "这里；；断开了。\n"
                 "结论。\n"
                 "stderr: A: command not found\n")
        clean = ("差分断言的边界：`A ⟺ B` 只在双射时成立。\n"
                 "我把 `mode==preview ⟺ result∈{previewed,rejected}` 写成等价式。\n"
                 "因为 `rejected` 同属两域，非双射。\n"
                 "结论：写成单向蕴含即可。\n")
        dres, _ = scan(dirty)
        cres, _ = scan(clean)
        rows = []
        for (name, hits), (_, chits) in zip(dres, cres):
            rows.append((bool(hits) and not chits, "%s" % name,
                         "脏样本命中 %d 行；干净样本命中 %d 行" % (len(hits), len(chits))))
        ok = sum(1 for r in rows if r[0])
        print("=== 记录完整性判据自证（每类：该红 / 不该红）===")
        for good, name, detail in rows:
            print("  [%s] %s\n         %s" % ("PASS" if good else "FAIL", name, detail))
        print("\n%d/%d 通过" % (ok, len(rows)))
        return 0 if ok == len(rows) else 3

    if not a.path:
        print("用法：audit_record_integrity.py <文件>  |  --selftest")
        return 4
    p = Path(a.path)
    if not p.exists():
        print("环境错：找不到 %s" % p)
        return 4
    res, n = scan(p.read_text(encoding="utf-8"), allow_noise=a.allow_noise)
    bad = 0
    print("=== 记录完整性：%s（%d 行）===" % (p, n))
    for name, hits in res:
        if hits:
            bad += len(hits)
            print("  [可疑] %s —— %d 行" % (name, len(hits)))
            for i, l in hits[:5]:
                print("     %4d | %s" % (i, l[:110]))
        else:
            print("  [干净] %s" % name)
    print("\n可疑行合计 %d" % bad)
    print("不判：内容是否正确、结论是否成立（只判「有没有被 shell 吃掉表达式」）")
    return 0 if bad == 0 else 3


if __name__ == "__main__":
    sys.exit(main())
