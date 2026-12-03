数据来源：data/raw/pcd.sqlite 的 included_articles 表。导出保留所有原始字段；study_types 为 JSON 多标签，一篇文献会出现在每个对应类别的表中，因此各表行数之和大于去重文献总数。CSV 使用 UTF-8 BOM，方便 Excel 打开。修改 CSV 不会自动写回数据库。

去重文献总数：2902
各类型记录数：
animal_study: 216
case_control: 1
case_report: 829
case_series: 401
cell_study: 358
clinical_guideline: 19
clinical_trial: 1
cohort_study: 712
other: 236
review: 590
validation_study: 3
