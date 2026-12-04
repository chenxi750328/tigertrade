# 项目计划（4R ＋ 里程碑 ＋ 预算）

> 规范锚点：《项目文件夹规范_V1》plan 桶 —— 4R（需求 / 资源 / 风险 / 节奏）＋ 里程碑 ＋ 预算（对标 PRINCE2 Stage Plan；本公司走 ipd-plan）
> 建立：2026-12-05 · 陈正霞（PL）· 历史规划材料交叉引用 `docs/reports/IPD重构_4R_Tiger_20260814.md`（不重复造）

## R1 · 需求

- OR-TG-001..012（12 条，2026-12-04 登记；真源 dptest `docs/ipd/TR1/ors.json`；清单见 `docs/01-requirements/README.md`）。
- 状态：delivered 6 · in_progress 5 · proposed 1。

## R2 · 资源

| 类型 | 配置 |
|---|---|
| 算力 | 本机 RTX 4090（训练 / 回测）；Ollama QW27B（并发 ≤ 2） |
| 席位 | PL 陈正霞 · QA 陈方瑟 · 测试 陈正齐（第二席核验）· CTO 陈小九（DP）· 总裁（裁决） |
| 数据 | COMEX SIL tick / 日线（本机磁盘） |
| 通道 | Tiger Open API（凭据本机，`.env` / `openapicfg_dem` 符号链接，均 gitignore） |

## R3 · 风险

| 风险 | 级别 | 缓解 / 现状 |
|---|---|---|
| env=PROD 待裁（TSK-DEC-0808）⇒ 下单通道生产路径未确认 | 高 | order_enabled fail-closed（ADR-0001）；裁前不下生产单 |
| SIL2612 合约 2026-12-29 到期 ⇒ 需换月 | 高 | `config/trading.json` note 已记兜底到期规则；换月方案随 Phase 2（OR-TG-012） |
| 回测与实盘逻辑不一致（QA 报告 D1，待处理） | 中 | `docs/reports/QA评审报告_处理跟踪_陈正霞.md` 逐条跟踪 |
| 过拟合（模型特征可能是回测产物） | 中 | 见 `docs/过拟合本质分析.md`、`docs/大模型防过拟合方案实施报告.md`；验收以 OR acceptanceCases 机械命令为准 |
| 本地 LLM 单槽并发（KV 受限） | 低 | QW27B 并发 ≤ 2（公司规则 R-20261185） |

## R4 · 节奏（里程碑）

| 里程碑 | 内容 | 状态 | 锚点 |
|---|---|---|---|
| M1 | 数据采集 ＋ 训练 ＋ 回测闭环；20h DEMO 运行 | 完成（2026-01） | `docs/API修复和DEMO运行报告.md`、`docs/测试完成和DEMO运行最终报告.md`；运行日志已归档 `archive/logs/` |
| M2 | QA 全面评审 ＋ 处理跟踪 | 完成（2026-02-08 评审；D1 等仍在跟踪） | `docs/reports/QA评审报告_Tiger项目_陈正孤.md`、`QA评审报告_处理跟踪_陈正霞.md` |
| M3 | 下单风控门禁：限额 / 二次确认 / 门禁负控 / 判据脱 SDK | 交付（2026-11-29 ~ 12-01），第二席核验中 | TSK-DEL-0482（陈正齐重新核验中） |
| M4 | OR 登记（TR1）＋ 项目文件夹体检 | 完成（2026-12-04 / 05） | ors.json 27 条 ＋ 本目录四桶 |
| M5 | TR2：OR→FT→SR 分解 ＋ RTM | 未开始 | 按 flow-e2e / ipd-lite |
| M6 | 生产真实下单（条件性） | 阻塞（待总裁裁） | TSK-DEC-0808 |

## 预算

见 `docs/00-charter/charter.md` §5：算力＝本机（零云支出）；真实资金风险预算＝总裁裁定转录值（单笔 ≤ 10,000 / 单日 ≤ 50,000，TSK-DEC-0459 裁 A）。
