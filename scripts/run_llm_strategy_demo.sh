#!/bin/bash
# 运行LLM多时间尺度策略（DEMO账户）

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

echo "🚀 启动LLM多时间尺度策略（DEMO账户）..."
echo "=" | head -c 70
echo ""

# 运行策略（使用llm模式）
python -m src.tiger1 llm
