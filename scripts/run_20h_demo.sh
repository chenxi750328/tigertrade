#!/bin/bash
# 运行20小时DEMO交易策略

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"
export TIGERTRADE_ROOT="$REPO_ROOT"
# 与 unittest 段一致，可用 PYTHON=/path/to/python3 覆盖（勿提交本机绝对路径）
PYTHON="${PYTHON:-python3}"

echo "=========================================="
echo "启动20小时DEMO交易策略"
echo "=========================================="

# 确保 DEMO 可真实下单（sandbox 模式不检查，但 production 路径会用到）
export ALLOW_REAL_TRADING=1

# 1. 先运行核心测试确保没问题
echo -e "\n[1/3] 运行核心测试..."
"$PYTHON" -m unittest tests.test_feature_risk_management tests.test_feature_order_execution.TestFeatureOrderExecutionWithMock -q || {
    echo "❌ 核心测试失败，请先修复测试错误"
    exit 1
}
echo "✅ 核心测试通过"

# 2. 检查API配置与 account
echo -e "\n[2/3] 检查DEMO账户配置..."
if [ ! -f "./openapicfg_dem/tiger_openapi_config.properties" ]; then
    echo "❌ DEMO账户配置文件不存在"
    exit 1
fi
echo "✅ 配置文件存在"
"$PYTHON" -c "
from tigeropen.tiger_open_config import TigerOpenClientConfig
cfg = TigerOpenClientConfig(props_path='./openapicfg_dem')
acc = getattr(cfg, 'account', None)
if not acc:
    print('❌ openapicfg_dem 中 account 未配置，下单会报 1010')
    exit(1)
print('✅ account 已配置')
" || { echo "❌ account 校验失败"; exit 1; }

# 2.5 预检期货行情权限（无权限会导致 tiger1 启动即退出、今日成交长期为 0）
# 可用 SKIP_QUOTE_CHECK=1 跳过（权限已知可用但 API 临时拒绝时使用）
if [ "${SKIP_QUOTE_CHECK:-0}" = "1" ]; then
    echo -e "\n[2.5/3] ⚠️ SKIP_QUOTE_CHECK=1，跳过期货行情权限预检（请确认权限已开通）"
else
    echo -e "\n[2.5/3] 预检期货行情权限..."
    "$PYTHON" -c "
import os, sys
root = os.environ.get('TIGERTRADE_ROOT', '')
if root:
    sys.path.insert(0, root)
from tigeropen.tiger_open_config import TigerOpenClientConfig
from tigeropen.quote.quote_client import QuoteClient
from src import tiger1 as t1

cfg = TigerOpenClientConfig(props_path='./openapicfg_dem')
qc = QuoteClient(cfg)
sym = t1._to_api_identifier(t1.FUTURE_SYMBOL)
qc.get_future_brief([sym])
print('✅ 期货行情权限可用')
" || {
        echo '❌ 期货行情权限不可用（permission denied）'
        echo '   说明：清仓成功只能证明交易接口可用；MOE 运行还需要期货行情权限。'
        echo '   处理：在 Tiger 后台给当前 API 用户/设备开通 Futures quote 权限后重试。'
        echo '   或：SKIP_QUOTE_CHECK=1 bash scripts/run_20h_demo.sh 跳过此检查。'
        exit 1
    }
fi

# 3. 启动20小时运行
echo -e "\n[3/3] 启动20小时交易策略..."

# 防重复：若已有 DEMO 在跑则跳过，避免多实例（多实例会共享账户但各自 current_position 独立→超限如52手）
EXISTING=$(pgrep -f "run_moe_demo.py" | head -1)
[ -z "$EXISTING" ] && EXISTING=$(pgrep -f "tiger1.py.*moe" | head -1)
if [ -n "$EXISTING" ]; then
  echo "⚠️ DEMO 已在运行（PID=$EXISTING），跳过本次启动。若要重启请先: pkill -f run_moe_demo; pkill -f 'tiger1.py.*moe'"
  exit 0
fi

echo "=========================================="
echo "开始时间: $(date)"
echo "预计结束时间: $(date -d '+20 hours')"
echo "=========================================="

# 后台运行，输出到日志文件（路径只算一次，避免秒级漂移导致「提示的文件名和实际不一致」）
mkdir -p logs
DEMO_LOG="logs/demo_20h_$(date +%Y%m%d_%H%M%S).log"
# 策略默认用重训并验证过「输入敏感」的 moe_sil2612；旧 moe_transformer 权重恒定输出会被置信度阈值拦死
DEMO_STRATEGY="${DEMO_STRATEGY:-moe_sil2612}"
nohup "$PYTHON" scripts/run_moe_demo.py "$DEMO_STRATEGY" 20 > "$DEMO_LOG" 2>&1 &
DEMO_PID=$!

echo "✅ DEMO策略已启动（PID: $DEMO_PID）"
echo "📝 日志文件: $DEMO_LOG"
echo ""
echo "监控命令:"
echo "  tail -f logs/demo_20h_*.log"
echo "  或"
echo "  ps aux | grep run_moe_demo"
echo ""
echo "停止命令:"
echo "  kill $DEMO_PID"
echo ""
echo "异常订单检查（跑完后或定期执行）:"
echo "  bash scripts/run_anomaly_order_check.sh"
echo "  或由 cron 每 30 分钟执行（见 cron_routine_monitor.sh），或查看 logs/routine_monitor.log（cron_routine_monitor 每半点会跑一次）"
