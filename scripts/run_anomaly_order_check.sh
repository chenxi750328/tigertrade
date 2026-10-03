#!/bin/bash
# 异常订单检查：扫描最新 DEMO 日志，发现「无止损止盈、超仓、风控报错」等问题。
# 用法:
#   手动: bash scripts/run_anomaly_order_check.sh
#   20h 跑完后: 执行本脚本或由 run_moe_demo.py 退出时自动执行
#   cron 定期（如每 30 分钟）: 0,30 * * * * cd /home/cx/tigertrade && bash scripts/run_anomaly_order_check.sh >> logs/anomaly_order_check.log 2>&1

set -e
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"
mkdir -p logs
LOG="logs/anomaly_order_check.log"

echo "----------------------------------------"
echo "[$(date '+%Y-%m-%d %H:%M:%S')] 异常订单检查"
echo "----------------------------------------"
# 1. 超买检测（1h 内 BUY success > 20 → exit 1，只检最近 24h）
OVERBUY_RET=0
python scripts/analyze_order_log_for_overbuy.py || OVERBUY_RET=$?
# 2. DEMO 日志分析
LOG_RET=0
python scripts/analyze_demo_log.py || LOG_RET=$?
RET=$(( OVERBUY_RET | LOG_RET ))
echo "[$(date '+%Y-%m-%d %H:%M:%S')] 退出码: $RET"
if [ $RET -ne 0 ]; then
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] ⚠️ 发现问题，请查看上方输出" >> "$LOG"
fi
exit $RET
