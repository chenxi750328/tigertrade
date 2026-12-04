# ADR-0001 · 下单通道 fail-closed（order_enabled 默认关）

- 日期：2026-12-05 · 状态：已采纳（现行）· 作者：陈正霞（PL）
- 背景：项目具备真实下单链路（POST /api/order），但 Tiger API 账户 env=PROD 与否**待总裁裁决**（TSK-DEC-0808），下单通道的生产路径未经确认。
- 决策：`order_enabled` 缺键按 **false** 处理（fail-closed）；置 true 需总裁签字，开发不得自行开启。
- 证据（代码 / 配置原文）：`config/trading.json` 的 `_order_enabled_note`：「功能开关。缺键按 false 处理（fail-closed）。置 true 需总裁签字，开发不得自行开启。」
- 备选与否决：
  - A. 默认开 ＋ 逐单确认：否决 —— 默认即真金暴露，超出待裁范围；二次确认拦不住限额配错。
  - B. 无开关直接下：否决 —— 没有「怎么退回去」（规范 ops 要求），一次配错即真实损失。
  - C. fail-closed（采纳）—— 代价仅是开启时多一步；收益是任何配置漂移下零真金暴露。
