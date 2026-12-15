"""Synthetic Registry regression checks. Not run during implementation.

When authorized: python3 -B -m unittest -v test_signal_registry_v01
No real pilot, staging files or existing registries are used.
"""

from contextlib import closing
import copy
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import signal_registry_v01 as registry


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='signal-registry-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = self.root / 'registry.sqlite'
        self.collector_path = self.root / 'collector.json'
        self.inspector_path = self.root / 'inspector.json'
        self.make_pair()

    def make_pair(self, batch='batch-001'):
        batch_path = self.root / 'staging' / batch
        self.collector = {'tool': "Shane's Clerical Chaos Collector", 'version': '0.1',
            'report_version': 2, 'mode': 'collect', 'batch_name': batch,
            'input_root': str(self.root / 'inbox'), 'backup_root': str(self.root / 'backups'),
            'staging_root': str(self.root / 'staging'), 'staging_run_directory': str(batch_path),
            'files': [], 'collected_paths': [], 'status': 'complete', 'errors': []}
        self.inspector = {'tool': 'The Signal Inspector', 'version': '0.1', 'report_version': 1,
            'source_batch': {'path': str(batch_path), 'batch_name': batch,
                'collector_manifest': str(batch_path / 'manifest.json'),
                'collector_manifest_sha256': '', 'collector_manifest_unchanged': True},
            'files': [], 'not_selected_by_collector': [], 'errors': [], 'relationships': [],
            'status': 'completed_with_review'}
        # Ten source documents plus ten distinct provenance file records.
        for number in range(1, 11):
            base = f'pilot-{number:02}/document'
            relative, sidecar = base + '.txt', base + '.source.json'
            metadata = {'document_id': f'external-{number}', 'title': f'Original {number}\n',
                        'source_url': f'https://example.invalid/{number}', 'extra': {'keep': True}}
            metadata_bytes = json.dumps(metadata).encode()
            side_hash = hashlib.sha256(metadata_bytes).hexdigest()
            for path, body, is_sidecar in ((relative, b'Identical bytes in distinct files\r\n', False),
                                         (sidecar, metadata_bytes, True)):
                digest = hashlib.sha256(body).hexdigest()
                source_path = str(self.root / 'inbox' / path)
                staged_path = str(batch_path / 'files' / path)
                original = {'relative_path': path, 'filename': Path(path).name,
                    'source_path': source_path, 'size_bytes': len(body), 'sha256': digest,
                    'category': 'AI', 'classification_reason': 'Collector original',
                    'classification_evidence': [{'pattern': 'original', 'matched_text': 'original'}],
                    'classification_verification': 'not_independently_verified',
                    'analysis_status': 'analyzed', 'errors': [],
                    'source_metadata': None if is_sidecar else copy.deepcopy(metadata),
                    'metadata_path': None if is_sidecar else str(self.root / 'inbox' / sidecar),
                    'metadata_sha256': None if is_sidecar else side_hash,
                    'metadata_status': 'absent' if is_sidecar else 'parsed',
                    'staging': {'status': 'verified', 'destination': staged_path, 'sha256': digest}}
                independent = {'relative_path': path, 'original_source_path': source_path,
                    'staged_path': staged_path,
                    'integrity': {'status': 'verified', 'expected_sha256': digest,
                                  'actual_sha256': digest, 'size_bytes': len(body)},
                    'content': {'status': 'examined', 'format': 'JSON' if is_sidecar else 'utf-8 text'},
                    'inspector_classification': {'category': 'OTHER' if is_sidecar else 'NEEDS_REVIEW',
                        'status': 'classified' if is_sidecar else 'insufficient_evidence',
                        'reason': 'Inspector independent finding', 'confidence': 'limited',
                        'evidence': [{'terms': ['different', 'evidence']}], 'correctness_verified': False},
                    'collector_findings': {key: copy.deepcopy(original[key]) for key in registry.COLLECTOR_FIELDS},
                    'comparison': {'outcome': 'not_applicable_provenance' if is_sidecar else 'insufficient_evidence'},
                    'human_review_required': not is_sidecar, 'errors': [], 'provenance': None}
                if is_sidecar:
                    independent['content']['provenance'] = metadata
                else:
                    independent['provenance'] = {'status': 'examined', 'relative_path': sidecar,
                                                'sha256': side_hash, 'metadata': metadata}
                self.collector['files'].append(original)
                self.collector['collected_paths'].append(path)
                self.inspector['files'].append(independent)

    def seal(self):
        raw = json.dumps(self.collector, ensure_ascii=True).encode('utf-8')
        self.collector_path.write_bytes(raw)
        self.inspector['source_batch']['collector_manifest_sha256'] = hashlib.sha256(raw).hexdigest()
        self.inspector_path.write_text(json.dumps(self.inspector), encoding='utf-8')

    def ingest(self):
        return registry.ingest(self.db, self.collector_path, self.inspector_path)

    def counts(self):
        with closing(sqlite3.connect(self.db)) as connection:
            return {table: connection.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0]
                    for table in ('documents', 'vocabulary', 'tag_assertions', 'ingest_runs')}

    def test_initial_twenty_records_and_schema_version(self):
        self.seal()
        result = self.ingest()
        self.assertEqual(result['new_documents'], 20)
        self.assertEqual(self.counts(), {'documents': 20, 'vocabulary': 3, 'tag_assertions': 40, 'ingest_runs': 1})
        with closing(sqlite3.connect(self.db)) as connection:
            self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], 1)
            self.assertEqual(connection.execute('PRAGMA foreign_key_check').fetchall(), [])
            raw, = connection.execute('SELECT collector_manifest FROM ingest_runs').fetchone()
            self.assertEqual(raw, self.collector_path.read_bytes())

    def test_repeated_ingestion_and_relocated_input_manifests_are_idempotent(self):
        self.seal()
        first = self.ingest()
        before = self.counts()
        second = self.ingest()
        self.assertEqual(first['ingest_run_id'], second['ingest_run_id'])
        self.assertTrue(second['already_ingested'])
        self.assertEqual(before, self.counts())
        alternate = self.root / 'alternate-collector.json'
        alternate.write_bytes(self.collector_path.read_bytes())
        self.assertTrue(registry.ingest(self.db, alternate, self.inspector_path)['already_ingested'])
        self.assertEqual(before, self.counts())

    def test_identical_bytes_have_distinct_stable_file_identities(self):
        self.seal()
        self.ingest()
        with closing(sqlite3.connect(self.db)) as connection:
            records = connection.execute("SELECT document_id, relative_path, content_sha256 FROM documents WHERE record_kind='source'").fetchall()
        self.assertEqual(len({record[0] for record in records}), 10)
        self.assertEqual(len({record[2] for record in records}), 1)
        for document_id, relative, _ in records:
            self.assertEqual(document_id, registry.stable_id('document', 'batch-001', relative))

    def test_independent_findings_and_uncertainty_remain_legacy(self):
        self.seal()
        self.ingest()
        with closing(sqlite3.connect(self.db)) as connection:
            findings = {producer: json.loads(value) for producer, value in connection.execute(
                'SELECT producer, finding_json FROM tag_assertions WHERE document_id = ?',
                (registry.stable_id('document', 'batch-001', 'pilot-01/document.txt'),))}
            statuses = connection.execute('SELECT DISTINCT assertion_status FROM tag_assertions').fetchall()
            namespaces = {row[0] for row in connection.execute('SELECT namespace FROM vocabulary')}
        self.assertEqual(findings['collector'], self.collector['files'][0])
        self.assertEqual(findings['inspector'], self.inspector['files'][0])
        self.assertEqual(statuses, [('legacy_unreviewed',)])
        self.assertEqual(namespaces, {'legacy/collector', 'legacy/inspector'})

    def test_provenance_relationships_and_external_ids_are_separate(self):
        self.seal()
        self.ingest()
        with closing(sqlite3.connect(self.db)) as connection:
            links = connection.execute('''SELECT d.document_id, d.external_document_id, p.document_id,
                p.record_kind, p.relative_path FROM documents d JOIN documents p
                ON p.document_id=d.provenance_sidecar_id''').fetchall()
        self.assertEqual(len(links), 10)
        for internal, external, sidecar_id, kind, relative in links:
            self.assertNotEqual(internal, external)
            self.assertNotEqual(internal, sidecar_id)
            self.assertEqual(kind, 'provenance')
            self.assertTrue(relative.endswith('.source.json'))

    def test_collector_provenance_conflicts_are_rejected_before_database_access(self):
        for problem in ('content', 'nested_type', 'path', 'hash', 'status',
                        'missing_content', 'missing_path', 'missing_hash', 'missing_status'):
            with self.subTest(problem=problem):
                self.make_pair()
                original = self.collector['files'][0]
                if problem == 'content':
                    original['source_metadata']['extra']['keep'] = False
                elif problem == 'nested_type':
                    original['source_metadata']['extra']['keep'] = 1
                elif problem == 'path':
                    original['metadata_path'] = self.inspector['files'][1]['staged_path']
                elif problem == 'hash':
                    original['metadata_sha256'] = '0' * 64
                elif problem == 'status':
                    original['metadata_status'] = 'invalid'
                else:
                    field = {'missing_content': 'source_metadata', 'missing_path': 'metadata_path',
                             'missing_hash': 'metadata_sha256', 'missing_status': 'metadata_status'}[problem]
                    del original[field]
                self.seal()  # Keep the manifest binding valid so this isolates provenance checks.
                with patch.object(registry.sqlite3, 'connect') as connect:
                    with self.assertRaises(ValueError):
                        self.ingest()
                    connect.assert_not_called()
                self.assertFalse(self.db.exists())

    def test_provenance_conflict_preserves_existing_registry_without_opening_it(self):
        self.seal()
        self.ingest()
        before = self.db.read_bytes()
        self.collector['files'][0]['source_metadata']['title'] = 'Conflicting title'
        self.seal()
        with patch.object(registry.sqlite3, 'connect') as connect:
            with self.assertRaises(ValueError):
                self.ingest()
            connect.assert_not_called()
        self.assertEqual(self.db.read_bytes(), before)

    def test_missing_and_unavailable_provenance_remain_importable(self):
        for status in ('absent', 'unavailable'):
            with self.subTest(status=status):
                self.make_pair()
                original, independent = self.collector['files'][0], self.inspector['files'][0]
                original.update(source_metadata=None, metadata_sha256=None,
                                metadata_status='absent' if status == 'absent' else 'invalid')
                if status == 'absent':
                    original['metadata_path'] = None
                    self.collector['files'].pop(1)
                    omitted = self.collector['collected_paths'].pop(1)
                    self.inspector['files'].pop(1)
                    independent['provenance'] = {'status': 'absent', 'expected_relative_path': omitted}
                else:
                    independent['provenance'] = {'status': 'unavailable', 'relative_path':
                                                 self.collector['files'][1]['relative_path']}
                    self.inspector['files'][1]['content'] = {'status': 'malformed_content', 'reason': 'Invalid metadata'}
                self.seal()
                database = self.root / (status + '.sqlite')
                registry.ingest(database, self.collector_path, self.inspector_path)
                with closing(sqlite3.connect(database)) as connection:
                    row = connection.execute('''SELECT external_document_id, provenance_status, provenance_sidecar_id
                        FROM documents WHERE relative_path = ?''', ('pilot-01/document.txt',)).fetchone()
                self.assertIsNone(row[0])
                self.assertEqual(row[1], status)
                self.assertEqual(row[2] is None, status == 'absent')

    def test_missing_duplicate_and_inconsistent_identities_are_rejected(self):
        for problem in ('missing', 'duplicate', 'collector_duplicate', 'relative', 'path', 'snapshot', 'sidecar', 'collected'):
            with self.subTest(problem=problem):
                self.make_pair()
                if problem == 'missing':
                    self.inspector['files'].pop()
                elif problem == 'duplicate':
                    self.inspector['files'].append(copy.deepcopy(self.inspector['files'][0]))
                elif problem == 'collector_duplicate':
                    self.collector['files'].append(copy.deepcopy(self.collector['files'][0]))
                elif problem == 'relative':
                    self.inspector['files'][0]['relative_path'] = '../escape.txt'
                elif problem == 'path':
                    self.inspector['files'][0]['staged_path'] = '/different/file.txt'
                elif problem == 'snapshot':
                    self.inspector['files'][0]['collector_findings']['category'] = 'Hardware'
                elif problem == 'sidecar':
                    self.inspector['files'][0]['provenance']['relative_path'] = 'wrong.source.json'
                else:
                    self.collector['collected_paths'].append(self.collector['collected_paths'][0])
                self.seal()
                with self.assertRaises(ValueError):
                    self.ingest()
                self.assertFalse(self.db.exists())

    def test_hash_batch_stability_and_integrity_failures_are_rejected(self):
        for problem in ('manifest_hash', 'batch', 'stability', 'failed', 'collector_failed', 'actual_hash', 'size'):
            with self.subTest(problem=problem):
                self.make_pair()
                if problem == 'batch':
                    self.inspector['source_batch']['batch_name'] = 'wrong'
                elif problem == 'stability':
                    self.inspector['source_batch']['collector_manifest_unchanged'] = False
                elif problem == 'failed':
                    self.inspector['files'][0]['integrity']['status'] = 'hash_or_size_mismatch'
                elif problem == 'collector_failed':
                    self.collector['files'][0]['staging']['status'] = 'failed'
                elif problem == 'actual_hash':
                    self.inspector['files'][0]['integrity']['actual_sha256'] = '0' * 64
                elif problem == 'size':
                    self.inspector['files'][0]['integrity']['size_bytes'] += 1
                self.seal()
                if problem == 'manifest_hash':
                    self.collector_path.write_bytes(self.collector_path.read_bytes() + b'\n')
                with self.assertRaises(ValueError):
                    self.ingest()
                self.assertFalse(self.db.exists())

    def test_failed_insert_rolls_back_entire_new_run(self):
        self.seal()
        self.ingest()
        before = self.counts()
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute('''CREATE TRIGGER fail_inspector BEFORE INSERT ON tag_assertions
                WHEN NEW.producer='inspector' BEGIN SELECT RAISE(ABORT, 'forced insertion failure'); END''')
        self.make_pair('batch-002')
        self.seal()
        with self.assertRaises(sqlite3.IntegrityError):
            self.ingest()
        self.assertEqual(self.counts(), before)

    def test_conflicting_existing_document_does_not_partially_update_registry(self):
        self.seal()
        self.ingest()
        # A new Inspector report is retained as history if document identities do not change.
        self.inspector['files'][0]['inspector_classification']['reason'] = 'Revised independent reasoning'
        self.seal()
        self.ingest()
        self.assertEqual(self.counts()['documents'], 20)
        self.assertEqual(self.counts()['ingest_runs'], 2)
        before = self.counts()
        original, independent = self.collector['files'][0], self.inspector['files'][0]
        original['sha256'] = original['staging']['sha256'] = 'a' * 64
        independent['integrity']['expected_sha256'] = independent['integrity']['actual_sha256'] = 'a' * 64
        self.seal()
        with self.assertRaises(ValueError):
            self.ingest()
        self.assertEqual(self.counts(), before)

    def test_malformed_json_and_unsupported_manifest_versions(self):
        for raw in (b'{broken', b'{"duplicate": 1, "duplicate": 2}', b'{"number": [1e999]}'):
            self.seal()
            self.collector_path.write_bytes(raw)
            with self.assertRaises(ValueError):
                self.ingest()
            self.assertFalse(self.db.exists())
        for producer in ('collector', 'inspector'):
            self.make_pair()
            getattr(self, producer)['report_version'] = 999
            self.seal()
            with self.assertRaises(ValueError):
                self.ingest()
            self.assertFalse(self.db.exists())

    def test_unsupported_database_version_is_unchanged(self):
        self.seal()
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute('PRAGMA user_version = 999')
        before = self.db.read_bytes()
        with self.assertRaises(ValueError):
            self.ingest()
        self.assertEqual(self.db.read_bytes(), before)

    def test_deferred_content_is_not_promoted_or_rejected_for_deferral_alone(self):
        self.inspector['files'][0]['content'] = {'status': 'analysis_deferred', 'reason': 'Unsupported format'}
        self.inspector['files'][0]['inspector_classification'].update(
            status='analysis_deferred', category='NEEDS_REVIEW', confidence='none')
        self.seal()
        self.ingest()
        self.assertEqual(self.counts()['documents'], 20)


if __name__ == '__main__':
    unittest.main()
