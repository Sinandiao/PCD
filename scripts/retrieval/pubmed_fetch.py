#!/usr/bin/env python3
"""按检索式从 PubMed 增量获取文献记录并写入 SQLite。

默认读取 doc/pcd_pubmed_query.txt，按日期分段发现 PMID，
并行获取新记录的题名、摘要和发表日期；也提供供流水线复用的客户端。"""
import argparse
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import logging
import os
from datetime import date, timedelta, datetime
from pathlib import Path
import sqlite3
import time
import threading
import xml.etree.ElementTree as ET

import requests
from dotenv import load_dotenv

BASE = 'https://eutils.ncbi.nlm.nih.gov/entrez/eutils/'
QUERY = '"Nature Communications"[Journal] AND "Journal Article"[pt:noexp]'
LIMIT = 9000
BATCH = 1000


class Client:
    def __init__(self, email, key):
        self.local = threading.local()
        self.rate_lock = threading.Lock()
        self.common = {'db': 'pubmed', 'tool': 'peerreview_pubmed_fetch'}
        if email:
            self.common['email'] = email
        if key:
            self.common['api_key'] = key
        self.last = 0.0
        self.delay = 0.15 if key else 0.4

    def request(self, endpoint, **params):
        for attempt in range(6):
            with self.rate_lock:
                time.sleep(max(0, self.delay - (time.monotonic() - self.last)))
                self.last = time.monotonic()
            try:
                if not hasattr(self.local, 'session'):
                    self.local.session = requests.Session()
                response = self.local.session.post(BASE + endpoint + '.fcgi', data={**self.common, **params}, timeout=90)
                response.raise_for_status()
                return response.content
            except requests.RequestException as exc:
                if attempt == 5:
                    raise
                logging.warning('NCBI request failed (%s); retrying', type(exc).__name__)
                time.sleep(min(60, 2 ** attempt))

    def search(self, term, retmax=0):
        import json
        data = json.loads(self.request('esearch', term=term, retmode='json', retmax=retmax))
        result = data['esearchresult']
        if result.get('errorlist') or result.get('errors'):
            raise RuntimeError(f"PubMed search error: {result}")
        return int(result['count']), result.get('idlist', [])


def text(element):
    return ''.join(element.itertext()).strip() if element is not None else ''



def publication_date_from_article(article):
    for path in ('./ArticleDate[@DateType="Electronic"]', './Journal/JournalIssue/PubDate', './Book/PubDate'):
        node = article.find(path)
        if node is None:
            continue
        year = node.findtext('Year')
        if not year or not year.isdigit():
            continue
        month, day = node.findtext('Month'), node.findtext('Day')
        if not month:
            return year
        try:
            month_num = int(month) if month.isdigit() else datetime.strptime(month[:3].title(), '%b').month
            if not day:
                return f'{int(year):04d}-{month_num:02d}'
            return date(int(year), month_num, int(day)).isoformat()
        except ValueError:
            continue
    return None


def parse_articles(content):
    root = ET.fromstring(content)
    records = {}
    for item in root.findall('./PubmedArticle'):
        medline = item.find('MedlineCitation')
        pmid = text(medline.find('PMID'))
        article = medline.find('Article')
        abstracts = []
        for part in article.findall('./Abstract/AbstractText'):
            value = text(part)
            if value:
                label = part.get('Label', '')
                abstracts.append(f'{label}: {value}' if label else value)
        records[pmid] = (pmid, text(article.find('ArticleTitle')), '\n'.join(abstracts),
                         publication_date_from_article(article))
    for item in root.findall('./PubmedBookArticle/BookDocument'):
        pmid = text(item.find('PMID'))
        abstracts = []
        for part in item.findall('./Abstract/AbstractText'):
            value = text(part)
            if value:
                label = part.get('Label', '')
                abstracts.append(f'{label}: {value}' if label else value)
        records[pmid] = (pmid, text(item.find('ArticleTitle')), '\n'.join(abstracts),
                         publication_date_from_article(item))
    return records


