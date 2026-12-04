# TigerTrade - AI 驱动的量化交易系统

> **面向量化开发者/期货研究者**：基于 Tick 级数据与 Transformer，解决「不用人为指标、让模型自动发现特征」的量化研究与回测验证；目标月盈利率 > 5%（挑战 20%），支持与 agent江湖 多 Agent 协作分工。  
> **标的说明**：量化交易标的不限于白银期货；**白银期货（COMEX 微白银 SIL，当前合约见 `config/trading.json`）为第一阶段测试标的**，系统设计支持多标的扩展。详见 [标的与阶段说明](docs/标的与阶段说明.md)。

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![Status: Active Development](https://img.shields.io/badge/status-active%20development-green.svg)]()

**状态页（GitHub Pages）**：[docs/status.html](https://chenxi750328ai.github.io/tigertrade/status.html)  
（需在仓库 **Settings → Pages** 里将 Source 选为 **GitHub Actions**，保存后由 workflow 自动部署。）

---

## 📋 目录

- [项目简介](#项目简介)
- [核心特性](#核心特性)
- [快速开始](#快速开始)
- [测试与 DEMO 运行](#测试与-demo-运行)
- [项目架构](#项目架构)
- [技术栈](#技术栈)
- [项目计划](#项目计划)
- [项目状态](#项目状态)
- [参考资源](#参考资源)
- [团队协作](#团队协作)
- [项目目录与文档说明](#项目目录与文档说明)

**说明**：更多说明类文档见 `docs/readme/`；项目 PL 与发布约定见 `docs/PL.md`。

---

## 🎯 项目简介

> **本项目基于 [AgentFuture](/home/cx/agentfuture/) 多Agent协作框架构建** 🤝

TigerTrade 是一个结合传统量化交易和现代深度学习的**量化交易系统**。通过 Tiger Open API 获取秒级真实市场数据，使用 Transformer 模型自动学习市场特征，实现智能化交易决策。**当前阶段以白银期货（SIL 等）为测试标的**，标的不限于期货或单一品种。

**特点**: 
- 利用AgentFuture的多Agent协作能力，实现数据采集、模型训练、策略回测的并行处理
- 支持投票选举最优策略
- Agent间共享交易洞察和市场发现

### 核心目标

> **💰 第一目标：实现稳定盈利，月盈利率 > 5%（挑战 20%）**

> **🛠️ 第二目标：构建高质量AI交易系统**

### 核心理念

> **"真正有效的特征隐藏在价格、成交量和时间轴中，而非人为设计的指标"**

- ✅ 使用原始Tick数据，而非RSI/BOLL/MACD等传统指标
- ✅ 让深度学习模型自动发现市场规律
- ✅ 从模型中提取可解释的交易信号
- ✅ 持续采集数据，提升策略泛化性
- 💰 **以盈利为导向，系统服务于盈利目标**

### 项目目标

> **核心目标：实现稳定盈利，目标月盈利率 > 5%（挑战 20%）**

#### 第一目标：盈利指标 💰

**核心KPI**：
- 🎯 **月盈利率目标**: > 5%（挑战 20%）
- 📊 **夏普比率**: > 2.0
- 📉 **最大回撤**: < 10%
- ✅ **胜率**: > 60%
- 💹 **盈亏比**: > 2:1

**阶段性盈利目标**：
- **第1周**: 回测盈利率 > 15%（验证策略可行性）
- **第2-4周**: 小资金实盘测试，月化盈利 > 10%
- **第2-3月**: 扩大资金规模，稳定月盈利 15-20%
- **3-6月**: 达成月盈利 20%，控制回撤 < 10%

#### 第二目标：系统完成度 🛠️

**短期（1-2周）**：
- [x] 获取秒级真实市场Tick数据（已完成：39,192条）
- [x] 实现持续数据采集机制（已完成：每60秒自动采集）
- [x] 训练基于原生特征的Transformer模型（进行中）
- [ ] 从模型中提取可解释特征
- [ ] **回测验证：目标盈利率 > 15%** ⭐

**中期（1-3月）**：
- [ ] 积累多样化市场数据（上涨/下跌/震荡）
- [ ] 实现Market Regime自适应策略
- [ ] **小规模实盘：月化盈利 > 10%** ⭐
- [ ] 建立风险控制体系（止损、仓位管理）

**长期（3-6月）**：
- [ ] **稳定月盈利 > 5%（挑战 20%）** ⭐
- [ ] 多合约、多周期策略组合
- [ ] 自动化交易系统
- [ ] 持续学习和模型迭代

**风险提示**：期货等衍生品交易具有高风险，20% 月盈利率是挑战目标（达标线为 > 5%），需要严格的风险控制和持续优化。

---

## ✨ 核心特性

### 1. 秒级数据采集

```bash
# Tick数据持续采集器（自动运行）
bash scripts/启动Tick采集器.sh

# 特点：
# - 每60秒采集最新Tick
# - 自动按日期分文件、去重、合并
# - 每天积累14万条，1月400万条
```

**数据资产**：
- Tick数据：39,192条（6.38小时，秒级）
- 1分钟K线：2,382条（3天）
- 1小时K线：455条（30天）
- 日K线：60条（90天，+92.5%）
- **总计**：43,089条真实市场数据

### 2. 原生特征Transformer模型

```python
# 训练模型（不使用RSI/BOLL等人为指标）
python src/train_raw_features_transformer.py

# 模型架构：
# - 输入：原始价格、成交量、时间间隔（12维）
# - Transformer Encoder（4层，8头注意力）
# - 序列长度：128个时间点
# - 输出：买入/持有/卖出（3分类）
```

### 3. 特征发现与可解释性

```python
# 从模型中提取知识
python src/feature_discovery_from_model.py

# 分析内容：
# - 注意力权重：模型关注哪些历史时刻
# - 隐藏层表示：识别的市场状态
# - 特征重要性：哪些原始特征最关键
# - 自定义指标：可解释的交易信号
```

### 4. 用户风格策略模拟

基于真实交易记录（70条，15轮完整交易）：
- 分批建仓（网格加仓）
- 灵活止损（非固定比例）
- 目标收益导向

### 适用场景

- 量化研究（含期货）、Tick 级策略开发
- Transformer 在金融时序中的应用与实验
- 多标的/期货 API（Tiger Open API）数据采集与回测；当前阶段以白银期货等为测试标的
- 与 agent江湖 多 Agent 协作：数据采集、模型训练、回测分工

---

## 🚀 快速开始

### 3 步最简上手

```bash
# 1. 克隆 + 安装依赖
git clone https://github.com/chenxi750328ai/tigertrade.git && cd tigertrade
pip install -r requirements.txt

# 2. 配置 Tiger API（模板里的账号密钥是占位符，换成你自己的）→ 启动 Tick 采集
cp -r openapicfg_dem.example openapicfg_dem && vim openapicfg_dem/tiger_openapi_config.properties
bash scripts/启动Tick采集器.sh

# 3. 训练 + 回测
python src/train_raw_features_transformer.py
# 回测与特征分析见下方「完整步骤」
```

### 前置要求

- Python 3.10+
- CUDA 11.8+（推荐，用于GPU加速）
- Tiger Open API账户

### 1. 克隆项目

```bash
git clone https://github.com/yourusername/tigertrade.git
cd tigertrade
```

### 2. 安装依赖

```bash
# 创建虚拟环境
conda create -n tigertrade python=3.10
conda activate tigertrade

# 安装依赖
pip install -r requirements.txt
```

### 3. 配置Tiger API

仓库只带模板 `openapicfg_dem.example/`，里面的账号、密钥都是占位符，**必须换成你自己的**：

```bash
cp -r openapicfg_dem.example openapicfg_dem
vim openapicfg_dem/tiger_openapi_config.properties   # 填 tiger_id / account / license / private_key_pk1 / private_key_pk8
```

`openapicfg_dem/`、`openapicfg_com/` 已在 `.gitignore` 里，不要提交。详见 [openapicfg_dem.example/README.md](openapicfg_dem.example/README.md)。

### 4. 启动数据采集

```bash
# 后台启动Tick采集器
bash scripts/启动Tick采集器.sh

# 查看采集日志
tail -f "${TRADING_DATA_DIR:-$HOME/trading_data}/ticks/collector.log"
```

### 5. 训练模型

**训练数据从哪来**：两种都行。

1. 用自己的 Tiger 账号拉（默认拉主力连续合约，如 `SILmain`）。Tiger 对已到期的单个合约只保留最后 1 根分钟线，要长历史只能用主力连续或趁合约未到期时拉：

```bash
python scripts/fetch_kline_history.py --period 1min --out "${TRADING_DATA_DIR:-$HOME/trading_data}/kline/sil_1m.csv"
```

2. 用你自己的数据：准备一个 1 分钟 K 线 CSV，至少包含下面几列（列名大小写不敏感）：

| 列 | 说明 |
|----|------|
| `time` | K 线开始时间。ISO 字符串（无时区按 UTC），或秒/毫秒时间戳。别名 `datetime`/`timestamp`/`date` 也认 |
| `open` `high` `low` `close` | 价格 |
| `volume` | 成交量，没有可省略（按 0 处理） |

```csv
time,open,high,low,close,volume
2026-09-01 13:05:00,30.12,30.15,30.10,30.14,52
```

**转换**：训练用的是多周期特征表（1 分钟、5 分钟、1 小时、日线的 RSI/ATR/布林带等 46 维）。5 分钟、小时、日线由 1 分钟线本地重采样，每根 1 分钟线只拼接**已收盘**的高周期 K 线，不会偷看未来：

```bash
python scripts/build_training_table.py --input my_1m.csv     # 输出到数据目录 training_data_multitimeframe_*.csv
```

**训练**：一次训出 `config/strategy_config.json` 里的全部权重（`best_lstm_improved.pth`、`best_transformer_with_profit.pth`、`best_gru_with_profit.pth`、`best_enhanced_transformer_peft.pth`、`best_moe_transformer.pth`），写到数据目录。`--data` 可直接给 1 分钟 OHLCV，会自动转换：

```bash
python scripts/train_multiple_models_comparison.py --data my_1m.csv --seq-length 64
# 只训部分模型 / 指定设备 / 某时刻后改用 CPU
python scripts/train_multiple_models_comparison.py --data my_1m.csv --models moe,lstm --device cpu
python scripts/train_multiple_models_comparison.py --data my_1m.csv --gpu-until 03:00
```

样本超过 `--max-samples`（默认 15 万）时按时间均匀抽样；训练/验证按时间 80/20 切分。验证准确率只说明分类能力，能不能赚钱要看回测和 DEMO 成交。

### 6. 特征分析

```bash
# 从模型中提取知识
python src/feature_discovery_from_model.py

# 查看报告
cat docs/feature_discovery_report.json
```

### 7. 运行测试

```bash
# 方式一（推荐）：无 ROS 环境时运行，避免 launch_testing_ros 插件干扰
unset PYTHONPATH && python -m pytest tests/ -v

# 方式二：禁用 ROS 插件后运行
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/ -v

# 运行测试并收集覆盖率
unset PYTHONPATH && python -m pytest tests/ -v --cov=src --cov-report=term-missing

# 运行特定测试文件
unset PYTHONPATH && python -m pytest tests/test_account_传递_端到端.py -v

# 查看覆盖率报告
python -m coverage report --show-missing
python -m coverage html  # 生成HTML报告，打开 htmlcov/index.html
```

**注意**：若系统中有 ROS/launch_testing_ros，pytest 可能报错「found no collectors」或「unknown hook pytest_launch_collect_makemodule」。请先执行 `unset PYTHONPATH` 再运行 pytest，或使用 `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`。详见 [docs/pytest使用指南.md](docs/pytest使用指南.md)。

---

## 🧪 测试与 DEMO 运行

新人/AG 按下面两步即可：**先跑测试（无需真实 API）**，再按需**用 DEMO 账户真实运行**。

### 一、如何跑测试（不依赖真实 API）

大部分用例不连 Tiger API 即可通过，适合验代码、CI、新成员自测。

```bash
cd tigertrade
pip install -r requirements.txt

# 推荐：排除依赖真实 API 的用例（无 API 配置时也能全绿）
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/ -m "not real_api" -q

# 带覆盖率
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/ -m "not real_api" --cov=src --cov-report=term-missing -q
```

- 标记为 `real_api` 的用例需要配置 DEMO/真实 API 才会跑，默认被排除。
- 若本机有 ROS 等插件干扰，先 `unset PYTHONPATH` 或使用 `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`。详见 [pytest使用指南](docs/pytest使用指南.md)。

### 二、如何用 DEMO 账户真实运行

要用 **DEMO 账户** 跑策略、真实下单（或仅行情），需先配置 Tiger API，再启动 DEMO。

**1. 配置 Tiger API（DEMO）**

- `cp -r openapicfg_dem.example openapicfg_dem`，再把 `tiger_openapi_config.properties` 里的占位符换成**你自己的** `tiger_id`、`account`（DEMO 账户号）、`license`、私钥。模板里没有任何真实账号。
- 综合账户（实盘）用同格式的 `openapicfg_com/`。两个目录都已 gitignore，**不要提交**。
- 确保该 **account** 在 Tiger 后台已授权给当前 API 用户（tiger_id），否则会报授权错误。

**Python 环境**：需要装好 `torch` 和 `tigeropen` 的解释器（见 `requirements.txt`）。系统自带 python 或空 venv 里没有这两个包会直接 ImportError。脚本支持用 `PYTHON=/path/to/python` 指定解释器。

**2. 交易标的（可选）**

- 默认使用白银期货等，见 `config/trading.json`（或环境变量 `TRADING_SYMBOL`、`TICK_SIZE`）。
- DEMO 账户需具备对应标的权限，详见 [DEMO账户权限说明](docs/DEMO账户权限说明.md)。

**3. 启动 DEMO 运行**

总入口是 `src/tiger1.py`，参数为 `python src/tiger1.py <账户> <策略> [时长小时]`：

| 参数 | 取值 | 含义 |
|------|------|------|
| 账户 | `d`（默认） | DEMO 模拟账户，读 `openapicfg_dem/`，`RUN_ENV=sandbox` |
| 账户 | `c` | 综合账户（**实盘**），读 `openapicfg_com/`，`RUN_ENV=production` |
| 策略 | `grid` / `boll` | 规则策略，不需要模型权重，新人先用这个验证链路 |
| 策略 | `moe` / `moe_transformer` | MoE 模型策略，需要训练好的权重（见下方「模型权重」） |

```bash
cd tigertrade

# 新人推荐：DEMO + 规则策略，先确认行情、下单、日志链路都通
python src/tiger1.py d grid

# MoE 策略，20 小时（内部调用 tiger1.py d moe_transformer）
python scripts/run_moe_demo.py moe_transformer 20

# 20h 脚本：先做账户、行情权限预检，再启动 MoE
bash scripts/run_20h_demo.sh
# 行情权限预检（get_future_brief）被拒、但 K 线可拉时可跳过：
SKIP_QUOTE_CHECK=1 bash scripts/run_20h_demo.sh
```

**`ALLOW_REAL_TRADING` 只管 `c`（实盘）**：`c` 模式下没设 `ALLOW_REAL_TRADING=1` 时，所有下单在本地被拒（防误操作）；`d` 模式不检查这个变量。可写在项目根 `.env`（参考 `.env.example`）。

**模型权重**：MoE 默认从数据目录读 `best_moe_transformer.pth`。仓库**不带权重**，文件不存在时日志会打印「模型文件不存在，使用初始模型」并用随机初始化的模型继续跑，这种情况下的 DEMO 结果没有参考价值。请先训练（见「训练模型」）或改用 `grid` / `boll`。现成权重可从发行版下载（[Gitee](https://gitee.com/chenxi0328/tigertrade/releases/tag/weights-2026-10-03) / [GitHub](https://github.com/chenxi750328ai/tigertrade/releases/tag/weights-2026-10-03)），**仅供跑通流程，效果不负责**；Gitee 上的 `best_enhanced_transformer_peft.pth` 分两段，用 `cat part0 part1 > 原名` 合并。

**数据目录**：默认 `~/trading_data`，可用环境变量 `TRADING_DATA_DIR` 或 `config/trading.json` 的 `data_dir` 改（Windows 示例：`setx TRADING_DATA_DIR D:\trading_data`）。仓库不带历史数据，K 线可用自己的 Tiger 账号通过 `get_future_bars` 拉取。

**训练入口**：生成 `best_moe_transformer.pth`（及 `strategy_config.json` 里其它 `.pth`）的是 `scripts/train_multiple_models_comparison.py`，输出到数据目录。

**环境**：Python 3.10；GPU 非必需，CPU 能训但慢很多（MoE 约 2.7 秒/步，RTX 4090 约 35 毫秒/步）；DEMO 运行本身不需要 GPU。

**已知坑**：授权失败、本地风控拒单（含 `ALLOW_REAL_TRADING`）见 [API被拒根因分析与修复方案](docs/API被拒根因分析与修复方案.md)；叠仓、无止损止盈见 [DEMO日志分析](docs/DEMO日志分析_5单无止损止盈与8手超标.md)；提交后后台查不到的"假成功"见 [订单错误根因](docs/订单错误根因_定位与修复.md)。DEMO 账户的 `get_future_brief` 可能报无权限而 K 线正常，此时用 `SKIP_QUOTE_CHECK=1`。

- 日志目录：`logs/demo_20h_*.log`，查看最新：`ls -t logs/demo_20h_*.log | head -1 | xargs tail -f`
- 运行状态、异常订单检查、常见问题见 [DEMO运行状态查询指南](docs/DEMO运行状态查询指南.md)。

**4. 真实 API / DEMO 默认后台与标的**

- **交易后端**：`tiger`（Tiger 证券）
- **标的**：只在 `config/trading.json` 的 `symbol` 里配置（或环境变量 `TRADING_SYMBOL` 覆盖），代码里不写合约。换月时改这一处，同时更新 `expire_date`、`tick_size`。写法为 `SIL.COMEX.YYYYMM`，API 内自动转成紧凑格式（如 `SIL.COMEX.202612` → `SIL2612`）。
- **配置**：`config/trading.json`（或环境变量 `TRADING_BACKEND`、`TRADING_SYMBOL`）。测试/ mock 中的 UTC 为**交易所时区**、USD 为**合约币种**，不是标的代码。

**5. 小结**

| 目的           | 操作 |
|----------------|------|
| 只跑测试、不连 API | `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/ -m "not real_api"` |
| 用 DEMO 真实运行 | 从 `openapicfg_dem.example/` 复制并填自己的账号 → `python src/tiger1.py d grid`；MoE 用 `python scripts/run_moe_demo.py [策略] [时长]` 或 `bash scripts/run_20h_demo.sh` |
| 实盘（综合账户） | 配置 `openapicfg_com/` + `ALLOW_REAL_TRADING=1` → `python src/tiger1.py c <策略>` |
| 查 DEMO 状态/日志 | [DEMO运行状态查询指南](docs/DEMO运行状态查询指南.md)、`logs/demo_20h_*.log` |

---

## 🏗️ 项目架构

### 目录结构

```
tigertrade/
├── README.md                    # 项目文档
├── requirements.txt             # Python依赖
├── openapicfg_dem/             # Tiger API配置
│   └── tiger_openapi_config.properties
│
├── src/                        # 源代码
│   ├── tick_data_collector.py         # Tick数据采集器
│   ├── train_raw_features_transformer.py  # Transformer训练
│   ├── feature_discovery_from_model.py    # 特征发现
│   ├── strategy_user_style.py         # 用户风格策略
│   └── backtest_engine.py              # 回测引擎
│
├── scripts/                    # 工具脚本
│   ├── backtest_user_style.py      # 策略回测
│   ├── import_to_rag.py            # RAG导入
│   └── prepare_data.py             # 数据准备
│
├── data/                       # 训练数据（git忽略）
│   ├── train.csv
│   ├── val.csv
│   └── test.csv
│
├── models/                     # 训练好的模型
│   └── transformer_raw_features_best.pth
│
├── results/                    # 实验结果
│   ├── backtest_reports/
│   ├── training_logs/
│   └── feature_analysis/
│
├── docs/                       # 文档
│   ├── 项目架构.md
│   ├── API参考.md
│   ├── Tick数据采集完整方案.md
│   ├── 从模型中发现的特征.md
│   └── 真实Tick数据完整分析图.png
│
└── tests/                      # 测试
    ├── test_data_collector.py
    ├── test_model.py
    └── test_strategy.py
```

### 数据流

```
Tiger API → Tick采集器 → 本地存储 → 数据预处理 → Transformer模型
    ↓                      ↓              ↓              ↓
实时行情              按日期分文件      特征工程      交易信号
                                          ↓
                                   可解释指标
                                          ↓
                                    策略回测/实盘
```

### 技术架构

```
┌─────────────────────────────────────────────────┐
│                 Web界面/监控                      │
├─────────────────────────────────────────────────┤
│              策略引擎 (Strategy Engine)           │
│  ┌─────────────┬─────────────┬─────────────┐   │
│  │ Transformer │ User Style  │ Ensemble    │   │
│  │   Model     │  Strategy   │   Model     │   │
│  └─────────────┴─────────────┴─────────────┘   │
├─────────────────────────────────────────────────┤
│           特征工程 (Feature Engineering)          │
│  ┌─────────────┬─────────────┬─────────────┐   │
│  │ 原生特征    │ 注意力分析  │ 自定义指标  │   │
│  └─────────────┴─────────────┴─────────────┘   │
├─────────────────────────────────────────────────┤
│            数据层 (Data Layer)                   │
│  ┌─────────────┬─────────────┬─────────────┐   │
│  │ Tick采集器  │ K线数据     │ 历史数据库  │   │
│  └─────────────┴─────────────┴─────────────┘   │
├─────────────────────────────────────────────────┤
│              Tiger Open API                      │
└─────────────────────────────────────────────────┘
```

---

## 🛠️ 技术栈

### 核心框架

- **深度学习**: PyTorch 2.0+, Transformers
- **数据处理**: Pandas, NumPy, TA-Lib
- **可视化**: Matplotlib, Seaborn, Plotly
- **API**: Tiger Open API, FastAPI
- **数据库**: ChromaDB (向量数据库), SQLite (时序数据)

### 开发工具

- **版本控制**: Git, GitHub
- **项目管理**: GitHub Projects, Issues
- **代码质量**: Black (格式化), Pylint (检查)
- **测试**: Pytest, Coverage
- **文档**: Markdown, Sphinx
- **CI/CD**: GitHub Actions

---

## 📅 项目计划

**月度 / 周计划**（任务项、责任者、计划/实际时间、工作步骤、材料链接、风险与进展）：

- **[项目计划（月度·周计划）](docs/项目计划_月度周计划.md)** — 月度目标、周任务表、实际完成时间与备注
- **[项目状态（STATUS）](docs/STATUS.md)** — 当前状态摘要、当前迭代、近期完成项、风险与快速链接
- **[策略算法与运行效果报告](docs/reports/strategy_reports_index.html)** — 各策略算法说明、运行效果与对比（每日刷新）

---

## 📊 项目状态

> **STATUS 与计划**：[项目状态总览（STATUS）](docs/STATUS.md) | [项目计划（月度/周计划）](docs/项目计划_月度周计划.md)  
> **策略报告**（每日刷新）：[各策略算法说明与运行效果、对比报告](docs/reports/strategy_reports_index.html)

### 已完成 ✅

#### 数据采集（2026-01-20/21）
- [x] Tiger API配置和认证
- [x] 实时Tick数据采集（39,192条）
- [x] 多周期K线数据获取
- [x] 持续采集机制（每60秒）
- [x] 数据质量验证（K线图）

#### 模型开发（2026-01-21）
- [x] 数据预处理和特征工程
- [x] Transformer模型架构设计
- [x] 训练/验证集划分（时间序列）
- [x] 模型训练脚本

#### 分析工具（2026-01-21）
- [x] 特征发现框架
- [x] 注意力权重分析
- [x] 隐藏层表示提取
- [x] 特征重要性计算

#### 策略回测
- [x] 用户风格策略实现
- [x] 回测引擎框架
- [x] 性能指标计算

#### 知识管理
- [x] RAG系统部署
- [x] 核心经验教训记录
- [x] API文档整理

### 进行中 🔄

- [ ] Transformer模型训练（Epoch 1/50）
- [ ] 特征发现分析（等待模型训练完成）
- [ ] Tick数据持续采集（后台运行）

### 待完成 📝

#### 短期（本周）
- [ ] 完成Transformer模型训练
- [ ] 运行特征发现分析
- [ ] 提取自定义可解释指标
- [ ] 与传统指标对比验证
- [ ] 完成回测报告

#### 中期（本月）
- [ ] 积累1个月多样化数据
- [ ] 实现Market Regime识别
- [ ] 多模型集成策略
- [ ] 风险控制系统
- [ ] 实盘小规模测试

#### 长期（3-6月）
- [ ] 多合约交易
- [ ] 自动化交易系统
- [ ] 策略持续优化
- [ ] 性能监控和告警

### 已知问题 ⚠️

1. **数据偏差**: 当前90天数据全部上涨(+92.5%)，存在过拟合风险
   - **解决**: 持续采集+数据增强+Market Regime识别

2. **历史Tick数据有限**: Tiger API只保存6-10小时Tick
   - **解决**: 持续采集器已启动，每天积累14万条

3. **模型标签不平衡**: 买入1.7%，持有96.7%，卖出1.7%
   - **解决**: 调整阈值或使用focal loss

---

## 📚 参考资源

### Tiger Open API

- **官方文档**: https://quant.tigerfintech.com/
- **SDK GitHub**: https://github.com/tigerfintech/openapi-python-sdk
- **行情API**: https://quant.tigerfintech.com/docs/market
- **交易API**: https://quant.tigerfintech.com/docs/trade

### 技术文档

- **Transformer原理**: [Attention Is All You Need](https://arxiv.org/abs/1706.03762)
- **可解释AI**: [SHAP](https://github.com/slundberg/shap)
- **时序预测**: [Time Series Forecasting with Transformers](https://arxiv.org/abs/2001.08317)
- **量化交易**: [Advances in Financial Machine Learning](https://www.wiley.com/en-us/Advances+in+Financial+Machine+Learning-p-9781119482086)

### 内部文档

- [Tick数据采集完整方案](docs/Tick数据采集完整方案.md)
- [从模型中发现的特征](docs/从模型中发现的特征.md)
- [项目架构详解](docs/项目架构.md)
- [API配置指南](docs/API配置指南.md)

### 数据可视化

- [真实Tick数据完整分析图](docs/真实Tick数据完整分析图.png)
- [白银期货完整K线图](docs/白银期货完整K线图_Tiger_API.png)

---

## 👥 团队协作

### 使用RAG系统快速上手

本项目使用RAG（检索增强生成）系统管理知识：

```bash
# 搜索相关知识
curl -X POST http://localhost:8000/api/v1/search \
  -H "Content-Type: application/json" \
  -d '{"query": "如何配置Tiger API", "top_k": 5}'

# 查看所有文档
curl http://localhost:8000/api/v1/documents

# 查看项目统计
curl http://localhost:8000/api/v1/stats
```

**RAG包含的关键信息**：
- ✅ 项目目标和状态
- ✅ 技术架构和方案
- ✅ 经验教训和规则
- ✅ API配置指南
- ✅ 数据资产清单
- ✅ 脚本和工具清单

### Agent协作指南

**新Agent加入流程**：

1. **阅读README** - 理解项目目标和现状
2. **查询RAG** - 搜索相关领域的经验教训
3. **检查TODO** - 了解当前待办任务
4. **运行测试** - 验证环境配置
5. **开始工作** - 选择任务并更新状态

**协作规范**：

```python
# 工作前：从RAG检索相关约束
query_rag("项目约束 文件组织")
query_rag("Tiger API 配置")

# 工作中：记录重要发现
add_to_rag(title="发现的问题", type="lesson_learned", ...)

# 工作后：更新TODO状态
update_todo(id="task-xxx", status="completed")
```

### GitHub项目管理

**Issues标签**：
- `bug` - 代码缺陷
- `feature` - 新功能
- `enhancement` - 功能改进
- `documentation` - 文档更新
- `data` - 数据相关
- `model` - 模型相关
- `strategy` - 策略相关

**分支策略**：
- `main` - 稳定版本
- `develop` - 开发版本
- `feature/*` - 功能分支
- `fix/*` - 修复分支

**Pull Request检查清单**：
- [ ] 代码通过Pylint检查
- [ ] 添加了必要的测试
- [ ] 更新了相关文档
- [ ] 记录到RAG系统
- [ ] 通过所有测试

---

## 📁 项目目录与文档说明

以下说明本仓库各子目录与主要文档的用途，便于新人或 Agent 快速定位。完整版见 [docs/项目目录与文档说明.md](docs/项目目录与文档说明.md)。

### 根目录

| 文件/目录 | 用途 |
|-----------|------|
| **README.md** | 项目主入口：简介、快速开始、架构、计划、状态页链接等。 |
| **docs/PL.md** | 项目 PL（Project Lead）与发布约定、推送说明。 |
| **docs/AGENT_TASKS.md** | Agent 任务清单与待办，供协作与 RAG 使用。 |
| **Makefile** | 常用命令封装（测试、覆盖率、清理等）。 |
| **requirements.txt** | Python 依赖。**pytest.ini** / **.coveragerc**：测试与覆盖率配置。 |

### 子目录概览

| 目录 | 用途 |
|------|------|
| **config/** | **trading.json**：交易后端、标的、tick_size（环境变量优先）；**strategy_config.json**：策略与模型配置。详见 [config/README_trading.md](config/README_trading.md)。 |
| **src/** | **tiger1.py** 主入口（行情、策略、下单、DEMO）；**api_adapter.py** API 适配；**executor/** 订单执行；**strategies/** 各策略与模型；**data_collector/**、**data_processor/** 数据采集与处理；**trading/** 交易后端抽象；**risk/** 风控；**coordinator/** 多 Agent 协作。 |
| **scripts/** | DEMO：`run_moe_demo.py`、`run_20h_demo.sh`；例行：`optimize_algorithm_and_profitability.py`、`generate_strategy_reports.py`、`update_today_yield_for_status.py`；推送 `push_until_success.sh`；监控、数据/训练、测试脚本等。 |
| **tests/** | 单元与集成测试；`real_api` 标记用例 CI 默认排除。 |
| **docs/** | **status.html** 状态页；**DEMO运行状态查询指南.md**；**每日例行_效果数据说明.md**；**reports/** 策略与算法报告；**guides/**、**readme/**、**strategy_designs/** 等。 |
| **shared_rag/** | **best_practices/** 例行工作清单、协作分工、状态页规范等（Agent 必读）；**insights/** 经验复盘；**trading_strategy/** 策略参考。 |
| **archive/**、**examples/**、**models/**、**tools/**、**.github/workflows/** | 历史归档、示例、模型元数据、调试/性能工具、CI 与 Pages 工作流。 |

### 常用入口速查

| 需求 | 入口 |
|------|------|
| 跑 DEMO | `python scripts/run_moe_demo.py [策略] [时长]` 或 `bash scripts/run_20h_demo.sh` |
| 查 DEMO 状态 | [docs/DEMO运行状态查询指南.md](docs/DEMO运行状态查询指南.md)、`logs/demo_20h_*.log` |
| 例行 7 项 | [shared_rag/best_practices/例行工作清单_agent必读.md](shared_rag/best_practices/例行工作清单_agent必读.md) |
| 收益率与报告 | `python scripts/optimize_algorithm_and_profitability.py`、`python scripts/generate_strategy_reports.py` |
| 状态页 | [docs/status.html](docs/status.html)，更新后提交并推送 |
| 交易/标的配置 | [config/trading.json](config/trading.json)、[config/README_trading.md](config/README_trading.md) |
| 测试 | `pytest tests/ -m "not real_api"`、Makefile |

---

## 📝 变更日志

### 2026-01-21

**重大突破**：
- ✅ 成功获取39,192条秒级Tick数据
- ✅ 实现持续采集机制
- ✅ 训练基于原生特征的Transformer模型
- ✅ 创建特征发现分析框架
- ✅ RAG系统完全修复并导入核心知识

**数据资产**：
- 从0 → 43,089条真实市场数据
- 覆盖多个时间周期（秒级到日级）

**技术进展**：
- 从人为指标 → 原生特征学习
- 从黑盒模型 → 可解释特征提取

---

## 📄 许可证

MIT License - 详见 [LICENSE](LICENSE) 文件

---

## 🙏 致谢

- Tiger证券提供的优质API服务
- PyTorch和Transformers社区
- 所有贡献者和支持者

---

## 📞 联系方式

- **项目主页**: https://github.com/yourusername/tigertrade
- **Issues**: https://github.com/yourusername/tigertrade/issues
- **RAG系统**: http://localhost:8000/docs

---

**⚠️ 风险提示**: 
本项目仅供学习和研究使用，不构成任何投资建议。期货等衍生品交易具有高风险，可能导致本金损失。请在充分理解风险的情况下谨慎决策。
