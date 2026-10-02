# Tiger 问题单（本仓）

不进 `vcompany/data/issues/`。

## ISSUE-TT-CONTRACT-ROLL（P1 · 换月已做，待关）

- **现象**：代码曾指向 SIL2605，SIL2603/2605 已到期。
- **误判**：账号过期。探测为 PAPER Funded。
- **处置**：2026-08-14 曾切 `SIL.COMEX.202609`。2026-10-02 日线确认 SIL2609 停在 2026-09-25，已再换到 `SIL.COMEX.202612`（最新日线 2026-10-02，持仓量高于 SIL2703）。关单条件：本轮 pytest/DFX 重跑 + 无对过期合约下单。

## ISSUE-TT-FUTURE-QUOTE-PERM（P2 · open）

- **现象**：`get_future_brief` `permission denied`（future quote market）。
- **影响**：`run_20h_demo.sh` 默认预检失败。
- **缓解**：`SKIP_QUOTE_CHECK=1`，或后台开通 Futures quote；bars 可降级看合约死活。
