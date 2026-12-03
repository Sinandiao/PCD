# -*- coding: utf-8 -*-
"""Convert selected peer-review PDFs to Markdown using the MinerU API."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import io
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

import requests
import httpx
from dotenv import load_dotenv
from mineru import MinerU

PROJECT_ROOT = Path(__file__).resolve().parents[2]

MAX_FILES_PER_BATCH = 50


def file_md5(path: Path) -> str:
    digest = hashlib.md5()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path, default: dict) -> dict:
    if not path.exists():
        return default
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError("expected a JSON object")
        return value
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Cannot read {path}; refusing to discard saved progress") from exc


def atomic_json(path: Path, value: dict) -> None:
    # Same-directory replace prevents partial files on interruption; signed URLs remain private.
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=".mineru_", delete=False) as handle:
            temp = Path(handle.name)
            json.dump(value, handle, indent=2, ensure_ascii=False)
            handle.write("\n"); handle.flush(); os.fsync(handle.fileno())
        os.replace(temp, path)
        os.chmod(path, 0o600)
    finally:
        if temp is not None: temp.unlink(missing_ok=True)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def download_zip(url: str) -> bytes:
    """Download MinerU results directly because the configured proxy rejects its CDN TLS."""
    with requests.Session() as session:
        session.trust_env = False
        response = session.get(url, timeout=(30, 300))
        response.raise_for_status()
        return response.content


def save_result(result: dict, output_dir: Path) -> tuple[bool, str]:
    name = result.get("file_name") or "unknown.pdf"
    if result.get("state") != "done":
        return False, result.get("err_msg") or f"state={result.get('state', 'unknown')}"
    zip_url = result.get("full_zip_url")
    if not zip_url:
        return False, "missing full_zip_url"

    try:
        with zipfile.ZipFile(io.BytesIO(download_zip(zip_url))) as archive:
            markdown_files = [entry for entry in archive.namelist() if entry.endswith(".md")]
            if not markdown_files:
                return False, "result archive has no Markdown"
            main_markdown = "full.md" if "full.md" in markdown_files else markdown_files[0]
            markdown = archive.read(main_markdown).decode("utf-8")
            if not markdown.strip(): raise ValueError("empty Markdown")
            stem = Path(name).stem
            if Path(name).name != name or not stem:
                raise ValueError("invalid returned filename")
            base = PurePosixPath(main_markdown).parent
            prefix = "" if str(base) == "." else str(base) + "/"
            image_prefix = prefix + "images/"
            image_count = 0
            for entry in archive.infolist():
                if entry.is_dir() or not entry.filename.startswith(image_prefix):
                    continue
                relative = PurePosixPath(entry.filename[len(image_prefix):])
                if relative.is_absolute() or ".." in relative.parts or not relative.parts:
                    raise ValueError("unsafe asset path")
                destination = output_dir / "assets" / stem / "images" / Path(*relative.parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(archive.read(entry))
                image_count += 1
            markdown = markdown.replace("images/", f"assets/{stem}/images/")
            refs = re.findall(r'!\[[^]]*\]\((assets/[^)]+)\)', markdown)
            if any(not (output_dir / ref).is_file() for ref in refs):
                raise ValueError("missing referenced image")
        output_path = output_dir / f"{stem}.md"
        output_path.write_text(markdown, encoding="utf-8")
        return True, f"{len(markdown)} chars, {image_count} images"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def download_results(batch: list[Path], by_name: dict, output_dir: Path, cache: dict, cache_path: Path, workers: int, label: str):
    def convert(pdf: Path):
        item = by_name.get(pdf.name, {})
        for attempt in range(3):
            ok, detail = save_result({'file_name':pdf.name, **item}, output_dir)
            if ok or item.get('state') != 'done': return pdf, ok, detail
            if attempt < 2: time.sleep(2 ** attempt)
        return pdf, False, detail
    completed, failed = [], 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for future in as_completed([pool.submit(convert, pdf) for pdf in batch]):
            pdf, ok, detail = future.result()
            if ok:
                cache[pdf.name] = file_md5(pdf); atomic_json(cache_path, cache)
                completed.append(pdf);print(f"  {label} {pdf.name}: {detail}", flush=True)
            else:
                failed += 1;print(f"  FAILED {pdf.name}: {detail}", flush=True)
    return completed, failed


def upload_pending(client: MinerU, record: dict, manifest: dict, manifest_path: Path, workers: int) -> None:
    urls = record.get("upload_urls", {})
    uploaded = set(record.get("uploaded_files", []))
    todo = [Path(x) for x in record["input_files"] if Path(x).name not in uploaded]
    if not todo:
        record.pop("upload_urls", None); atomic_json(manifest_path, manifest)
        return
    def upload(path: Path):
        last = None
        for attempt in range(3):
            try:
                client._require_auth().put_file(urls[path.name], path.read_bytes())
                return path.name, None
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in (401, 403):
                    return path.name, f"upload_url_http_{exc.response.status_code}"
                last = type(exc).__name__
                if attempt < 2: time.sleep(2 ** attempt)
            except (httpx.RequestError, OSError) as exc:
                last = type(exc).__name__
                if attempt < 2: time.sleep(2 ** attempt)
        return path.name, last
    errors = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for future in as_completed([pool.submit(upload, p) for p in todo]):
            name, error = future.result()
            if error:
                errors.append((name, error)); print(f"  UPLOAD FAILED {name}: {error}", flush=True)
            else:
                uploaded.add(name);record["uploaded_files"] = sorted(uploaded)
                atomic_json(manifest_path, manifest)
                print(f"  上传 {len(uploaded)}/{len(record['input_files'])}: {name}", flush=True)
    if errors:
        if all(error in ('upload_url_http_401', 'upload_url_http_403') for _, error in errors):
            # Signed URLs may expire; keep successfully uploaded tasks in this batch
            # and submit only the affected files in a fresh batch.
            record['abandoned_uploads'] = sorted(set(record.get('abandoned_uploads', [])) | {name for name, _ in errors})
            record.pop('upload_urls', None); atomic_json(manifest_path, manifest)
            print(f"  {len(errors)} 个上传链接不可用，稍后为这些文件重新创建批次", flush=True)
            return
        raise RuntimeError(f"{len(errors)} PDF 上传失败；批次信息已保存，可重试")
    # Upload URLs are no longer needed after every PDF has reached MinerU.
    record.pop("upload_urls", None);atomic_json(manifest_path, manifest)


def submit_recorded(client: MinerU, batch: list[Path], manifest: dict, manifest_path: Path, workers: int) -> dict:
    # Same API and options used internally by MinerU.submit_batch; record ID before uploads.
    api = client._require_auth()
    payload = {"files":[{"name":p.name,"is_ocr":False} for p in batch],
               "model_version":"vlm","language":"en","enable_table":True,"enable_formula":True}
    data = api.post("/file-urls/batch", payload)["data"]
    urls = data["file_urls"]
    if len(urls) != len(batch): raise ValueError("上传 URL 数量与 PDF 数量不一致")
    record = {"batch_id":data["batch_id"],"submitted_at":utc_now(),
              "input_files":[str(p.resolve()) for p in batch],"model":"vlm","language":"en",
              "table":True,"formula":True,"ocr":False,"upload_urls":dict(zip((p.name for p in batch),urls)),"uploaded_files":[]}
    manifest["batches"].append(record);atomic_json(manifest_path, manifest)
    print(f"  batch_id: {record['batch_id']} (saved before upload)", flush=True)
    upload_pending(client,record,manifest,manifest_path,workers)
    return record


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Convert PDFs to Markdown using MinerU")
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--batch-size", type=int, default=MAX_FILES_PER_BATCH)
    parser.add_argument("--upload-workers", type=int, default=4, help="parallel uploads (default: 4)")
    parser.add_argument("--download-workers", type=int, default=4, help="parallel result downloads (default: 4)")
    parser.add_argument("--timeout", type=int, default=1800, help="seconds per batch")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--retry-waiting-file", action="store_true", help="re-submit unresolved files that an existing batch still reports as waiting-file")
    parser.add_argument("--db", type=Path, help="Only process PDFs for final_included_articles in this database")
    parser.add_argument("--limit", type=int, help="Maximum pending PDFs for this run")
    parser.add_argument(
        "--manifest-path",
        type=Path,
        help="JSON manifest that persists MinerU batch/task IDs and result URLs",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    load_dotenv(PROJECT_ROOT / '.env')
    if not os.environ.get('MINERU_TOKEN') and os.environ.get('MINERU_API_TOKEN'):
        os.environ['MINERU_TOKEN'] = os.environ['MINERU_API_TOKEN']
    if not os.environ.get("MINERU_TOKEN"):
        print("ERROR: MINERU_TOKEN is required.", file=sys.stderr)
        return 2
    if not args.input_dir.is_dir():
        print(f"ERROR: input directory does not exist: {args.input_dir}", file=sys.stderr)
        return 2
    if not 1 <= args.upload_workers <= 8 or not 1 <= args.download_workers <= 8:
        print("ERROR: worker counts must be between 1 and 8.", file=sys.stderr); return 2
    batch_size = min(max(args.batch_size, 1), MAX_FILES_PER_BATCH)
    pdfs = sorted(path for path in args.input_dir.iterdir() if path.is_file() and path.suffix.lower() == ".pdf")
    if args.db:
        if not args.db.is_file():
            print('ERROR: database does not exist.', file=sys.stderr); return 2
        with sqlite3.connect(args.db) as db:
            selected = db.execute("""SELECT d.pmid,d.pdf_path FROM final_included_articles f
                JOIN peer_review_downloads d USING(pmid) WHERE d.status='downloaded' ORDER BY d.pmid""").fetchall()
            total = db.execute('SELECT COUNT(*) FROM final_included_articles').fetchone()[0]
        if len(selected) != total:
            print(f'ERROR: only {len(selected)}/{total} included articles have downloaded PDFs.', file=sys.stderr); return 2
        pdfs = [Path(path) for _, path in selected]
        if any(not p.is_file() or p.parent.resolve()!=args.input_dir.resolve() for p in pdfs):
            print('ERROR: an included PDF is missing or outside input directory.', file=sys.stderr); return 2
    if args.limit is not None and args.limit < 1:
        print('ERROR: limit must be positive.', file=sys.stderr); return 2
    args.output_dir.mkdir(parents=True, exist_ok=True)
    cache_path = args.output_dir / ".mineru_cache.json"
    manifest_path = args.manifest_path or args.output_dir / ".mineru_batches.json"
    cache = read_json(cache_path, {})
    manifest = read_json(manifest_path, {"batches": []})
    if not isinstance(manifest.get("batches"), list):
        raise ValueError("Task manifest has no batches list")
    pending = [path for path in pdfs if args.force or cache.get(path.name) != file_md5(path)
               or not (args.output_dir / f"{path.stem}.md").is_file()]
    cached_count = len(pdfs) - len(pending)
    if args.limit is not None: pending = pending[:args.limit]
    print(f"Found {len(pdfs)} PDFs; {cached_count} cached; {len(pending)} selected for this run.", flush=True)
    if not pending:
        return 0

    # Submit all batches before waiting for the slowest document; all IDs remain recoverable.
    target = {p.name:p for p in pending}
    statuses_seen = {}
    last_submit = 0.0
    progress_at = time.monotonic()
    failures = set()
    # Only batches already present at startup are eligible for this explicit repair.
    retry_waiting_batches = {r['batch_id'] for r in manifest['batches'] if r.get('batch_id')} if args.retry_waiting_file else set()
    with MinerU() as client:
        def poll(record):
            nonlocal progress_at
            names = {Path(x).name for x in record.get('input_files', [])} - set(record.get('abandoned_uploads', []))
            wanted = [target[n] for n in names if n in target and (cache.get(n) != file_md5(target[n]) or not (args.output_dir / f'{target[n].stem}.md').is_file())]
            if not wanted:
                return
            resumed_uploads = bool(record.get('upload_urls'))
            if record.get('upload_urls'):
                # An interrupted upload may already have arrived remotely before local bookkeeping.
                try:
                    remote = client._require_auth().get(f"/extract-results/batch/{record['batch_id']}")
                except (httpx.RequestError, httpx.HTTPStatusError) as exc:
                    print(f"  polling {record['batch_id']}: {type(exc).__name__}; will retry", flush=True)
                    return
                observed = {x.get('file_name') for x in remote.get('data', {}).get('extract_result', [])
                            if x.get('file_name') and x.get('state') not in ('waiting-file', 'unknown', None)}
                record['uploaded_files'] = sorted(set(record.get('uploaded_files', [])) | (observed & names))
                atomic_json(manifest_path, manifest)
                print(f"Resuming uploads for {record['batch_id']}", flush=True)
                upload_pending(client, record, manifest, manifest_path, args.upload_workers)
                names -= set(record.get('abandoned_uploads', []))
                wanted = [p for p in wanted if p.name in names]
                if not wanted: return
            if not record.get('completed_at'):
                try:
                    body = client._require_auth().get(f"/extract-results/batch/{record['batch_id']}")
                except (httpx.RequestError, httpx.HTTPStatusError) as exc:
                    print(f"  polling {record['batch_id']}: {type(exc).__name__}; will retry", flush=True)
                    return
                results = body.get('data', {}).get('extract_result', [])
                by_name = {r.get('file_name'): r for r in results if r.get('file_name')}
                if record['batch_id'] in retry_waiting_batches:
                    retry_waiting_batches.remove(record['batch_id'])
                    # Do not requeue fresh uploads or files already processed by MinerU.
                    stuck = ({p.name for p in wanted} & set(record.get('uploaded_files', []))
                             & {n for n,r in by_name.items() if r.get('state') == 'waiting-file'}) if not resumed_uploads else set()
                    if stuck:
                        record['abandoned_uploads'] = sorted(set(record.get('abandoned_uploads', [])) | stuck)
                        names -= stuck
                        wanted = [p for p in wanted if p.name not in stuck]
                        print(f"  {record['batch_id']}: {len(stuck)} files still waiting-file; will submit only those to a new batch", flush=True)
                old = {k:v.get('state') for k,v in record.get('results', {}).items()}
                record['results'] = {name:{'task_id':r.get('task_id'), 'data_id':r.get('data_id'),
                    'state':r.get('state'), 'full_zip_url':r.get('full_zip_url'), 'error':r.get('err_msg')}
                    for name,r in by_name.items()}
                states={}
                for r in results:
                    state=r.get('state','unknown');states[state]=states.get(state,0)+1
                if statuses_seen.get(record['batch_id']) != states:
                    print(f"  {record['batch_id']}: "+', '.join(f"{k}={v}" for k,v in sorted(states.items())),flush=True)
                    statuses_seen[record['batch_id']] = states
                if old != {k:v.get('state') for k,v in record['results'].items()}:
                    progress_at=time.monotonic()
                if names.issubset(by_name) and all(by_name[n].get('state') in ('done','failed') for n in names):
                    record['completed_at']=utc_now()
                atomic_json(manifest_path,manifest)
            by_name=record.get('results',{})
            ready=[p for p in wanted if by_name.get(p.name,{}).get('state')=='done']
            if ready:
                done, bad=download_results(ready,by_name,args.output_dir,cache,cache_path,args.download_workers,'OK')
                if done: progress_at=time.monotonic()
                if bad: print(f"  {bad} results could not be saved; will retry",flush=True)
            for pdf in wanted:
                if by_name.get(pdf.name,{}).get('state')=='failed':failures.add(pdf.name)

        while True:
            for record in list(manifest['batches']):
                if record.get('batch_id'):poll(record)
            remaining=[p for p in pending if cache.get(p.name)!=file_md5(p) or not (args.output_dir/f"{p.stem}.md").is_file()]
            if not remaining:break
            claimed=set()
            for record in manifest['batches']:
                if not record.get('batch_id'):continue
                for raw in record.get('input_files',[]):
                    name=Path(raw).name
                    if name not in record.get('abandoned_uploads', []) and record.get('results',{}).get(name,{}).get('state')!='failed': claimed.add(name)
            unsubmitted=[p for p in remaining if p.name not in claimed and p.name not in failures]
            if unsubmitted:
                delay=max(0,65-(time.monotonic()-last_submit)) if last_submit else 0
                if delay:time.sleep(delay)
                batch=unsubmitted[:batch_size]
                print(f"Submitting {len(batch)} PDFs; {len(remaining)} total remaining",flush=True)
                submit_recorded(client,batch,manifest,manifest_path,args.upload_workers)
                last_submit=time.monotonic();progress_at=last_submit
                continue
            waiting=[p for p in remaining if p.name not in failures]
            if not waiting:break
            if time.monotonic()-progress_at >= args.timeout:
                print(f"No task progress for {args.timeout}s; IDs remain saved for resume.",flush=True)
                break
            print(f"Waiting for {len(waiting)} PDFs; {len(failures)} failed",flush=True)
            time.sleep(30)
    remaining=[p for p in pending if cache.get(p.name)!=file_md5(p) or not (args.output_dir/f"{p.stem}.md").is_file()]
    print(f"Finished: {len(pdfs)-len(remaining)} of {len(pdfs)} cached; {len(remaining)} unresolved in this run.",flush=True)
    return 1 if remaining else 0


if __name__ == "__main__":
    raise SystemExit(main())
