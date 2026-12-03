#!/usr/bin/env python3
"""一次性迁移旧版筛选数据库至合并结构。

读取 data/raw/pcd.sqlite，先将其备份到系统废纸篓，再合并元数据及筛选记录、
删除旧表并校验完整性。仅适用于旧数据库；当前数据库不可重复执行。"""
from pathlib import Path
import sqlite3

path = Path(__file__).resolve().parents[2] / 'data/raw/pcd.sqlite'
backup = Path.home() / '.Trash/pcd-before-table-consolidation.sqlite'
if backup.exists():
    raise SystemExit(f'Backup already exists: {backup}; refusing to overwrite')
with sqlite3.connect(path) as db, sqlite3.connect(backup) as b:
    db.backup(b)
    db.execute('PRAGMA foreign_keys=ON')
    old_count = db.execute('SELECT count(*) FROM articles').fetchone()[0]
    old_included = {r[0] for r in db.execute('SELECT pmid FROM included_articles')}
    for table in ('included_articles','included_before_language_filter','included_before_qwen_review','included_before_publication_type_filter'):
        n = db.execute(f'''SELECT count(*) FROM {table} x JOIN articles a USING(pmid)
                           WHERE x.title IS NOT a.title OR x.abstract IS NOT a.abstract''').fetchone()[0]
        if n: raise RuntimeError(f'{table} has {n} records differing from the main article table')
    with db:
        for col,typ in [('pmcid','TEXT'),('publication_year','TEXT'),('doi','TEXT'),('oa_status','TEXT'),('publication_types','TEXT'),('study_types','TEXT'),('metadata_source','TEXT'),('metadata_checked_at','TEXT'),('languages','TEXT'),('language_checked_at','TEXT'),('after_initial_review','INTEGER'),('after_language_filter','INTEGER'),('after_qwen_review','INTEGER'),('is_included','INTEGER')]:
            db.execute(f'ALTER TABLE articles ADD COLUMN {col} {typ}')
        db.execute('''UPDATE articles SET (pmcid,publication_year,doi,oa_status,publication_types,metadata_source,metadata_checked_at)=
            (SELECT pmcid,publication_year,doi,oa_status,publication_types,source,checked_at FROM publication_metadata m WHERE m.pmid=articles.pmid)''')
        db.execute('''UPDATE articles SET (languages,language_checked_at)=
            (SELECT languages,checked_at_utc FROM pubmed_language l WHERE l.pmid=articles.pmid)''')
        db.execute('UPDATE articles SET study_types=(SELECT types FROM study_classification s WHERE s.pmid=articles.pmid)')
        db.execute('''UPDATE articles SET
            after_initial_review=EXISTS(SELECT 1 FROM included_before_language_filter x WHERE x.pmid=articles.pmid),
            after_language_filter=EXISTS(SELECT 1 FROM included_before_qwen_review x WHERE x.pmid=articles.pmid),
            after_qwen_review=EXISTS(SELECT 1 FROM included_before_publication_type_filter x WHERE x.pmid=articles.pmid),
            is_included=EXISTS(SELECT 1 FROM included_articles x WHERE x.pmid=articles.pmid)''')
        db.execute('''CREATE TABLE screening_results (pmid TEXT NOT NULL, stage TEXT NOT NULL, decision TEXT,
            model TEXT, response_json TEXT, screened_at TEXT, details TEXT,
            PRIMARY KEY(pmid,stage), FOREIGN KEY(pmid) REFERENCES articles(pmid))''')
        db.execute("INSERT INTO screening_results (pmid,stage,decision,model,response_json,screened_at) SELECT pmid,'initial',decision,model,response_json,screened_at FROM screening_initial")
        db.execute("INSERT INTO screening_results (pmid,stage,decision,model,response_json,screened_at) SELECT pmid,'uncertain_review',decision,model,response_json,screened_at FROM screening_rescreen")
        db.execute("INSERT INTO screening_results (pmid,stage,decision,model,response_json,screened_at) SELECT pmid,'english_review',decision,model,response_json,screened_at FROM screening_qwen_english")
        db.execute("INSERT INTO screening_results (pmid,stage,decision,model,response_json,screened_at,details) SELECT pmid,'study_classification',NULL,model,response_json,classified_at,types FROM study_classification")
        db.execute("INSERT INTO screening_results (pmid,stage,decision,details) SELECT pmid,'publication_type_filter','exclude',reason FROM excluded_publication_types")
        expected = db.execute('SELECT count(*) FROM screening_initial').fetchone()[0] + db.execute('SELECT count(*) FROM screening_rescreen').fetchone()[0] + db.execute('SELECT count(*) FROM screening_qwen_english').fetchone()[0] + db.execute('SELECT count(*) FROM study_classification').fetchone()[0] + db.execute('SELECT count(*) FROM excluded_publication_types').fetchone()[0]
        assert db.execute('SELECT count(*) FROM screening_results').fetchone()[0] == expected
        db.execute('DROP VIEW initial_uncertain_articles')
        for table in ('included_articles','included_before_language_filter','included_before_qwen_review','included_before_publication_type_filter','pubmed_language','screening_initial','screening_qwen_english','screening_rescreen','publication_metadata','study_classification','excluded_publication_types'):
            db.execute(f'DROP TABLE {table}')
        db.execute('CREATE VIEW included_articles AS SELECT pmid,title,abstract,pmcid,publication_year,doi,oa_status,publication_types,study_types FROM articles WHERE is_included=1')
        assert old_included == {r[0] for r in db.execute('SELECT pmid FROM included_articles')}
        assert db.execute('SELECT count(*) FROM articles').fetchone()[0] == old_count
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    print('articles:',old_count,'included:',len(old_included),'screening results:',expected)
    print('backup:',backup)
