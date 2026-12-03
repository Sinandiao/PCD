#!/usr/bin/env python3
"""对文献执行 PCD 主题初筛。

调用 pcd_pipeline 的 initial 阶段并传递命令行参数，
将模型判断和初筛状态写入数据库。"""
import sys
from pcd_pipeline import main

if __name__ == "__main__":
    arguments = sys.argv[1:]
    for stage in ['initial']:
        sys.argv = [sys.argv[0], "--stage", stage, *arguments]
        main()
