# 需求（OR 清单）

> 规范锚点：《项目文件夹规范_V1》req 桶 —— OR 清单 ＋ 需求分析 ＋ 追溯矩阵 RTM（对标 CMMI 需求管理）
> 建立：2026-12-05 · 陈正霞（PL）

## 真源

**OR 清单真源 = vcompany dptest `docs/ipd/TR1/ors.json`**（全公司 IPD 机器可读真源，CTO reqinv 验收读此文件）。
TigerTrade 族 = `OR-TG-001` ~ `OR-TG-012`（2026-12-04 登记，12 条）。

## OR 清单（转录自 ors.json，2026-12-05 核对）

| OR | 标题 | 状态 | 优先级 |
|---|---|---|---|
| OR-TG-001 | 行情接入与 tick 级采集（第一阶段测试标的 SIL） | delivered | P0 |
| OR-TG-002 | tick 级模型训练（Transformer） | in_progress | P0 |
| OR-TG-003 | 回测与策略评估 | in_progress | P1 |
| OR-TG-004 | 持仓页与下单预览 | delivered | P0 |
| OR-TG-005 | 手工下单链路（开关受控） | in_progress | P0 |
| OR-TG-006 | 下单风控限额与二次确认 | in_progress | P0 |
| OR-TG-007 | 下单门禁与负控 | delivered | P1 |
| OR-TG-008 | 订单审计台账 | delivered | P0 |
| OR-TG-009 | 状态页与 CI/CD 发布 | delivered | P2 |
| OR-TG-010 | 多 Agent 策略协作（投票 / 选举） | in_progress | P1 |
| OR-TG-011 | 网络出口与 API 故障自证 | delivered | P1 |
| OR-TG-012 | 多标的扩展（Phase 2+） | proposed | P2 |

每条 OR 含 14 键（title / description / value / customerAndScenarios / acceptanceCases / specConstraints / orAnchor …）；验收用例为「机械命令 ＋ 期望值 ＋ 实测值」（见 ors.json）。

## 需求分析与 RTM（追溯矩阵）

- **现状：未建。** TR2（OR→FT→SR 分解 ＋ 追溯矩阵）尚未启动；项目当前处在 TR1（OR 登记，2026-12-04）之后、TR2 之前。
- 既有需求 / 测试设计材料（2026-02 QA 评审依据，可追溯）：`docs/需求分析和Feature测试设计.md`（TC-Fx-xxx ↔ AR 映射）。
- 计划：TR2 阶段按 flow-e2e / ipd-lite 流程建 RTM，真源继续落 dptest `docs/ipd/`，本目录留索引。
