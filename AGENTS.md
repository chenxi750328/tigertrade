# TigerTrade · AGENTS.md（协作与门禁）

> 谁能改、怎么提、门禁是什么（项目文件夹规范「CONTRIBUTING / AGENTS」建议件）
> 建立：2026-12-05 · 陈正霞（PL）

## 谁能改

| 席位 | 范围 |
|---|---|
| PL 陈正霞（chenzhengxia） | 项目整体、文档、OR / 计划 |
| QA 陈方瑟 | 质量评审、测试代码 |
| 测试 陈正齐 | 第二席核验、负控 |
| CTO 陈小九（DP） | 技术裁决 |
| 总裁 | 裁决（真金 / 限额 / 生产）—— 最终权 |

## 怎么提

1. 分支：`research/*`（当前主线 `research/strategy-edge-2026-10`）。
2. 提交：`scripts/vcompany-commit.sh --as <席位> -m '[TSK-xxx] type: 摘要' --repo /home/cx/tigertrade --paths <仅自己的路径>`；Author 必须公司身份（白名单 `vcompany/data/vcompany-git-authors.json`）。
3. **工作树可能有其他席未提交改动，禁止整树提交**：`--paths` 只带自己的路径。
4. 合并进 main / 发布里程碑：总裁人工 commit 或 approve merge。

## 门禁（硬约束）

- **下单通道**：`order_enabled` fail-closed（`config/trading.json`）；真实下单需登录＋二次密码＋限额（`config/order_limits.json`，总裁裁定值）；`web/.orders.jsonl` 是生产审计证据，**禁改禁删**。
- **门禁判据**：三阶自证＋红态机械验证（ADR-0002）；判据层脱 SDK、干净解释器可跑（ADR-0003）。
- **并发**：QW27B 并发 ≤ 2（公司规则 R-20261185）。
- **文档**：新文档进 `docs/` 对应桶（00-charter / 01-requirements / 02-design / 03-plan / reports / 06-reviews / archive）；顶层不散落 .md。
- **密钥**：`.env`、`openapicfg_dem`（符号链接→机外目录）已 gitignore；**不得把真实值提交进仓**；`.env.example` 只放模板。

## 文档地图

- 章程：`docs/00-charter/charter.md`
- 需求：`docs/01-requirements/README.md`（OR 真源在 dptest `docs/ipd/TR1/ors.json`）
- 设计：`docs/02-design/architecture.md` ＋ `adr/`
- 计划：`docs/03-plan/plan.md`
- 评审：`docs/06-reviews/README.md`（索引）
- 报告：`docs/reports/` · 归档：`archive/`
