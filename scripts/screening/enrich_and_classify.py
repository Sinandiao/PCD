#!/usr/bin/env python3
"""运行元数据补充和研究类型分类两个流水线阶段。

依次调用 pcd_pipeline 的 metadata 和 study_classification 阶段，
命令行参数传给这两个阶段；结果写入项目数据库。"""
import sys
from pcd_pipeline import main

if __name__ == "__main__":
    arguments = sys.argv[1:]
    for stage in ['metadata', 'study_classification']:
        sys.argv = [sys.argv[0], "--stage", stage, *arguments]
        main()
