#!/usr/bin/env python3
"""通过 OpenAlex 补充查找并下载开放获取 PDF。

针对缺少全文的纳入文献按 DOI 查找候选位置，校验 PDF 身份，保存文件，
并更新数据库；候选位置缓存及尝试记录保存在 outputs 下。"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import threading
import time
from urllib.parse import urlparse
import requests

ROOT = Path(__file__).resolve().parents[2]
CACHE = ROOT / 'outputs/cache/openalex_oa_locations.json'
LOG = ROOT / 'outputs/logs/other_oa_attempts.jsonl'
OUTPUT = ROOT / 'data/fulltext/other_oa'
local = threading.local()
locks = {}; locks_lock = threading.Lock(); last = {}

def domain_wait(host):
    with locks_lock: lock = locks.setdefault(host, threading.Lock())
    with lock:
        time.sleep(max(0, 1.0 - (time.monotonic() - last.get(host, 0))))
        last[host] = time.monotonic()

def query(batch):
    params={'filter':'doi:'+'|'.join('https://doi.org/'+x for x in batch), 'select':'doi,open_access,best_oa_location,locations', 'per-page':len(batch)}
    for attempt in range(4):
        try:
            r=requests.get('https://api.openalex.org/works',params=params,timeout=60)
            if r.status_code in (429,500,502,503,504): r.raise_for_status()
            if r.status_code!=200: raise RuntimeError(f'OpenAlex HTTP {r.status_code}: {r.text[:150]}')
            data=r.json()
            if data['meta']['count']>len(data['results']): raise RuntimeError('Incomplete OpenAlex response')
            return data['results']
        except requests.RequestException:
            if attempt==3: raise
            time.sleep(2**attempt)

def normalized(text):
    return re.sub(r'[^a-z0-9]+',' ',text.lower()).strip()

def check_pdf(content, title, doi, tmp):
    if not content.startswith(b'%PDF-') or len(content)<2000: return False, 'not a PDF'
    tmp.write_bytes(content)
    try:
        run=subprocess.run(['pdftotext','-f','1','-l','2',str(tmp),'-'],capture_output=True,timeout=30)
        if run.returncode: return False, 'PDF unreadable'
        text=run.stdout.decode('utf-8','replace'); compact=normalized(text); target=normalized(title)
        if doi.lower() in text.lower(): return True, 'doi'
        if len(target)>=20 and target in compact: return True, 'title'
        words=set(target.split()); words={w for w in words if len(w)>3}
        if len(words)>=5 and len(words & set(compact.split()))/len(words)>=0.9: return True, 'title words'
        return False, 'identity not verified'
    finally:
        tmp.unlink(missing_ok=True)

def pdf_fetch(row):
    pmid, doi, title, locations=row
    errors=[]
    for loc in locations:
        if not loc.get('is_oa') or not loc.get('pdf_url'): continue
        url=loc['pdf_url']; parsed=urlparse(url)
        if parsed.scheme not in ('http','https') or not parsed.hostname: continue
        if parsed.hostname.endswith(('ncbi.nlm.nih.gov','pmc.ncbi.nlm.nih.gov')): continue
        try:
            domain_wait(parsed.hostname)
            response=requests.get(url,timeout=45,headers={'User-Agent':'PCD literature research (+https://openalex.org)'},stream=True,allow_redirects=True)
            if response.status_code!=200: errors.append(f'HTTP {response.status_code}'); continue
            content=b''
            for chunk in response.iter_content(65536):
                content += chunk
                if len(content)>30*1024*1024: raise ValueError('over 30 MB')
            tmp=OUTPUT/(pmid+'.check.pdf')
            ok,why=check_pdf(content,title,doi,tmp)
            if not ok: errors.append(why); continue
            target=OUTPUT/(pmid+'.pdf'); partial=OUTPUT/(pmid+'.tmp');partial.write_bytes(content);partial.replace(target)
            return pmid, target.relative_to(ROOT).as_posix(), loc.get('license'), response.url, why, errors
        except (requests.RequestException,OSError,ValueError,subprocess.SubprocessError) as exc:
            errors.append(type(exc).__name__)
    return pmid,None,None,None,None,errors

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--workers',type=int,default=4); args=ap.parse_args()
    OUTPUT.mkdir(parents=True,exist_ok=True);LOG.parent.mkdir(parents=True,exist_ok=True)
    with sqlite3.connect(ROOT/'data/raw/pcd.sqlite') as db:
        rows=db.execute("SELECT pmid,doi,title FROM included_articles WHERE fulltext_path IS NULL AND doi IS NOT NULL AND doi != '' ORDER BY pmid").fetchall()
        bydoi={doi.lower().strip():[] for _,doi,_ in rows}
        cache=json.loads(CACHE.read_text()) if CACHE.exists() else {}
        pending=[x for x in bydoi if x not in cache]
        print('DOIs to query:',len(pending),'cached:',len(bydoi)-len(pending),flush=True)
        for offset in range(0,len(pending),40):
            batch=pending[offset:offset+40]; results=query(batch)
            mapped={x['doi'].removeprefix('https://doi.org/').lower():x for x in results if x.get('doi')}
            for doi in batch: cache[doi]=mapped.get(doi)
            temp=CACHE.with_suffix('.tmp');temp.write_text(json.dumps(cache,ensure_ascii=False));temp.replace(CACHE)
            print(f'OpenAlex queried {min(offset+40,len(pending))}/{len(pending)}',flush=True)
        candidates=[]
        for pmid,doi,title in rows:
            result=cache.get(doi.lower().strip()) or {}
            locations=result.get('locations') or []
            best=result.get('best_oa_location')
            if best: locations=[best]+locations
            urls=set(); unique=[]
            for loc in locations:
                if isinstance(loc,dict) and loc.get('is_oa') and loc.get('pdf_url') and loc['pdf_url'] not in urls:
                    urls.add(loc['pdf_url']);unique.append(loc)
            if unique: candidates.append((pmid,doi,title or '',unique))
        print('Candidate PDFs:',len(candidates),flush=True)
        completed=0
        with ThreadPoolExecutor(max_workers=args.workers) as ex, LOG.open('a',encoding='utf-8') as log:
            futures=[ex.submit(pdf_fetch,row) for row in candidates]
            for f in as_completed(futures):
                pmid,path,license_code,url,why,errors=f.result(); completed+=1
                log.write(json.dumps({'pmid':pmid,'path':path,'identity_check':why,'errors':errors},ensure_ascii=False)+'\n');log.flush()
                if path:
                    with db:
                        db.execute("""UPDATE articles SET fulltext_path=?,fulltext_status='downloaded',fulltext_license=?,fulltext_source=?,fulltext_checked_at=?,fulltext_error=NULL WHERE pmid=? AND is_included=1 AND fulltext_path IS NULL""",(path,license_code,url,datetime.now(timezone.utc).isoformat(),pmid))
                if completed%25==0 or completed==len(futures): print(f'PDFs checked {completed}/{len(futures)}',flush=True)
        print('Downloaded total:',db.execute("select count(*) from included_articles where fulltext_status='downloaded'").fetchone()[0],flush=True)

if __name__=='__main__': main()
