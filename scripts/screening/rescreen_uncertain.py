#!/usr/bin/env python3
"""复筛初筛结果为不确定的文献。

调用 pcd_pipeline 的 uncertain_review 阶段并传递命令行参数，
将模型判断和筛选状态写入数据库。"""
import sys
from pcd_pipeline import main

if __name__ == "__main__":
    arguments = sys.argv[1:]
    for stage in ['uncertain_review']:
        sys.argv = [sys.argv[0], "--stage", stage, *arguments]
        main()
