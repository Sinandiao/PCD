# PCD 文献项目

本项目用于原发性纤毛运动障碍（PCD）文献的检索、筛选、全文收集和整理。详细运行方法和历史记录见 [筛选流程](doc/pcd_screening_process.md)。

- `scripts/retrieval/`：PubMed 检索。
- `scripts/screening/`：筛选、语言过滤、元数据补充及研究类型分类。
- `scripts/fulltext/`：全文下载、转换和图片表格恢复。
- `scripts/database/`：数据库结构迁移。
- `tests/`：自动化测试；从项目根目录运行 `python3 -m unittest discover -s tests -v`。
- `data/raw/pcd.sqlite`：项目 SQLite 数据库；`data/fulltext/` 为原始全文，`data/processed/` 为转换和 OCR 结果。
- `outputs/`：研究类型导出、全文副本、`cache/` 缓存和 `logs/` 日志。
- `doc/`、`note/`：检索式、筛选流程、实验记录及人工核查待办。
- `configs/`、`src/`：预留目录。

脚本及数据库记录使用项目相对路径；数据库中的文件路径以项目根目录为基准。根目录 `.env` 可能含有密钥，请妥善保管。分类导出是副本，不会自动写回数据库。
