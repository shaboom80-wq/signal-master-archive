"""Signal Registry & Ingest Adapter v0.1. Standard library; manifests only.

python3 signal_registry_v01.py --db REGISTRY.sqlite --collector COLLECTOR.json --inspector INSPECTOR.json
"""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path, PurePosixPath
import re
import sqlite3
import sys
import uuid


SCHEMA_VERSION = 1
APPLICATION_ID = 0x53475231  # SGR1; distinguishes this registry from other SQLite files.
MAX_MANIFEST_BYTES = 32 * 1024 * 1024
COLLECTOR_FIELDS = ('category', 'classification_reason', 'classification_evidence',
                    'classification_verification', 'analysis_status', 'errors')
SCHEMA = (
    '''CREATE TABLE ingest_runs (
        ingest_run_id TEXT NOT NULL PRIMARY KEY,
        batch_id TEXT NOT NULL,
        collector_sha256 TEXT NOT NULL,
        inspector_sha256 TEXT NOT NULL,
        collector_path TEXT NOT NULL,
        inspector_path TEXT NOT NULL,
        collector_manifest BLOB NOT NULL,
        inspector_manifest BLOB NOT NULL,
        ingested_at TEXT NOT NULL,
        UNIQUE (collector_sha256, inspector_sha256))''',
    '''CREATE TABLE documents (
        document_id TEXT NOT NULL PRIMARY KEY,
        batch_id TEXT NOT NULL,
        relative_path TEXT NOT NULL,
        record_kind TEXT NOT NULL CHECK (record_kind IN ('source', 'provenance')),
        content_sha256 TEXT NOT NULL CHECK (length(content_sha256) = 64
            AND content_sha256 NOT GLOB '*[^0-9a-f]*'),
        external_document_id TEXT,
        provenance_sidecar_id TEXT REFERENCES documents(document_id) DEFERRABLE INITIALLY DEFERRED,
        provenance_status TEXT NOT NULL CHECK (provenance_status IN ('absent', 'examined', 'unavailable')),
        UNIQUE (batch_id, relative_path),
        CHECK (provenance_sidecar_id IS NULL OR provenance_sidecar_id <> document_id),
        CHECK (record_kind = 'source' OR provenance_sidecar_id IS NULL))''',
    '''CREATE TABLE vocabulary (
        vocabulary_id TEXT NOT NULL PRIMARY KEY,
        namespace TEXT NOT NULL,
        label TEXT NOT NULL,
        UNIQUE (namespace, label))''',
    '''CREATE TABLE tag_assertions (
        assertion_id TEXT NOT NULL PRIMARY KEY,
        ingest_run_id TEXT NOT NULL REFERENCES ingest_runs(ingest_run_id),
        document_id TEXT NOT NULL REFERENCES documents(document_id),
        vocabulary_id TEXT NOT NULL REFERENCES vocabulary(vocabulary_id),
        producer TEXT NOT NULL CHECK (producer IN ('collector', 'inspector')),
        assertion_status TEXT NOT NULL CHECK (assertion_status = 'legacy_unreviewed'),
        finding_json TEXT NOT NULL,
        UNIQUE (ingest_run_id, document_id, producer))''',
)


def stable_id(kind, *parts):
    payload = json.dumps(['signal-registry-v1', kind, *parts], ensure_ascii=True, separators=(',', ':'))
    return str(uuid.uuid5(uuid.NAMESPACE_URL, payload))


def finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError('Nonfinite JSON number: ' + value)
    return number


def reject_constant(value):
    raise ValueError('Invalid JSON constant: ' + value)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON object key: ' + key)
        result[key] = value
    return result


def json_text(value):
    return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(',', ':'))


def read_manifest(path):
    with path.open('rb') as source:
        raw = source.read(MAX_MANIFEST_BYTES + 1)
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ValueError(f'{path}: manifest exceeds 32 MiB')
    value = json.loads(raw.decode('utf-8-sig'), parse_float=finite_float,
                       parse_constant=reject_constant, object_pairs_hook=unique_object)
    if not isinstance(value, dict):
        raise ValueError(f'{path}: manifest must be an object')
    json_text(value)  # Reject unserializable/deep input before opening the database.
    return value, raw, hashlib.sha256(raw).hexdigest()


def relative_path(value):
    if not isinstance(value, str) or not value or '\\' in value or '\x00' in value:
        raise ValueError('Invalid relative file identity')
    path = PurePosixPath(value)
    if (path.is_absolute() or Path(value).drive or '..' in path.parts
            or path.as_posix() != value or value == '.'):
        raise ValueError('Unsafe or noncanonical relative file identity: ' + value)
    return value


