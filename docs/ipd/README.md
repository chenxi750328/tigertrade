# TigerTrade · IPD（本仓独立）

Tiger 是**独立项目**。本目录是 IPD 真源。

**禁止**：把 Tiger 工单、Intake、交付件、质量活动登记进 `vcompany/`；禁止跑 `vc-ipd-compose` / `vc-wo-orchestrate` / `vc-wo-checker` 管本仓。

| 文件 | 用途 |
|------|------|
| [INTAKE-20260814.json](INTAKE-20260814.json) | 本轮重构 Intake |
| [deliverables-v1.json](deliverables-v1.json) | 交付件登记（S2） |
| [../reports/IPD重构_4R_Tiger_20260814.md](../reports/IPD重构_4R_Tiger_20260814.md) | 4R 主链 |
| [../reports/IPD质量活动补充_合约滚动与上库_20260814.md](../reports/IPD质量活动补充_合约滚动与上库_20260814.md) | 验证/服务域活动 |
| [../reports/账号与合约状态探测_20260814.md](../reports/账号与合约状态探测_20260814.md) | 账号/合约探测 |

八域在本仓落地：需求/设计看 `docs/需求分析和Feature测试设计.md`；验证看 pytest + `scripts/verify_design_completeness_and_dfx.py`；服务看本目录 ISSUE 草稿与 `docs/盈利目标和风险控制.md`。
