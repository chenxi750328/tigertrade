#!/bin/bash
# 当前合约数据获取和模型训练启动脚本

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DATA_DIR="${TRADING_DATA_DIR:-$HOME/trading_data}"
# 合约默认取 config/trading.json（或环境变量 TRADING_SYMBOL）
SYMBOL="${SYMBOL:-$(cd "$REPO_ROOT" && python3 -c 'import sys; sys.path.insert(0, "src"); from config import TradingConfig; print(TradingConfig.SYMBOL_SHORT)')}"

set -e

echo "================================================================================"
echo "🚀 启动${SYMBOL}数据获取和模型训练"
echo "================================================================================"
echo ""
echo "标的: ${SYMBOL} (白银期货)"
echo "任务: 数据采集 → 7个模型训练 → 测试评估"
echo ""
echo "================================================================================"

cd "$REPO_ROOT"

# 开始执行
START_TIME=$(date +%s)

echo ""
echo "开始执行..."
echo ""

# 运行完整流程
python3 src/download_and_train.py \
    --symbol ${SYMBOL} \
    --days 60 \
    --min-records 20000 \
    --max-records 50000

EXIT_CODE=$?

# 计算耗时
END_TIME=$(date +%s)
ELAPSED=$((END_TIME - START_TIME))
HOURS=$((ELAPSED / 3600))
MINUTES=$(((ELAPSED % 3600) / 60))
SECONDS=$((ELAPSED % 60))

echo ""
echo "================================================================================"
if [ $EXIT_CODE -eq 0 ]; then
    echo "✅ ${SYMBOL}训练完成！"
    echo "================================================================================"
    echo ""
    echo "总耗时: ${HOURS}小时 ${MINUTES}分钟 ${SECONDS}秒"
    echo ""
    echo "结果位置:"
    echo "  - 输出目录: $DATA_DIR/${SYMBOL}_dataset/"
    echo "  - 最终报告: $DATA_DIR/${SYMBOL}_dataset/final_report.txt"
    echo "  - 详细结果: $DATA_DIR/${SYMBOL}_dataset/all_results.json"
    echo ""
    echo "查看报告:"
    echo "  cat $DATA_DIR/${SYMBOL}_dataset/final_report.txt"
else
    echo "❌ 执行出错！退出码: $EXIT_CODE"
fi
echo "================================================================================"

exit $EXIT_CODE
