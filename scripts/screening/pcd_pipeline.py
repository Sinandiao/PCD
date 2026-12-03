#!/usr/bin/env python3
"""增量执行 PCD 文献筛选、元数据补充和研究类型分类。

读取 SQLite 中待处理记录及项目筛选提示词，调用配置的模型、PubMed
和 Europe PMC；逐阶段保存筛选结果与纳入状态，支持限制数量和恢复运行。"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time
import xml.etree.ElementTree as ET

import requests
from dotenv import load_dotenv
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'retrieval'))
from pubmed_fetch import Client

ROOT = Path(__file__).resolve().parents[2]
MODEL = 'qwen3.8-flash'
RELEVANCE = '''Screen a PubMed record using its title and abstract, if available. INCLUDE if primary ciliary dyskinesia (PCD) or Kartagener syndrome is a subject, including relevant synonyms, clinical features, genetics, mechanisms, diagnosis, treatment, epidemiology, or models. INCLUDE if evidence is insufficient or uncertain, including when the abstract is missing. EXCLUDE only when the available text clearly establishes that neither PCD nor Kartagener syndrome is a subject. General ciliopathies or motile cilia alone do not establish relevance. Do not restrict by species, language, publication type, or date. Return exactly one word: INCLUDE or EXCLUDE.'''
DESIGN = '''Classify this biomedical publication using only the title, abstract if available, and PubMed publication types. Return JSON only: {"types": ["..."]}. Choose all supported labels from: animal_study, cell_study, case_report, case_series, cohort_study, review, clinical_guideline, clinical_trial, case_control, validation_study, other, unclear. Animal study means original experiments involving animals; cell study means original cell culture or cellular experiments. Case report is one patient; case series is multiple patients described without clear cohort design; cohort study follows or analyzes a defined patient cohort, prospectively or retrospectively. Review synthesizes prior studies; clinical guideline gives formal clinical practice recommendations. Choose multiple relevant categories when supported. Do not classify as animal or cell study solely because a review discusses them. Use other for clearly identifiable studies outside these categories; use unclear when evidence is insufficient. Do not invent a design. Return only JSON.'''
LABELS = set('animal_study cell_study case_report case_series cohort_study review clinical_guideline clinical_trial case_control validation_study other unclear'.split())
EXCLUDED = {'comment', 'congresses', 'congress', 'conference abstract'}
STAGES = ('initial', 'uncertain_review', 'language', 'english_review', 'metadata', 'study_classification')
local = threading.local()


def request(method, url, **kwargs):
    for attempt in range(4):
        try:
            r = requests.request(method, url, timeout=90, allow_redirects=False, **kwargs)
            if r.status_code in (429, 500, 502, 503, 504):
                r.raise_for_status()
            if not 200 <= r.status_code < 300:
                raise RuntimeError(f'HTTP {r.status_code}')
            return r
        except requests.RequestException:
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)


def event(db, pmid, stage, decision=None, model=None, response=None, details=None):
    db.execute('''INSERT INTO screening_results (pmid,stage,decision,model,response_json,screened_at,details)
                  VALUES (?,?,?,?,?,?,?)''', (pmid, stage, decision, model,
                  json.dumps(response, ensure_ascii=False) if response is not None else None,
                  datetime.now(timezone.utc).isoformat(), details))


def state(row):
    out = {'pmid': row['pmid'], 'title': row['title'] or ''}
    if row['abstract'] and row['abstract'].strip():
        out['abstract'] = row['abstract']
    return out


def qwen(row, instruction, design=False):
    key = os.getenv('QWEN_API_KEY')
    base = os.getenv('QWEN_BASE_URL', '').rstrip('/')
    if not key or not base.startswith('https://'):
        raise RuntimeError('QWEN_API_KEY and HTTPS QWEN_BASE_URL are required')
    data = state(row)
    if design:
        data['pubmed_publication_types'] = json.loads(row['publication_types'] or '[]')
    body = {'model': MODEL, 'temperature': 0, 'enable_thinking': False, 'max_tokens': 128 if design else 32,
            'messages': [{'role': 'system', 'content': instruction}, {'role': 'user', 'content': json.dumps(data, ensure_ascii=False)}]}
    for attempt in range(4):
        try:
            result = request('POST', base + '/chat/completions', headers={'Authorization': 'Bearer ' + key}, json=body).json()
            content = result['choices'][0]['message']['content'].strip()
            if design:
                if content.startswith('```'):
                    content = content.split('\n', 1)[1].rsplit('```', 1)[0]
                labels = json.loads(content)['types']
                aliases = {'case-control study': 'case_control', 'validation study': 'validation_study'}
                if not isinstance(labels, list):
                    raise ValueError('Expected list of labels')
                labels = [aliases.get(x, x) for x in labels]
                if not labels or any(x not in LABELS for x in labels):
                    raise ValueError('Invalid labels')
                return sorted(set(labels)), result
            decision = content.lower()
            if decision not in ('include', 'exclude'):
                raise ValueError('Invalid relevance decision')
            return decision, result
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            if attempt == 3:
                raise RuntimeError(f'Invalid Qwen response for {row["pmid"]}') from exc
            time.sleep(2 ** attempt)


def systemone(row, prompt):
    key = os.getenv('DASHSCOPE_API_KEY') or os.getenv('QWEN_API_KEY')
    base = os.getenv('QWEN_BASE_URL', '').rstrip('/')
    url = os.getenv('SYSTEMONE_URL') or (base + '/systemone' if base else '')
    if not key or not url.startswith('https://'):
        raise RuntimeError('System One key and HTTPS endpoint are required')
    model = os.getenv('SYSTEMONE_MODEL', 'decision-model')
    result = request('POST', url, headers={'Authorization': key}, json={'model': model, 'state': state(row), 'questions': {'relevance': prompt}}).json()
    decision = result['answers']['relevance']['choice']
    if decision not in ('include', 'exclude', 'uncertain'):
        raise ValueError('Invalid System One decision')
    return decision, result


def ncbi_client():
    return Client(os.getenv('NCBI_EMAIL'), os.getenv('NCBI_API_KEY'))


def pubmed_records(ids):
    root = ET.fromstring(ncbi_client().request('efetch', id=','.join(ids), retmode='xml'))
    records = {}
    for item in root:
        if item.tag == 'PubmedArticle':
            med = item.find('MedlineCitation'); doc = med.find('Article'); pmid = med.findtext('PMID')
            langs = [x.text.strip().lower() for x in doc.findall('Language') if x.text and x.text.strip()]
            types = [x.text.strip() for x in doc.findall('./PublicationTypeList/PublicationType') if x.text and x.text.strip()]
            ids_nodes = item.findall('./PubmedData/ArticleIdList/ArticleId')
        elif item.tag == 'PubmedBookArticle':
            doc = item.find('BookDocument'); pmid = doc.findtext('PMID')
            langs = [x.text.strip().lower() for x in doc.findall('Language') if x.text and x.text.strip()]
            types = [x.text.strip() for x in doc.findall('PublicationType') if x.text and x.text.strip()]
            ids_nodes = doc.findall('./ArticleIdList/ArticleId') + item.findall('./PubmedBookData/ArticleIdList/ArticleId')
        else:
            raise RuntimeError(f'Unexpected PubMed record type {item.tag}')
        if not pmid or pmid in records:
            raise RuntimeError('Missing or duplicate PMID')
        identifiers = {x.get('IdType'): x.text for x in ids_nodes if x.text}
        records[pmid] = {'languages': sorted(set(langs)), 'types': types, 'pmcid': identifiers.get('pmc'), 'doi': identifiers.get('doi')}
    if set(records) != set(ids):
        raise RuntimeError('PubMed returned an incomplete PMID set')
    return records


def europe_metadata(ids):
    query = 'SRC:MED AND (' + ' OR '.join('EXT_ID:' + x for x in ids) + ')'
    data = request('GET', 'https://www.ebi.ac.uk/europepmc/webservices/rest/search', params={'query': query, 'format': 'json', 'resultType': 'core', 'pageSize': len(ids)}).json()
    rows = data.get('resultList', {}).get('result', [])
    if data['hitCount'] != len(rows):
        raise RuntimeError('Incomplete Europe PMC page')
    return {x['pmid']: x for x in rows if x.get('source') == 'MED' and x.get('pmid') in ids}


def pending(db, stage, condition):
    return db.execute(f'''SELECT a.* FROM articles a WHERE {condition} AND NOT EXISTS
        (SELECT 1 FROM screening_results s WHERE s.pmid=a.pmid AND s.stage=?) ORDER BY a.pmid''', (stage,)).fetchall()


def run_parallel(rows, func, save, workers):
    failures = []
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(func, row): row['pmid'] for row in rows}
        for future in as_completed(futures):
            try:
                save(futures[future], future.result())
            except Exception as exc:
                failures.append(futures[future]); print(f'Error PMID {futures[future]}: {exc}', file=sys.stderr, flush=True)
    if failures:
        raise RuntimeError(f'{len(failures)} records failed; rerun to resume')


def run_stage(db, stage, workers, limit):
    prompt = json.loads((ROOT / 'doc/pcd_screening_prompt.json').read_text())
    if stage == 'initial':
        rows = pending(db, stage, '1=1')
        def save(pmid, result):
            decision, response = result
            with db:
                event(db, pmid, stage, decision, os.getenv('SYSTEMONE_MODEL','decision-model'), response)
                if decision != 'uncertain':
                    db.execute('UPDATE articles SET after_initial_review=? WHERE pmid=?', (int(decision == 'include'), pmid))
        run_parallel(rows[:limit], lambda row: systemone(row, prompt), save, workers)
    elif stage == 'uncertain_review':
        rows = pending(db, stage, "EXISTS (SELECT 1 FROM screening_results s WHERE s.pmid=a.pmid AND s.stage='initial' AND s.decision='uncertain')")
        def save(pmid, result):
            decision, response = result
            with db:
                event(db, pmid, stage, decision, MODEL, response)
                db.execute('UPDATE articles SET after_initial_review=? WHERE pmid=?', (int(decision == 'include'), pmid))
        run_parallel(rows[:limit], lambda row: qwen(row, RELEVANCE), save, workers)
    elif stage == 'language':
        rows = db.execute('SELECT * FROM articles WHERE after_initial_review=1 AND language_checked_at IS NULL ORDER BY pmid').fetchall()[:limit]
        for i in range(0, len(rows), 500):
            ids = [x['pmid'] for x in rows[i:i+500]]; results = pubmed_records(ids)
            with db:
                for pmid, result in results.items():
                    langs = result['languages']; english = int('eng' in langs)
                    db.execute('UPDATE articles SET languages=?,language_checked_at=?,after_language_filter=? WHERE pmid=?', (','.join(langs), datetime.now(timezone.utc).isoformat(), english, pmid))
    elif stage == 'english_review':
        rows = pending(db, stage, 'a.after_language_filter=1')
        def save(pmid, result):
            decision, response = result
            with db:
                event(db, pmid, stage, decision, MODEL, response)
                db.execute('UPDATE articles SET after_qwen_review=? WHERE pmid=?', (int(decision == 'include'), pmid))
        run_parallel(rows[:limit], lambda row: qwen(row, RELEVANCE), save, workers)
    elif stage == 'metadata':
        rows = db.execute('SELECT * FROM articles WHERE after_qwen_review=1 AND metadata_checked_at IS NULL ORDER BY pmid').fetchall()[:limit]
        for i in range(0, len(rows), 50):
            batch = rows[i:i+50]; ids = [x['pmid'] for x in batch]; found = europe_metadata(ids)
            # PubMed supplies exact publication types and fallback identifiers, including preprints absent from MED.
            pubmed = pubmed_records(ids)
            with db:
                for row in batch:
                    pmid = row['pmid']; x = found.get(pmid, {}); p = pubmed[pmid]
                    oa = {'Y':'open', 'N':'not_marked_open'}.get(x.get('isOpenAccess'), 'unknown')
                    types = p['types']; reason = [t for t in types if t.lower() in EXCLUDED]
                    year = x.get('pubYear') or (row['publication_date'] or '')[:4] or None
                    db.execute('''UPDATE articles SET pmcid=?,doi=?,publication_year=?,oa_status=?,publication_types=?,metadata_source=?,metadata_checked_at=? WHERE pmid=?''',
                        (x.get('pmcid') or p['pmcid'], x.get('doi') or p['doi'], year, oa, json.dumps(types,ensure_ascii=False), 'PubMed EFetch; Europe PMC MED' if x else 'PubMed EFetch; OA unknown', datetime.now(timezone.utc).isoformat(), pmid))
                    if reason:
                        event(db, pmid, 'publication_type_filter', 'exclude', details=', '.join(reason))
                        db.execute('UPDATE articles SET is_included=0 WHERE pmid=?', (pmid,))
    elif stage == 'study_classification':
        rows = pending(db, stage, "a.after_qwen_review=1 AND a.metadata_checked_at IS NOT NULL AND NOT EXISTS (SELECT 1 FROM screening_results s WHERE s.pmid=a.pmid AND s.stage='publication_type_filter' AND s.decision='exclude')")
        def save(pmid, result):
            labels, response = result; raw = json.dumps(labels)
            with db:
                event(db, pmid, stage, model=MODEL, response=response, details=raw)
                db.execute('UPDATE articles SET study_types=?,is_included=1 WHERE pmid=?', (raw, pmid))
        run_parallel(rows[:limit], lambda row: qwen(row, DESIGN, True), save, workers)
    print(f'{stage}: processed {min(len(rows), limit) if limit is not None else len(rows)} records', flush=True)


def main():
    load_dotenv(ROOT / '.env')
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db', type=Path, default=ROOT / 'data/raw/pcd.sqlite')
    p.add_argument('--stage', choices=('all',) + STAGES, default='all')
    p.add_argument('--workers', type=int, default=20)
    p.add_argument('--limit', type=int, help='maximum records per stage')
    args = p.parse_args()
    if args.workers < 1 or (args.limit is not None and args.limit < 1): p.error('workers and limit must be positive')
    if not args.db.is_file(): p.error('database does not exist')
    with sqlite3.connect(args.db) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        for stage in (STAGES if args.stage == 'all' else (args.stage,)):
            run_stage(db, stage, args.workers, args.limit)

if __name__ == '__main__':
    try: main()
    except (RuntimeError, sqlite3.Error, requests.RequestException, ValueError, KeyError, ET.ParseError) as exc:
        print(f'Error: {exc}', file=sys.stderr); sys.exit(1)
