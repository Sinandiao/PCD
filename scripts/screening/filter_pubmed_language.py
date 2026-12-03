#!/usr/bin/env python3
"""按 PubMed 语言元数据筛选文献。

调用 pcd_pipeline 的 language 阶段并传递命令行参数，
更新数据库中的语言信息和筛选状态。"""
import sys
from pcd_pipeline import main

if __name__ == "__main__":
    arguments = sys.argv[1:]
    for stage in ['language']:
        sys.argv = [sys.argv[0], "--stage", stage, *arguments]
        main()
