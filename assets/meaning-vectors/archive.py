"""Portable, version-checked local archive for the global approved meaning vectors."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from eidos.hlm.embedding import DIMENSIONS, EMBEDDING_VERSION, MODEL_ID, MODEL_REVISION, validated_embedding
from eidos.paths import ONTOLOGY_CATALOG_ROOT
from eidos.pdm.meaning_catalog import load_approved_catalog

FORMAT = 'eidos-approved-meaning-vectors-jsonl-gzip-v1'


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8') + b'\n'


def contract():
    catalog = load_approved_catalog(ONTOLOGY_CATALOG_ROOT)
    expected = {m.production_id: m.definition_sha256 for m in catalog.meanings}
    if len(expected) != 10800:
        raise ValueError('Approved catalog must contain 10,800 unique meanings')
    identity = hashlib.sha256(json.dumps(sorted(expected.items()), separators=(',', ':')).encode()).hexdigest()
    return expected, dict(format=FORMAT, map_version=catalog.map_version, map_contract_sha256=catalog.map_contract_sha256,
                          model_id=MODEL_ID, model_revision=MODEL_REVISION, embedding_version=EMBEDDING_VERSION,
                          dimensions=DIMENSIONS, expected_rows=len(expected), identity_sha256=identity)


def checked_row(row, expected, meta):
    if set(row) != {'meaning_id', 'map_version', 'model_revision', 'definition_sha256', 'embedding'}:
        raise ValueError('Unexpected catalog row fields')
    if (expected.get(row['meaning_id']) != row['definition_sha256'] or row['meaning_id'] not in expected
            or row['map_version'] != meta['map_version'] or row['model_revision'] != meta['model_revision']):
        raise ValueError('Catalog row identity mismatch')
    row = dict(row)
    row['embedding'] = validated_embedding(row['embedding'])
    return row


def read_archive(path, *, require_complete=True):
    expected, contract_meta = contract()
    rows, digest = {}, hashlib.sha256()
    with gzip.open(path, 'rb') as handle:
        meta = json.loads(handle.readline())
        if any(meta.get(k) != v for k, v in contract_meta.items()):
            raise ValueError('Archive model/map/definition contract mismatch')
        for line in handle:
            digest.update(line)
            row = checked_row(json.loads(line), expected, contract_meta)
            mid = row['meaning_id']
            if mid in rows:
                raise ValueError('Duplicate archived meaning')
            rows[mid] = row
    complete = rows.keys() == expected.keys()
    if (meta.get('rows') != len(rows) or meta.get('rows_sha256') != digest.hexdigest()
            or meta.get('complete') is not complete or not rows or require_complete and not complete):
        raise ValueError('Archive digest, row count, or completeness mismatch')
    return meta, rows


def local_engine():
    url = make_url(os.environ['EIDOS_DATABASE_URL'])
    if url.host not in ('127.0.0.1', 'localhost', '::1') or url.get_backend_name() != 'postgresql' or not url.database:
        raise ValueError('Only an explicitly configured local PostgreSQL target is supported')
    return create_engine(url, pool_pre_ping=True)


def db_rows(connection, meta):
    query = text('SELECT meaning_id,map_version,model_revision,definition_sha256,embedding::text AS embedding '
                 'FROM public.eidos_meaning_vectors WHERE map_version=:map AND model_revision=:rev ORDER BY meaning_id')
    return [dict(r, embedding=json.loads(r['embedding'])) for r in connection.execute(query, {'map':meta['map_version'],'rev':meta['model_revision']}).mappings()]


def export_archive(engine, path):
    expected, base = contract()
    with engine.connect() as connection:
        rows = [checked_row(r, expected, base) for r in db_rows(connection, base)]
    if len(rows) != len(expected) or {r['meaning_id'] for r in rows} != expected.keys():
        raise ValueError('Export refused: catalog is incomplete')
    lines = [canonical(r) for r in rows]
    meta = dict(base, rows=len(rows), complete=True, created_at=datetime.now(timezone.utc).isoformat(),
                rows_sha256=hashlib.sha256(b''.join(lines)).hexdigest())
    if path.exists():
        old, _ = read_archive(path)
        if old['rows_sha256'] == meta['rows_sha256']:
            return len(rows)
        raise ValueError('Existing archive differs; refusing overwrite')
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.catalog-', suffix='.tmp', dir=path.parent); os.close(fd)
    try:
        with gzip.open(name, 'wb', compresslevel=3) as handle:
            handle.write(canonical(meta)); handle.writelines(lines)
        read_archive(name)
        os.link(name, path)  # atomic no-overwrite publication in the same directory
    finally:
        os.unlink(name)
    return len(rows)


def restore_archive(engine, path):
    meta, rows = read_archive(path)
    expected, base = contract()
    with engine.begin() as connection:
        existing = {r['meaning_id']:checked_row(r, expected, base) for r in db_rows(connection, meta)}
        if any(rows[k] != v for k, v in existing.items()):
            raise ValueError('Existing catalog vectors conflict; restore refused')
        missing = [dict(r, embedding='['+','.join(format(v,'.17g') for v in r['embedding'])+']') for k,r in rows.items() if k not in existing]
        if missing:
            inserted = connection.execute(text('INSERT INTO public.eidos_meaning_vectors (meaning_id,map_version,model_revision,definition_sha256,embedding) '
                'VALUES (:meaning_id,:map_version,:model_revision,:definition_sha256,CAST(:embedding AS vector(1024))) '
                'ON CONFLICT (meaning_id,map_version,model_revision) DO NOTHING'), missing)
            if inserted.rowcount != len(missing):
                raise RuntimeError('Concurrent vector write; transaction rolled back')
        verified = {r['meaning_id']:checked_row(r, expected, base) for r in db_rows(connection, meta)}
        if verified != rows:
            raise RuntimeError('Restore readback mismatch; transaction rolled back')
    return len(missing), len(existing)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('verify', 'export', 'restore'))
    parser.add_argument('path', type=Path)
    parser.add_argument('--allow-partial', action='store_true', help='verify an incomplete checkpoint only')
    args = parser.parse_args()
    if args.operation == 'verify':
        meta, rows = read_archive(args.path, require_complete=not args.allow_partial)
        print(f'verified={len(rows)} complete={meta["complete"]}')
        return
    if args.allow_partial:
        parser.error('--allow-partial is valid for verify only')
    engine = local_engine()
    try:
        if args.operation == 'export':
            print(f'exported={export_archive(engine,args.path)}')
        else:
            inserted, reused = restore_archive(engine,args.path)
            print(f'restored={inserted} reused={reused}')
    finally:
        engine.dispose()


if __name__ == '__main__':
    main()