def text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(label + ' must be a nonempty string')
    return value


def sha(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9a-fA-F]{64}', value):
        raise ValueError('Invalid SHA-256 value')
    return value.lower()


def index_records(records, label):
    if not isinstance(records, list):
        raise ValueError(label + ' files must be a list')
    result = {}
    for record in records:
        if not isinstance(record, dict):
            raise ValueError(label + ' file record must be an object')
        relative = relative_path(record.get('relative_path'))
        if relative in result:
            raise ValueError(label + ' duplicate relative path: ' + relative)
        result[relative] = record
    return result


def path_set(values, label):
    if not isinstance(values, list):
        raise ValueError(label + ' must be a list')
    paths = [relative_path(value) for value in values]
    if len(paths) != len(set(paths)):
        raise ValueError(label + ' contains duplicate identities')
    return set(paths)


def metadata_identity(value):
    if not isinstance(value, dict):
        raise ValueError('Examined provenance must contain a metadata object')
    for field in ('document_id', 'title', 'source_url'):
        text(value.get(field), 'Provenance ' + field)
    return value['document_id']


def prepare_import(collector, inspector, collector_hash, inspector_hash):
    if (collector.get('tool') != "Shane's Clerical Chaos Collector"
            or collector.get('version') != '0.1' or type(collector.get('report_version')) is not int
            or collector['report_version'] != 2 or collector.get('mode') != 'collect'):
        raise ValueError('Unsupported Collector schema/version (expected v0.1, report_version 2, collect)')
    if (inspector.get('tool') != 'The Signal Inspector' or inspector.get('version') != '0.1'
            or type(inspector.get('report_version')) is not int or inspector['report_version'] != 1):
        raise ValueError('Unsupported Inspector schema/version (expected v0.1, report_version 1)')
    batch = text(collector.get('batch_name'), 'Collector batch_name')
    source_batch = inspector.get('source_batch')
    if (not isinstance(source_batch, dict) or source_batch.get('batch_name') != batch
            or source_batch.get('collector_manifest_unchanged') is not True
            or sha(source_batch.get('collector_manifest_sha256')) != collector_hash):
        raise ValueError('Batch identity, Collector manifest hash, or manifest stability mismatch')
    batch_path = text(collector.get('staging_run_directory'), 'Collector staging batch')
    inbox_path = text(collector.get('input_root'), 'Collector input root')
    if (batch_path != source_batch.get('path') or PurePosixPath(batch_path).name != batch
            or source_batch.get('collector_manifest') != str(PurePosixPath(batch_path) / 'manifest.json')):
        raise ValueError('Collector and Inspector batch paths disagree')
    collected = index_records(collector.get('files'), 'Collector')
    inspected = index_records(inspector.get('files'), 'Inspector')
    selected, omitted = set(), set()
    for relative, record in collected.items():
        if not isinstance(record.get('staging'), dict):
            raise ValueError(relative + ': missing staging result')
        (omitted if record['staging'].get('status') == 'not_selected' else selected).add(relative)
    if selected != path_set(collector.get('collected_paths'), 'Collector collected_paths'):
        raise ValueError('Collector selected record identities are inconsistent')
    if omitted != path_set(inspector.get('not_selected_by_collector'), 'Inspector omitted paths'):
        raise ValueError('Collector and Inspector omitted identities disagree')
    if selected != set(inspected):
        raise ValueError('File identities disagree; missing Inspector paths: '
                         + repr(sorted(selected - set(inspected))) + '; unexpected Inspector paths: '
                         + repr(sorted(set(inspected) - selected)))
    rows = {}
    run_id = stable_id('ingest', collector_hash, inspector_hash)
    for relative in sorted(selected):
        original, independent = collected[relative], inspected[relative]
        stage, integrity = original['staging'], independent.get('integrity')
        if stage.get('status') != 'verified' or not isinstance(integrity, dict) or integrity.get('status') != 'verified':
            raise ValueError(relative + ': ingestion requires verified recorded staging and Inspector integrity')
        digest = sha(original.get('sha256'))
        if any(sha(value) != digest for value in (stage.get('sha256'), integrity.get('expected_sha256'),
                                                 integrity.get('actual_sha256'))):
            raise ValueError(relative + ': recorded integrity hashes disagree')
        size = original.get('size_bytes')
        if type(size) is not int or size < 0 or type(integrity.get('size_bytes')) is not int or integrity['size_bytes'] != size:
            raise ValueError(relative + ': recorded sizes disagree')
        if (text(stage.get('destination'), 'Staged path') != independent.get('staged_path')
                or stage['destination'] != str(PurePosixPath(batch_path) / 'files' / relative)
                or text(original.get('source_path'), 'Original path') != independent.get('original_source_path')
                or original['source_path'] != str(PurePosixPath(inbox_path) / relative)
                or original.get('filename') != PurePosixPath(relative).name):
            raise ValueError(relative + ': inconsistent source/staged file identity')
        snapshot = {key: original.get(key) for key in COLLECTOR_FIELDS}
        if independent.get('collector_findings') != snapshot:
            raise ValueError(relative + ': Inspector Collector snapshot differs from supplied Collector')
        own = independent.get('inspector_classification')
        if not isinstance(own, dict) or not isinstance(independent.get('content'), dict):
            raise ValueError(relative + ': missing Inspector classification/content result')
        text(original.get('category'), 'Collector legacy category')
        text(own.get('category'), 'Inspector legacy category')
        if not isinstance(original.get('classification_evidence'), list) or not isinstance(own.get('evidence'), list):
            raise ValueError(relative + ': missing classification evidence lists')
        for field in ('status', 'reason', 'confidence'):
            text(own.get(field), 'Inspector ' + field)
        rows[relative] = {'document_id': stable_id('document', batch, relative), 'batch_id': batch,
                         'relative_path': relative, 'record_kind': 'provenance' if relative.endswith('.source.json') else 'source',
                         'content_sha256': digest, 'external_document_id': None,
                         'provenance_sidecar_id': None, 'provenance_status': 'absent',
                         'collector': original, 'inspector': independent}
    for relative, row in rows.items():
        independent = row['inspector']
        content = independent['content']
        if row['record_kind'] == 'provenance':
            if content.get('status') == 'examined':
                row['external_document_id'] = metadata_identity(content.get('provenance'))
                row['provenance_status'] = 'examined'
            else:
                row['provenance_status'] = 'unavailable'
            continue
        companion = str(PurePosixPath(relative).with_suffix('.source.json'))
        provenance = independent.get('provenance')
        if companion not in rows:
            if provenance is not None and (not isinstance(provenance, dict) or provenance.get('status') != 'absent'):
                raise ValueError(relative + ': referenced provenance record is missing')
            continue
        if not isinstance(provenance, dict) or provenance.get('relative_path') != companion:
            raise ValueError(relative + ': inconsistent provenance relationship')
        row['provenance_sidecar_id'] = rows[companion]['document_id']
        if provenance.get('status') == 'examined':
            side_content = rows[companion]['inspector']['content']
            if (side_content.get('status') != 'examined'
                    or provenance.get('metadata') != side_content.get('provenance')
                    or sha(provenance.get('sha256')) != rows[companion]['content_sha256']):
                raise ValueError(relative + ': provenance examination/hash claims disagree')
            original = row['collector']
            metadata_json = json.dumps(provenance.get('metadata'), sort_keys=True, allow_nan=False)
            if (original.get('metadata_status') != 'parsed'
                    or original.get('metadata_path') != rows[companion]['collector']['source_path']
                    or sha(original.get('metadata_sha256')) != rows[companion]['content_sha256']
                    or json.dumps(original.get('source_metadata'), sort_keys=True, allow_nan=False) != metadata_json
                    or json.dumps(side_content.get('provenance'), sort_keys=True, allow_nan=False) != metadata_json):
                raise ValueError(relative + ': Collector provenance metadata content/path/hash/status conflicts with Inspector/sidecar')
            row['external_document_id'] = metadata_identity(provenance.get('metadata'))
            row['provenance_status'] = 'examined'
        elif provenance.get('status') == 'unavailable':
            row['provenance_status'] = 'unavailable'
        else:
            raise ValueError(relative + ': invalid provenance status')
    return batch, run_id, rows


