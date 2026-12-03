#!/usr/bin/env python3
"""将纳入文献视图迁移为与主表同步的实体表。

操作指定的 SQLite 数据库（默认 data/raw/pcd.sqlite），创建同步触发器，
并核对迁移前后的纳入记录数；供数据库结构迁移使用。"""
import argparse
from pathlib import Path
import sqlite3

COLUMNS = 'pmid,title,abstract,pmcid,publication_year,doi,oa_status,publication_types,study_types'

def migrate(db):
    kind = db.execute("SELECT type FROM sqlite_master WHERE name='included_articles'").fetchone()
    if kind is None or kind[0] != 'view':
        raise RuntimeError('Expected included_articles view; migration has already run or schema differs')
    before = db.execute('SELECT count(*) FROM included_articles').fetchone()[0]
    with db:
        db.execute('DROP VIEW included_articles')
        db.execute('''CREATE TABLE included_articles (pmid TEXT PRIMARY KEY, title TEXT, abstract TEXT,
            pmcid TEXT, publication_year TEXT, doi TEXT, oa_status TEXT, publication_types TEXT, study_types TEXT,
            FOREIGN KEY(pmid) REFERENCES articles(pmid))''')
        db.execute(f'INSERT INTO included_articles ({COLUMNS}) SELECT {COLUMNS} FROM articles WHERE is_included=1')
        for action in ('INSERT', 'UPDATE'):
            old_delete = 'DELETE FROM included_articles WHERE pmid=OLD.pmid;' if action == 'UPDATE' else ''
            db.execute(f'''CREATE TRIGGER sync_included_after_{action.lower()} AFTER {action} ON articles BEGIN
                {old_delete}
                DELETE FROM included_articles WHERE pmid=NEW.pmid;
                INSERT INTO included_articles ({COLUMNS}) SELECT {COLUMNS} FROM articles
                    WHERE pmid=NEW.pmid AND is_included=1;
            END''')
        db.execute('''CREATE TRIGGER sync_included_after_delete AFTER DELETE ON articles BEGIN
            DELETE FROM included_articles WHERE pmid=OLD.pmid;
        END''')
        if db.execute('SELECT count(*) FROM included_articles').fetchone()[0] != before:
            raise RuntimeError('Cohort count mismatch')
        if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise RuntimeError('Integrity check failed')

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=Path(__file__).resolve().parents[2]/'data/raw/pcd.sqlite')
    args = parser.parse_args()
    if not args.db.is_file(): parser.error('database does not exist')
    with sqlite3.connect(args.db) as conn:
        migrate(conn)
        print('included:', conn.execute('SELECT count(*) FROM included_articles').fetchone()[0])
