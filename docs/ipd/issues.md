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

## ISSUE-TT-STRATEGY-EDGE（P0 · open）

- **现象**：SILmain 1 分钟线 2020-07～2026-10（183.6 万根）上，小时线趋势策略逐月滚动样本外（2021-08 起 63 个月，按风险 1%/笔定手数，含手续费 2.5 美元/边与 1 跳滑点）总收益 −12.7%，胜率 34%，回撤 27%；加入反转与周级别周期后 −16%。2026-03～10 的好成绩来自今年单边行情。
- **规律扫描**：时段效应约 2 基点/小时，低于约 5 基点往返成本；日线 5～20 天短期反转相关约 −0.1。108 组固定参数里最好的夏普 1.19、月均 0.65%，全体中位数约 0，有挑选偏差。
- **模型**：MoE/LSTM 在 46 维特征上训练准确率约 0.32～0.35（三分类随机水平）。
- **结论**：单品种 SIL 现有特征下看不到能同时满足月 >5%、夏普 >2、回撤 <10% 的优势。需换思路（多品种组合、订单流/盘口数据、或调整目标）后再验证。
- **复现**：`python scripts/walkforward_hourly.py --csv ~/trading_data/kline/sil_1m.csv`
