# 系统架构与接口清单

> 规范锚点：《项目文件夹规范_V1》design 桶 —— 架构（领域 / 运行时）＋ 接口清单 ＋ 关键决策 ADR（对标 IPD TR1 领域架构 / TR2 系统设计）
> 建立：2026-12-05 · 陈正霞（PL）· 关键决策见 `adr/`

## 1. 运行时架构（现状，2026-12 实测）

```
Tiger Open API ──▶ 行情采集（tick / 日线）──▶ 本机数据（data/）
                                     │
                        Transformer 训练（本机 RTX 4090）
                                     │
                        回测（backtest_results/，虚拟时间 ↔ sleep 对齐）
                                     │
        策略协作（strategy_designs/，多 Agent 投票 / 选举，OR-TG-010）
                                     │
Web 面板（web/positions_server.py，本机端口）── 持仓页 / 下单预览
                                     │
        下单通道：preview（只读）→ POST /api/order（登录＋二次密码＋限额＋审计）
                                     │
        下单门禁（干净解释器运行，三阶自证，见 ADR-0002 / ADR-0003）
```

- **双解释器**：业务解释器（带 Tiger SDK）负责采集 / 交易；门禁自证在干净解释器跑（判据层脱 SDK、懒加载，@b063f6e —— ADR-0003）。
- **下单通道 fail-closed**：`order_enabled` 缺键按 false（`config/trading.json`）；真实下单需登录会话 ＋ 二次密码 ＋ 限额校验（`config/order_limits.json`，总裁裁定的 10000 / 50000）；一切尝试（含未登录被拒）留痕 `web/.orders.jsonl`（未登录时 who=anonymous 字面量，不是空串）。
- **本地 LLM**：Ollama QW27B，并发 ≤ 2（公司规则）。

## 2. 接口清单（`web/positions_server.py`，2026-12-05 实测）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | /api/summary | 汇总 |
| GET | /api/positions | 持仓（fresh） |
| GET | /api/orders | 订单 |
| GET | /api/payoff | Payoff |
| GET | /api/quote | 行情 |
| GET | /api/roll | 展期 |
| GET | /api/profiles | 策略画像（public） |
| GET | /api/browse | 浏览 |
| GET | /api/strategy/health | 策略健康 |
| GET | /api/strategy/signal | 策略信号 |
| GET | /api/order/preview | **下单预览（只读，无副作用）** |
| POST | /api/login · /api/setup · /api/order · /api/profile · /api/profile/add | **POST 白名单**（其余路径一律 404） |

- `/api/order` 真实下单：登录会话 ＋ 二次密码 ＋ 限额校验；未登录尝试同样 `_audit` 留痕（result=rejected, reason=not_logged_in）。
- 审计台账：`web/.orders.jsonl` —— **生产证据，禁止改动、禁止删除**。

## 3. 关键决策（ADR）

| ADR | 决策 | 一句话理由 |
|---|---|---|
| [ADR-0001](adr/ADR-0001-fail-closed-order-switch.md) | 下单通道 fail-closed（默认关） | 真金＋总裁待裁，必须先能停 |
| [ADR-0002](adr/ADR-0002-gate-three-stage-self-proof.md) | 门禁判据三阶自证＋红态机械验证 | 永不红的门禁＝没有门禁 |
| [ADR-0003](adr/ADR-0003-gate-lazy-import.md) | 判据层脱 SDK（懒加载 import） | 干净解释器跑门禁，解释器不漂移 |
