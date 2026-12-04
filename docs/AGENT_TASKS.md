# Agent任务分配卡片

**更新**: 2026-02-01

---

## 📄 状态页（docs/status.html）

- **谁刷新**：内容需编辑 <code>docs/status.html</code> 并提交推送，由 GitHub Pages 部署后生效；无自动拉取数据。
- **负责成员**：**陈正霞**（PL）负责内容更新与对外一致性；可委托**陈正与**按任务更新（如测试结果、特性进展），更新后回报。
- **连接**：状态页底部已加「维护与负责」说明及 [PL 约定](docs/PL.md)、[Agent 任务](docs/AGENT_TASKS.md)、[陈正霞陈正与协作分工](shared_rag/best_practices/陈正霞陈正与协作分工_20260201.md) 链接。
- **查找顺序**：Tiger 内找不到时，查**工作区根目录** README（如 `/home/cx/README.md`）、**agentfuture 根目录** README（`/home/cx/agentfuture/README.md`）。详见 [shared_rag/README](shared_rag/README.md)「查找顺序」。

---

## 📋 例行工作（必做，详见 RAG）

执行「例行工作」时必须覆盖以下全部项，**不得遗漏**。完整说明见：`shared_rag/best_practices/例行工作清单_agent必读.md`。**角色与每日例行**（Leader/设计/开发/测试）见：`shared_rag/best_practices/项目角色与每日例行工作.md`。Leader 另须监控项目计划执行与成员进展/问题。

1. **CI/CD 测试**
2. **覆盖率统计**
3. **问题解决**
4. **20 小时稳定性测试（含 20 小时 DEMO 运行）** — 如 `bash scripts/run_20h_demo.sh` 或 `python scripts/stability_test_20h.py`
5. **数据刷新和模型训练**（含多模型对比训练：LSTM/Transformer/Enhanced/MoE）
6. **收益率分析和算法优化** — 收益率分析 + 算法优化（两项都做），如 `python scripts/optimize_algorithm_and_profitability.py`
7. **状态页刷新** — 按进展更新 `docs/status.html`，提交并推送；陈正霞负责，可委托陈正与

---

## 🎯 3个Agent并行配置（推荐）

### Agent 1: 数据工程师 (Data Engineer)
**负责模块**: Module 1, 2, 9
```
✅ Module 1: Data Collection (90%完成)
   - Tick采集器运行中
   - K线数据获取正常
   
📋 Module 2: Data Processing (待开始)
   - 数据清洗pipeline
   - 标准化/归一化
   - 数据增强（镜像、噪声）
   - 训练/验证/测试集划分
   
✅ Module 9: RAG Knowledge (95%完成)
   - 维护知识库
   - 记录经验教训
```

**优先级任务**:
1. 完成数据预处理pipeline
2. 生成标准化的train/val/test.csv
3. 数据质量报告

**输出**:
- `/home/cx/trading_data/processed/train.csv`
- `/home/cx/trading_data/processed/val.csv`
- `/home/cx/trading_data/processed/test.csv`

---

### Agent 2: AI研究员 (AI Researcher)
**负责模块**: Module 3, 4
```
⏳ Module 3: Model Training (30%进行中)
   - Transformer训练
   - LSTM模型
   - 超参数调优
   
📋 Module 4: Feature Discovery (待训练完成)
   - 注意力权重分析
   - 隐藏层表示提取
   - 特征重要性计算
   - 自定义指标生成
```

**优先级任务**:
1. 完成Transformer模型训练（Epoch 1→50）
2. 模型性能验证（准确率、损失）
3. 运行特征发现分析
4. 生成可解释指标

**输出**:
- `/home/cx/tigertrade/models/transformer_best.pth`
- `/home/cx/tigertrade/results/feature_analysis/report.json`

---

### Agent 3: 策略工程师 (Strategy Engineer)
**负责模块**: Module 5, 6, 7, 8
```
📋 Module 5: Strategy Engine (待开始)
   - 基于模型的策略
   - 用户风格策略
   - 多策略组合
   
📋 Module 6: Backtest Engine (待开始)
   - 回测引擎
   - 性能指标（Sharpe、回撤、胜率）
   - 报告生成
   
📋 Module 7: Risk Management (待开始)
   - 止损机制（单笔2%、日5%、周10%）
   - 仓位管理（凯利公式）
   - 风险监控
   
📋 Module 8: Monitoring (待开始)
   - 实时监控
   - 可视化仪表盘
   - 告警系统
```

**优先级任务**:
1. 等待Agent2完成模型
2. 实现基于模型的交易策略
3. 回测验证（目标：盈利率>15%）
4. 集成风险控制

**输出**:
- `/home/cx/tigertrade/strategies/transformer_strategy.py`
- `/home/cx/tigertrade/results/backtest_reports/report_v1.html`

---

## 📊 当前状态总览

```
进度概览:
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Module 1: ████████████████████░░  90%  ✅
Module 2: ░░░░░░░░░░░░░░░░░░░░░░   0%  📋
Module 3: ██████░░░░░░░░░░░░░░░░  30%  ⏳
Module 4: ░░░░░░░░░░░░░░░░░░░░░░   0%  📋
Module 5: ░░░░░░░░░░░░░░░░░░░░░░   0%  📋
Module 6: ░░░░░░░░░░░░░░░░░░░░░░   0%  📋
Module 7: ░░░░░░░░░░░░░░░░░░░░░░   0%  📋
Module 8: ░░░░░░░░░░░░░░░░░░░░░░   0%  📋
Module 9: ███████████████████░░  95%  ✅
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
总体进度: ███████░░░░░░░░░░░░░░  35%
```

---

## 🚦 关键里程碑

### ✅ Milestone 1: 数据就绪
- [x] Tick采集器运行
- [ ] 数据预处理完成
- [x] RAG系统上线

### ⏳ Milestone 2: 模型训练完成
- [ ] Transformer训练完成
- [ ] 特征发现完成
- [ ] 验证准确率 > 60%

### 📋 Milestone 3: 策略回测验证
- [ ] 策略实现
- [ ] 回测盈利率 > 15% ⭐
- [ ] 风险控制集成

### 📋 Milestone 4: 实盘准备
- [ ] 监控系统上线
- [ ] 小资金测试（$1,000-$5,000）
- [ ] 月化盈利 > 10%

---

## 📞 协作规范

### 每日同步
```bash
# Agent 1 报告
echo "Data: 数据预处理进度 XX%，生成了train.csv"

# Agent 2 报告  
echo "AI: 模型训练 Epoch 25/50，Val Loss 0.XX"

# Agent 3 报告
echo "Strategy: 等待模型完成，准备策略代码框架"
```

### 更新RAG
```bash
# 记录重要发现
curl -X POST http://localhost:8000/api/v1/documents \
  -d '{"title":"发现XXX","content":"...","type":"lesson_learned"}'
```

### Git分支
```bash
# Agent 1
git checkout -b feature/data-processing

# Agent 2
git checkout -b feature/model-training

# Agent 3
git checkout -b feature/strategy-engine
```

---

## 🎯 本周目标（2026-01-21周）

**Agent 1**:
- [ ] 完成数据预处理pipeline
- [ ] 生成train/val/test.csv
- [ ] 数据质量报告

**Agent 2**:
- [ ] 完成Transformer训练（Epoch 50/50）
- [ ] 验证模型性能
- [ ] 运行特征发现

**Agent 3**:
- [ ] 设计策略框架
- [ ] 实现回测引擎
- [ ] 准备风险控制模块

---

**🚀 让我们开始并行工作，加速实现月盈利率20%的目标！**
