# case_series 患者数据分类

分类提示词见 `doc/case_series_patient_data_prompt.md`。该任务仅检查 `data/processed/fulltext_md/study_types/case_series` 中当前可读取的 `.md` 文件（包括链接），不修改原文、数据库或已有研究类型。一次向 Qwen 提交一篇完整 Markdown 文本；图片本身和未纳入 Markdown 的补充材料不会随请求发送。模型判定需要人工复核，尤其是图片表格、缺失材料及转换质量不佳的文章。

从项目根目录运行：

```bash
uv sync
uv run python scripts/screening/classify_case_series_fulltext.py --dry-run
uv run python scripts/screening/classify_case_series_fulltext.py --limit 3
uv run python scripts/screening/classify_case_series_fulltext.py
```

`--dry-run` 只列出待处理文件，不调用模型；`--limit 3` 最多处理 3 篇待处理文章，适合检查提示词和结果。正式运行前，请确认 `.env` 配置 `QWEN_API_KEY` 与 `QWEN_BASE_URL`。运行会发送文章全文到所配置的模型服务，并可能产生费用。

结果写到 `outputs/case_series_patient_data/`：`results.csv` 只包含 PMID、分类和判断理由；`results.jsonl` 保留每次运行记录和原始模型响应以便追溯。类别 D 是模型建议，程序不会自动排除文献。

重跑默认跳过正文、提示词和模型均未改变的成功记录；本次仅删除证据输出的提示词调整兼容原有结果，不会重跑已完成的文章。本次仅删除引文输出的提示词调整兼容已有三条结果，不会重复调用。失败、正文或提示词变化的记录会重新处理。JSONL 会追加保留历史；CSV 仅展示与当前正文和提示词匹配的成功记录。若文件缺失、接口超限、正文超出模型上下文或输出格式错误，相应记录不会被标为成功；查看 JSONL 后可重试。分类使用完整文本，脚本不会自行截断，也不会读取图像或下载额外材料。
