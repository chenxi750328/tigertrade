#!/bin/bash
# 清晰的测试运行脚本，输出简洁可见

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

# 运行清晰的测试脚本
python run_test_clean.py
