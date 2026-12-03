"""验证 PCD 筛选流水线和纳入文献表迁移。

使用临时 SQLite 数据库与模拟响应检查筛选状态及同步行为。"""
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts' / 'screening'))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts' / 'database'))
import pcd_pipeline as p
import materialize_included as migration

class PipelineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = sqlite3.connect(Path(self.tmp.name) / 'test.sqlite')
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''CREATE TABLE articles(pmid TEXT PRIMARY KEY, title TEXT, abstract TEXT, publication_date TEXT,
          pmcid TEXT, publication_year TEXT, doi TEXT, oa_status TEXT, publication_types TEXT, study_types TEXT,
          metadata_source TEXT, metadata_checked_at TEXT, languages TEXT, language_checked_at TEXT,
          after_initial_review INTEGER, after_language_filter INTEGER, after_qwen_review INTEGER, is_included INTEGER);
          CREATE TABLE screening_results(pmid TEXT,stage TEXT,decision TEXT,model TEXT,response_json TEXT,screened_at TEXT,details TEXT,PRIMARY KEY(pmid,stage));
          CREATE VIEW included_articles AS SELECT pmid FROM articles WHERE is_included=1;''')
        self.db.executemany('INSERT INTO articles(pmid,title,publication_date) VALUES (?,?,?)', [(str(i), f'title {i}', '2024-01') for i in range(1,6)])
        self.db.commit()
    def tearDown(self):
        self.db.close(); self.tmp.cleanup()
    def test_incremental_and_resume(self):
        def initial(row, prompt):
            return ({'1':'include','2':'uncertain','3':'exclude','4':'include','5':'include'}[row['pmid']], {'source':'test'})
        def language(ids):
            return {i: {'languages':['fre'] if i=='4' else ['eng'], 'types':['Comment'] if i=='5' else ['Journal Article'], 'pmcid':None, 'doi':None} for i in ids}
        def qwen(row, instruction, design=False):
            return (['case_report'] if design else 'include', {'source':'test'})
        with patch.object(p, 'systemone', side_effect=initial), patch.object(p, 'pubmed_records', side_effect=language), patch.object(p, 'europe_metadata', return_value={}), patch.object(p, 'qwen', side_effect=qwen):
            for stage in p.STAGES: p.run_stage(self.db, stage, 2, None)
            count = self.db.execute('SELECT count(*) FROM screening_results').fetchone()[0]
            for stage in p.STAGES: p.run_stage(self.db, stage, 2, None)
            self.assertEqual(count, self.db.execute('SELECT count(*) FROM screening_results').fetchone()[0])
        self.assertEqual([r[0] for r in self.db.execute('SELECT pmid FROM included_articles ORDER BY pmid')], ['1','2'])
        self.assertEqual(tuple(self.db.execute("SELECT languages,after_language_filter FROM articles WHERE pmid='4'").fetchone()), ('fre', 0))
        self.assertEqual(tuple(self.db.execute("SELECT languages,after_language_filter FROM articles WHERE pmid='1'").fetchone()), ('eng', 1))
        self.assertEqual(self.db.execute("SELECT decision FROM screening_results WHERE pmid='5' AND stage='publication_type_filter'").fetchone()[0], 'exclude')
        self.assertEqual(json.loads(self.db.execute("SELECT study_types FROM articles WHERE pmid='1'").fetchone()[0]), ['case_report'])
    def test_materialization_tracks_master(self):
        self.db.execute('DROP VIEW included_articles')
        self.db.execute('CREATE VIEW included_articles AS SELECT pmid,title,abstract,pmcid,publication_year,doi,oa_status,publication_types,study_types FROM articles WHERE is_included=1')
        self.db.execute("UPDATE articles SET is_included=1 WHERE pmid='1'")
        self.db.commit()
        migration.migrate(self.db)
        self.assertEqual(self.db.execute("SELECT type FROM sqlite_master WHERE name='included_articles'").fetchone()[0], 'table')
        self.db.execute("UPDATE articles SET title='changed', is_included=1 WHERE pmid='2'")
        self.assertEqual(self.db.execute("SELECT title FROM included_articles WHERE pmid='2'").fetchone()[0], 'changed')
        self.db.execute("UPDATE articles SET is_included=0 WHERE pmid='1'")
        self.assertIsNone(self.db.execute("SELECT pmid FROM included_articles WHERE pmid='1'").fetchone())

    def test_failure_preserves_completed_and_resume(self):
        def initial(row, prompt):
            if row['pmid']=='1': raise RuntimeError('simulated')
            return ('include', {})
        with patch.object(p, 'systemone', side_effect=initial):
            with self.assertRaises(RuntimeError): p.run_stage(self.db, 'initial', 2, None)
        self.assertEqual(self.db.execute('SELECT count(*) FROM screening_results').fetchone()[0], 4)
        with patch.object(p, 'systemone', return_value=('include', {})) as mock:
            p.run_stage(self.db, 'initial', 2, None)
            self.assertEqual(mock.call_count, 1)

if __name__ == '__main__': unittest.main()
