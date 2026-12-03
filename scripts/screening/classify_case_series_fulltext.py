#!/usr/bin/env python3
"""Classify case-series Markdown patient-data availability; runs only when invoked."""
import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import time

from dotenv import load_dotenv
import requests

ROOT = Path(__file__).resolve().parents[2]
INPUT = ROOT / 'data/processed/fulltext_md/study_types/case_series'
PROMPT = ROOT / 'doc/case_series_patient_data_prompt.md'
OUTPUT = ROOT / 'outputs/case_series_patient_data'
MODEL = 'qwen3.8-flash'
FIELDS = ('pmid', 'category', 'reason')
# This prompt revision only removes the requested evidence/limitations output.
COMPATIBLE_PROMPTS = {'b220e83b14abbf608f47b11db75134541a71acde416df5f9e2f37a1d03e9e200':
                      {'3eb48b75b0703772c77786d5b2291b2089b34a96cc24563a3e0207c2d90be0ad'}}


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def parse_response(content, article):
    text = content.strip()
    if text.startswith('```') and text.endswith('```'):
        text = text.split('\n', 1)[1].rsplit('```', 1)[0].strip()
    result = json.loads(text)
    if not isinstance(result, dict) or result.get('category') not in ('A', 'B', 'C', 'D', 'U'):
        raise ValueError('invalid category')
    if not isinstance(result.get('reason'), str) or not result['reason'].strip():
        raise ValueError('missing reason')
    return {'category': result['category'], 'reason': result['reason']}


def request_classification(article, prompt, key, base):
    body = {'model': MODEL, 'temperature': 0, 'enable_thinking': False, 'max_tokens': 1200,
            'messages': [{'role': 'system', 'content': prompt},
                         {'role': 'user', 'content': '以下是待分类的完整 Markdown 文献：\n\n' + article}]}
    for attempt in range(3):
        try:
            response = requests.post(base + '/chat/completions', headers={'Authorization': 'Bearer ' + key}, json=body, timeout=180, allow_redirects=False)
            if response.status_code in (429, 500, 502, 503, 504):
                raise requests.HTTPError(f'HTTP {response.status_code}')
            if not 200 <= response.status_code < 300:
                raise RuntimeError(f'HTTP {response.status_code}')
            data = response.json()
            if data['choices'][0].get('finish_reason') == 'length':
                raise ValueError('model output truncated')
            content = data['choices'][0]['message']['content']
            return parse_response(content, article), content
        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError) as exc:
            if attempt == 2:
                raise RuntimeError(f'classification failed: {type(exc).__name__}') from exc
            time.sleep(2 ** attempt)


def load_existing(path):
    latest = {}
    if path.exists():
        with path.open(encoding='utf-8') as f:
            for number, line in enumerate(f, 1):
                if not line.strip(): continue
                try: row = json.loads(line)
                except json.JSONDecodeError as exc: raise ValueError(f'invalid JSONL line {number}; preserve and inspect file') from exc
                if row.get('status') == 'ok': latest[row['pmid']] = row
    return latest


def export_csv(path, latest):
    temp = path.with_suffix('.csv.tmp')
    with temp.open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS, extrasaction='ignore'); writer.writeheader()
        for pmid in sorted(latest):
            writer.writerow(latest[pmid])
    temp.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--limit', type=int, help='maximum pending records to process')
    parser.add_argument('--dry-run', action='store_true', help='list pending documents without API calls')
    parser.add_argument('--input-dir', type=Path, default=INPUT)
    parser.add_argument('--output-dir', type=Path, default=OUTPUT)
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1: parser.error('--limit must be positive')
    if not args.input_dir.is_dir(): parser.error('input directory does not exist')
    prompt = PROMPT.read_text(encoding='utf-8'); prompt_hash = digest(prompt)
    jsonl = args.output_dir / 'results.jsonl'; latest = load_existing(jsonl)
    paths = sorted(args.input_dir.glob('*.md'))
    pending = []
    current = {}
    for path in paths:
        if not path.is_file(): raise FileNotFoundError(path)
        article = path.read_text(encoding='utf-8')
        if not article.strip(): raise ValueError(f'empty file: {path}')
        previous = latest.get(path.stem, {})
        accepted_prompts = {prompt_hash} | COMPATIBLE_PROMPTS.get(prompt_hash, set())
        if previous.get('content_sha256') != digest(article) or previous.get('prompt_sha256') not in accepted_prompts or previous.get('model') != MODEL:
            pending.append((path, article))
        else:
            current[path.stem] = previous
    latest = current
    if args.limit is not None: pending = pending[:args.limit]
    print(f'Found {len(paths)} Markdown files; selected {len(pending)} pending records.', flush=True)
    if args.dry_run:
        for path, _ in pending: print(path.name)
        return 0
    if not pending:
        if latest: export_csv(args.output_dir / 'results.csv', latest)
        return 0
    load_dotenv(ROOT / '.env')
    key = os.getenv('QWEN_API_KEY'); base = os.getenv('QWEN_BASE_URL', '').rstrip('/')
    if not key or not base.startswith('https://'): raise RuntimeError('QWEN_API_KEY and HTTPS QWEN_BASE_URL are required in .env')
    args.output_dir.mkdir(parents=True, exist_ok=True)
    failed = 0
    with jsonl.open('a', encoding='utf-8') as f:
        for path, article in pending:
            common = {'pmid': path.stem, 'markdown_path': os.path.relpath(path, ROOT), 'content_sha256': digest(article), 'prompt_sha256': prompt_hash, 'model': MODEL, 'classified_at': datetime.now(timezone.utc).isoformat()}
            try:
                result, raw = request_classification(article, prompt, key, base)
                row = {**common, **result, 'status': 'ok', 'raw_response': raw}
                latest[path.stem] = row
                print(f'{path.name}: {row["category"]} {row["reason"]}', flush=True)
            except (RuntimeError, requests.RequestException) as exc:
                failed += 1; row = {**common, 'status': 'error', 'error': str(exc)}
                print(f'{path.name}: ERROR {exc}', file=sys.stderr, flush=True)
            f.write(json.dumps(row, ensure_ascii=False) + '\n'); f.flush(); os.fsync(f.fileno())
            export_csv(args.output_dir / 'results.csv', latest)
    print(f'Finished: {len(pending)-failed} classified, {failed} failed.', flush=True)
    return int(bool(failed))


if __name__ == '__main__':
    try: sys.exit(main())
    except (OSError, ValueError, RuntimeError) as exc:
        print(f'Error: {exc}', file=sys.stderr); sys.exit(1)
