#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
运行全面测试的脚本
"""

import sys
import os

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 添加tigertrade目录到路径
sys.path.insert(0, _REPO_ROOT)

# 导入测试类
from comprehensive_coverage_test import run_comprehensive_tests

if __name__ == '__main__':
    run_comprehensive_tests()