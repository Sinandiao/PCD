#!/usr/bin/env python3
"""下载纳入文献的 PMC 开放获取 XML 全文。

借助本机 PMC Article Dataset skill 查找文件，校验 XML 和可用的 MD5，
保存至 data/fulltext/pmc_xml，并在数据库记录状态、许可和来源。"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sqlite3
import sys
import time
from urllib.parse import parse_qs, urlparse
import xml.etree.ElementTree as ET
import requests

ROOT = Path(__file__).resolve().parents[2]
SKILL = Path('/Users/sinan/.codex/plugins/cache/openai-curated-remote/life-sciences-literature/0.1.5/skills/ncbi-pmc-skill/scripts/ncbi_pmc.py')


def load_skill():
    spec = importlib.util.spec_from_file_location('ncbi_pmc_skill', SKILL)
    if spec is None or spec.loader is None: raise RuntimeError('PMC skill unavailable')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=ROOT/'data/raw/pcd.sqlite')
    parser.add_argument('--workers', type=int, default=8)
    parser.add_argument('--limit', type=int)
    args = parser.parse_args()
    if not args.db.is_file() or args.workers < 1 or (args.limit is not None and args.limit < 1): parser.error('Invalid db, workers or limit')
    module = load_skill()
    directory = ROOT/'data/fulltext/pmc_xml'; directory.mkdir(parents=True, exist_ok=True)
    def download(record):
        pmid, pmcid = record
        for attempt in range(4):
            try:
                result = module.execute({'params': {'id': pmcid or pmid}, 'max_items': 100, 'timeout_sec': 45})
                if not result.get('ok'):
                    raise RuntimeError(result.get('error',{}).get('message','PMC lookup failed'))
                options = [r for r in result.get('records',[]) if r.get('is_pmc_openaccess') is True and r.get('xml_url') and (not r.get('pmid') or str(r['pmid']) == pmid)]
                if not options:
                    return pmid, None, 'unavailable', None, None, None, 'No reusable open-access XML in PMC dataset'
                entry = max(options, key=lambda r: int(r.get('version') or 0))
                resolved = entry.get('pmcid')
                if not re.fullmatch(r'PMC[0-9]+', str(resolved or '')): raise ValueError('Invalid PMCID in PMC metadata')
                url = entry['xml_url']; parsed = urlparse(url)
                if parsed.scheme != 'https' or parsed.hostname != 'pmc-oa-opendata.s3.amazonaws.com': raise ValueError('Unexpected full-text host')
                response = requests.get(url, timeout=90, allow_redirects=False); response.raise_for_status()
                expected = parse_qs(parsed.query).get('md5', [None])[0]
                if expected and hashlib.md5(response.content).hexdigest() != expected: raise ValueError('Content checksum mismatch')
                root = ET.fromstring(response.content)
                if root.tag.rsplit('}', 1)[-1] != 'article' or root.find('.//body') is None: raise ValueError('Response is not an article with body text')
                target = directory/(resolved+'.xml'); tmp = target.with_suffix('.xml.tmp')
                tmp.write_bytes(response.content); tmp.replace(target)
                return pmid, target.relative_to(ROOT).as_posix(), 'downloaded', resolved, entry.get('license_code'), url, None
            except (requests.RequestException, ValueError, RuntimeError, ET.ParseError, OSError) as exc:
                if attempt == 3: return pmid, None, 'error', None, None, None, f'{type(exc).__name__}: {exc}'[:300]
                time.sleep(2 ** attempt)

    with sqlite3.connect(args.db) as db:
        for table in ('articles', 'included_articles'):
            cols = {r[1] for r in db.execute(f'pragma table_info({table})')}
            for col in ('fulltext_path', 'fulltext_status', 'fulltext_license', 'fulltext_source', 'fulltext_checked_at', 'fulltext_error'):
                if col not in cols: db.execute(f'ALTER TABLE {table} ADD COLUMN {col} TEXT')
        # Keep the materialized included table synchronized for all article updates.
        article_columns = {r[1] for r in db.execute('PRAGMA table_info(articles)')}
        included_columns = [r[1] for r in db.execute('PRAGMA table_info(included_articles)')]
        if not set(included_columns) <= article_columns: raise RuntimeError('Included table has unexpected columns')
        cols = ','.join(chr(34) + x + chr(34) for x in included_columns)
        with db:
            db.execute('DROP TRIGGER IF EXISTS sync_included_after_insert')
            db.execute('DROP TRIGGER IF EXISTS sync_included_after_update')
            for op in ('INSERT','UPDATE'):
                old = 'DELETE FROM included_articles WHERE pmid=OLD.pmid;' if op == 'UPDATE' else ''
                db.execute(f'''CREATE TRIGGER sync_included_after_{op.lower()} AFTER {op} ON articles BEGIN
                    {old} DELETE FROM included_articles WHERE pmid=NEW.pmid;
                    INSERT INTO included_articles ({cols}) SELECT {cols} FROM articles WHERE pmid=NEW.pmid AND is_included=1;
                END''')
        records = db.execute("""SELECT pmid,pmcid FROM articles WHERE is_included=1
            AND (pmcid IS NOT NULL OR oa_status='open')
            AND (fulltext_status IS NULL OR fulltext_status='error') ORDER BY pmid""").fetchall()
        if args.limit is not None: records = records[:args.limit]
        # PMID-only lookups use NCBI ESearch, so run them serially and infrequently.
        without = [r for r in records if not r[1]]; with_pmc = [r for r in records if r[1]]
        print('PMC candidates:',len(with_pmc),'PMID-only candidates:',len(without),flush=True)
        def save(result):
            pmid,path,status,pmcid,license_code,url,error=result
            with db:
                db.execute('''UPDATE articles SET fulltext_path=?,fulltext_status=?,fulltext_license=?,fulltext_source=?,
                    fulltext_checked_at=?,fulltext_error=?,pmcid=COALESCE(?,pmcid) WHERE pmid=?''',
                    (path,status,license_code,url,datetime.now(timezone.utc).isoformat(),error,pmcid,pmid))
        for row in without:
            save(download(row)); time.sleep(.4)
        with ThreadPoolExecutor(max_workers=args.workers) as executor:
            futures = [executor.submit(download, row) for row in with_pmc]
            for index, future in enumerate(as_completed(futures), 1):
                save(future.result())
                if index % 50 == 0 or index == len(futures): print(f'Checked {index}/{len(futures)}',flush=True)
        print('Done:', db.execute('SELECT fulltext_status,count(*) FROM included_articles GROUP BY fulltext_status').fetchall(), flush=True)

if __name__ == '__main__':
    try: main()
    except (RuntimeError, sqlite3.Error, OSError) as exc:
        print(f'Error: {exc}', file=sys.stderr); sys.exit(1)