def initialize_schema(connection):
    version = connection.execute('PRAGMA user_version').fetchone()[0]
    application = connection.execute('PRAGMA application_id').fetchone()[0]
    tables = {row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")}
    objects = connection.execute('SELECT COUNT(*) FROM sqlite_master').fetchone()[0]
    if version == 0 and application == 0 and objects == 0:
        for statement in SCHEMA:
            connection.execute(statement)
        connection.execute(f'PRAGMA application_id = {APPLICATION_ID}')
        connection.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')
    elif (version != SCHEMA_VERSION or application != APPLICATION_ID
          or tables != {'documents', 'vocabulary', 'tag_assertions', 'ingest_runs'}):
        raise ValueError('Unsupported or incompatible registry schema/version; no migrations are performed')


def save_import(connection, batch, run_id, rows, collector_info, inspector_info):
    collector_path, collector_raw, collector_hash = collector_info
    inspector_path, inspector_raw, inspector_hash = inspector_info
    if connection.execute('SELECT 1 FROM ingest_runs WHERE ingest_run_id = ?', (run_id,)).fetchone():
        return {'ingest_run_id': run_id, 'already_ingested': True, 'documents': len(rows), 'new_documents': 0}
    connection.execute('''INSERT INTO ingest_runs
        (ingest_run_id, batch_id, collector_sha256, inspector_sha256, collector_path,
         inspector_path, collector_manifest, inspector_manifest, ingested_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''',
        (run_id, batch, collector_hash, inspector_hash, str(collector_path), str(inspector_path),
         collector_raw, inspector_raw, datetime.now(timezone.utc).isoformat()))
    new_documents = 0
    columns = ('document_id', 'batch_id', 'relative_path', 'record_kind', 'content_sha256',
               'external_document_id', 'provenance_sidecar_id', 'provenance_status')
    for row in rows.values():
        values = tuple(row[column] for column in columns)
        existing = connection.execute('SELECT ' + ', '.join(columns) + ' FROM documents WHERE document_id = ?',
                                      (row['document_id'],)).fetchone()
        if existing is None:
            connection.execute('INSERT INTO documents (' + ', '.join(columns) + ') VALUES (?, ?, ?, ?, ?, ?, ?, ?)', values)
            new_documents += 1
        elif tuple(existing) != values:
            raise ValueError('Existing document identity has conflicting content/provenance: ' + row['relative_path'])
        for producer in ('collector', 'inspector'):
            finding = row[producer]
            label = finding['category'] if producer == 'collector' else finding['inspector_classification']['category']
            namespace = 'legacy/' + producer
            vocabulary_id = stable_id('vocabulary', namespace, label)
            connection.execute('INSERT INTO vocabulary (vocabulary_id, namespace, label) VALUES (?, ?, ?) '
                               'ON CONFLICT (namespace, label) DO NOTHING', (vocabulary_id, namespace, label))
            connection.execute('''INSERT INTO tag_assertions
                (assertion_id, ingest_run_id, document_id, vocabulary_id, producer, assertion_status, finding_json)
                VALUES (?, ?, ?, ?, ?, 'legacy_unreviewed', ?)''',
                (stable_id('assertion', run_id, row['document_id'], producer), run_id, row['document_id'],
                 vocabulary_id, producer, json_text(finding)))
    return {'ingest_run_id': run_id, 'already_ingested': False, 'documents': len(rows), 'new_documents': new_documents}


def ingest(database, collector_path, inspector_path):
    database = Path(database).resolve()
    collector_path, inspector_path = Path(collector_path).resolve(), Path(inspector_path).resolve()
    collector, collector_raw, collector_hash = read_manifest(collector_path)
    inspector, inspector_raw, inspector_hash = read_manifest(inspector_path)
    batch, run_id, rows = prepare_import(collector, inspector, collector_hash, inspector_hash)
    protected = [collector_path, inspector_path]
    for key in ('input_root', 'backup_root', 'staging_root', 'staging_run_directory'):
        if isinstance(collector.get(key), str):
            protected.append(Path(collector[key]).resolve())
    if any(database == path or path in database.parents or database in path.parents for path in protected):
        raise ValueError('Registry must be separate from input manifests, Inbox, staging and Backup Bin')
    with closing(sqlite3.connect(str(database))) as connection, connection:
        connection.execute('PRAGMA foreign_keys = ON')
        connection.execute('BEGIN IMMEDIATE')
        initialize_schema(connection)
        return save_import(connection, batch, run_id, rows,
                           (collector_path, collector_raw, collector_hash),
                           (inspector_path, inspector_raw, inspector_hash))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, required=True)
    parser.add_argument('--collector', type=Path, required=True)
    parser.add_argument('--inspector', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = ingest(args.db, args.collector, args.inspector)
        print(json.dumps(result))
        return 0
    except (OSError, ValueError, sqlite3.Error, RecursionError) as exc:
        print(f'Error: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
