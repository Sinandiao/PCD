#!/usr/bin/env python3
"""Reconcile included XML/Markdown paths and per-study-type symbolic links."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[2]
DB = ROOT / 'data/raw/pcd.sqlite'
ALLOWED = {ROOT / 'data/fulltext/pmc_xml', ROOT / 'data/fulltext/europe_pmc_books', ROOT / 'data/processed/fulltext_md'}


def reconcile(db, root=ROOT):
    allowed = {root / p.relative_to(ROOT) for p in ALLOWED}
    failures = []
    rows = db.execute('SELECT pmid,study_types,fulltext_path,markdown_path FROM articles WHERE is_included=1').fetchall()
    for pmid, raw, xml, md in rows:
        try:
            types = json.loads(raw or '[]')
            if not isinstance(types, list) or not types or any(not isinstance(t, str) or not re.fullmatch(r'[A-Za-z0-9_]+', t) for t in types):
                raise ValueError('invalid or missing study_types')
            types = sorted(set(types))
            for column, path in (('fulltext_path', xml), ('markdown_path', md)):
                if not path or (column == 'fulltext_path' and Path(path).suffix.lower() != '.xml'):
                    continue
                source = root / path
                base = next((p for p in allowed if source.parent == p or (source.parent.parent.name == 'study_types' and source.parent.parent.parent == p)), None)
                if base is None:
                    raise ValueError(f'path outside supported directories: {path}')
                dest = base / 'study_types' / types[0] / source.name
                links = [base / 'study_types' / t / source.name for t in types[1:]]
                if not source.is_file():
                    raise FileNotFoundError(source)
                # Only change links that point to this record; never overwrite a file.
                old_links = []
                for candidate in (base / 'study_types').glob('*/' + source.name):
                    if candidate.is_symlink() and candidate.resolve() == source.resolve():
                        old_links.append(candidate)
                dest.parent.mkdir(parents=True, exist_ok=True)
                if dest != source:
                    if dest.is_symlink() and dest.resolve() == source.resolve(): dest.unlink()
                    if dest.exists() or dest.is_symlink(): raise FileExistsError(dest)
                    source.rename(dest)
                    try:
                        with db:
                            db.execute(f'UPDATE articles SET {column}=? WHERE pmid=? AND {column}=? AND study_types=? AND is_included=1', (dest.relative_to(root).as_posix(), pmid, path, raw))
                            if db.execute('SELECT changes()').fetchone()[0] != 1: raise ValueError('database record changed concurrently')
                    except Exception:
                        dest.rename(source)
                        raise
                for link in old_links:
                    if link not in links and link.is_symlink(): link.unlink()
                for link in links:
                    link.parent.mkdir(parents=True, exist_ok=True)
                    if link.is_symlink() and link.resolve() == dest.resolve(): continue
                    if link in old_links and link.is_symlink(): link.unlink()
                    if link.exists() or link.is_symlink(): raise FileExistsError(link)
                    link.symlink_to(os.path.relpath(dest, link.parent))
        except (ValueError, OSError, sqlite3.Error) as exc:
            failures.append(f'{pmid}: {exc}')
    return failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=DB)
    args = parser.parse_args()
    if not args.db.is_file(): parser.error('database does not exist')
    lock = ROOT / 'outputs/logs/study_types_sync.lock'
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open('w') as handle:
        try: fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError: return 0
        with sqlite3.connect(args.db, timeout=30) as db:
            errors = reconcile(db)
    for error in errors: print(error, file=sys.stderr)
    return int(bool(errors))

if __name__ == '__main__': sys.exit(main())
