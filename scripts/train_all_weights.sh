#!/bin/bash
# 逐个训练 strategy_config.json 里的全部权重：每个模型单独进程，GPU 失败自动改 CPU 重训。
# 用法：bash scripts/train_all_weights.sh <1分钟OHLCV或特征表.csv> [额外参数，如 --gpu-until 03:00 --epochs 20]
set -u
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-python3}"
DATA="${1:?用法: bash scripts/train_all_weights.sh <data.csv> [额外参数]}"
shift
MODELS="${MODELS:-moe,lstm,gru,transformer,enhanced}"
cd "$REPO_ROOT"

# 原始 OHLCV 先转一次特征表，避免每个模型重复转换
if ! head -1 "$DATA" | grep -q price_current; then
    TABLE="${TRADING_DATA_DIR:-$HOME/trading_data}/training_data_multitimeframe_$(date +%Y%m%d_%H%M%S).csv"
    "$PYTHON" scripts/build_training_table.py --input "$DATA" --output "$TABLE" || exit 1
    DATA="$TABLE"
fi

FAILED=()
for m in ${MODELS//,/ }; do
    echo "===== $(date '+%F %T') 训练 $m ====="
    if ! "$PYTHON" scripts/train_multiple_models_comparison.py --data "$DATA" --models "$m" "$@"; then
        echo "⚠️ $m 训练失败，改用 CPU 重试"
        "$PYTHON" scripts/train_multiple_models_comparison.py --data "$DATA" --models "$m" "$@" --device cpu || FAILED+=("$m")
    fi
done
echo "===== $(date '+%F %T') 完成；失败: ${FAILED[*]:-无} ====="
[ ${#FAILED[@]} -eq 0 ]