def connect(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute('''CREATE TABLE IF NOT EXISTS articles (
        pmid TEXT PRIMARY KEY, title TEXT, abstract TEXT, publication_date TEXT)''')
    columns = {r[1] for r in db.execute('PRAGMA table_info(articles)')}
    if 'publication_date' not in columns:
        raise RuntimeError('Database requires migration: run scripts/data_preprocessing/pubmed_dates.py first')
    db.execute('CREATE TEMP TABLE IF NOT EXISTS discovered_pmids (pmid TEXT PRIMARY KEY)')
    db.commit()
    return db


def discover(client, db, start, end, query):
    term = f'({query}) AND ("{start:%Y/%m/%d}"[crdt] : "{end:%Y/%m/%d}"[crdt])'
    count, ids = client.search(term, LIMIT)
    if count > LIMIT:
        if start == end:
            raise RuntimeError(f'More than {LIMIT} records on {start}; cannot split further')
        mid = start + (end - start) // 2
        return discover(client, db, start, mid, query) + discover(client, db, mid + timedelta(days=1), end, query)
    if len(ids) != count or len(set(ids)) != count:
        raise RuntimeError(f'Incomplete search for {start} to {end}: {len(ids)} IDs / {count}')
    with db:
        db.executemany('INSERT OR IGNORE INTO discovered_pmids VALUES (?)', ((x,) for x in ids))
    logging.info('检索 %s 至 %s: %d 篇', start, end, count)
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=Path(__file__).resolve().parents[2] / 'data/raw/pcd.sqlite')
    parser.add_argument('--query-file', type=Path, default=Path(__file__).resolve().parents[2] / 'doc/pcd_pubmed_query.txt', help='包含 PubMed 检索式的 UTF-8 文本文件')
    parser.add_argument('--workers', type=int, default=5, help='并行下载数（默认 5）')
    parser.add_argument('--email', default=os.getenv('NCBI_EMAIL'))
    parser.add_argument('--api-key', default=os.getenv('NCBI_API_KEY'))
    args = parser.parse_args()
    query = args.query_file.read_text(encoding='utf-8').strip() if args.query_file else QUERY
    if not query:
        parser.error('query must not be empty')
    if args.workers < 1:
        parser.error('--workers must be at least 1')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    client = Client(args.email, args.api_key)
    with connect(args.db) as db:
        total, _ = client.search(query)
        logging.info('PubMed 当前无日期限制检索总数: %d', total)
        # Creation dates partition records without publication-date overlaps.
        db.execute('DELETE FROM discovered_pmids')
        db.commit()
        count = discover(client, db, date(1800, 1, 1), date(2100, 12, 31), query)
        unique = db.execute('SELECT COUNT(*) FROM discovered_pmids').fetchone()[0]
        if count != unique or unique != total:
            raise RuntimeError(f'分段核对失败: 无日期限制={total}, 分段合计={count}, 去重={unique}；PubMed 数据可能发生变化')
        logging.info('分段核对通过: %d 篇', unique)
        pending_ids = [row[0] for row in db.execute('''SELECT d.pmid FROM discovered_pmids d
            LEFT JOIN articles a ON a.pmid=d.pmid
            WHERE a.pmid IS NULL''')]
        batches = iter(pending_ids[i:i+BATCH] for i in range(0, len(pending_ids), BATCH))

        def fetch_batch(ids):
            records = parse_articles(client.request('efetch', id=','.join(ids), retmode='xml'))
            if set(records) != set(ids):
                raise RuntimeError(f'EFetch 返回 PMID 不匹配: 请求 {len(ids)}, 返回 {len(records)}；请重试')
            return records

        done = unique - len(pending_ids)
        with ThreadPoolExecutor(max_workers=args.workers) as executor:
            futures = set()
            for _ in range(args.workers):
                batch = next(batches, None)
                if batch:
                    futures.add(executor.submit(fetch_batch, batch))
            while futures:
                completed, futures = wait(futures, return_when=FIRST_COMPLETED)
                for future in completed:
                    records = future.result()
                    with db:
                        db.executemany('''INSERT INTO articles (pmid,title,abstract,publication_date)
                            VALUES (?,?,?,?) ON CONFLICT(pmid) DO UPDATE SET title=excluded.title,
                            abstract=excluded.abstract, publication_date=excluded.publication_date''', records.values())
                    done += len(records)
                    logging.info('已保存 %d / %d 篇', done, unique)
                    batch = next(batches, None)
                    if batch:
                        futures.add(executor.submit(fetch_batch, batch))
        logging.info('下载完成: %s (%d 篇)', args.db, unique)


if __name__ == '__main__':
    load_dotenv(Path(__file__).resolve().parents[2] / '.env')
    main()
