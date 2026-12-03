#!/usr/bin/env python3
"""运行流水线中尚待处理的元数据补充阶段。

调用 pcd_pipeline 的 metadata 阶段并传递命令行参数；
已检查的记录不会因运行此脚本而自动重新查询。"""
import sys
from pcd_pipeline import main

if __name__ == "__main__":
    arguments = sys.argv[1:]
    for stage in ['metadata']:
        sys.argv = [sys.argv[0], "--stage", stage, *arguments]
        main()
