"""Focused Inspector checks. Not executed during implementation.

When separately authorized: python3 -B -m unittest -v test_signal_inspector_v01
Fixtures are synthetic Collector-format batches in temporary directories.
"""

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import signal_inspector_v01 as inspector


class InspectorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='signal-inspector-test-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.batch = self.base / 'batch'
        (self.batch / 'files').mkdir(parents=True)
        self.manifest = {'tool': "Shane's Clerical Chaos Collector", 'version': '0.1',
                         'report_version': 2, 'mode': 'collect', 'batch_name': 'synthetic',
                         'input_root': str(self.base / 'inbox'), 'backup_root': str(self.base / 'backups'),
                         'files': []}

    def add_file(self, relative, body, category='OTHER', selected=True):
        body = body.encode('utf-8') if isinstance(body, str) else body
        digest = hashlib.sha256(body).hexdigest()
        record = {'relative_path': relative, 'filename': Path(relative).name,
                  'source_path': str(self.base / 'inbox' / relative),
                  'sha256': digest, 'size_bytes': len(body), 'category': category,
                  'analysis_status': 'analyzed', 'classification_reason': 'Original Collector finding',
                  'classification_evidence': [{'original': True}],
                  'classification_verification': 'not_independently_verified', 'errors': [],
                  'staging': {'status': 'verified' if selected else 'not_selected'}}
        self.manifest['files'].append(record)
        if selected:
            path = self.batch / 'files' / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
            record['staging'].update(sha256=digest, destination=str(path))
        return record

    def seal(self):
        (self.batch / 'manifest.json').write_text(json.dumps(self.manifest), encoding='utf-8')

    def assess(self, limit=2097152):
        self.seal()
        manifest, digest = inspector.load_batch(self.batch, 33554432)
        return inspector.inspect_batch(self.batch, manifest, digest, limit, 33554432)

    def test_independent_classification_disagreement_and_preservation(self):
        original = self.add_file('note.txt', 'Audio recording\n\nReaper audio recording with guitar.', 'Linux')
        report = self.assess()
        record, = report['files']
        self.assertEqual(record['integrity']['status'], 'verified')
        self.assertEqual(record['inspector_classification']['category'], 'Audio')
        self.assertEqual(record['comparison']['outcome'], 'disagreement')
        self.assertEqual(record['collector_findings']['classification_evidence'], original['classification_evidence'])
        self.assertFalse(record['inspector_classification']['correctness_verified'])
        self.assertTrue(record['human_review_required'])

    def test_changing_collector_category_does_not_change_independent_assessment(self):
        original = self.add_file('note.txt', 'Audio recording\n\nReaper guitar audio.', 'Audio')
        first = self.assess()['files'][0]
        original['category'] = 'AI'
        second = self.assess()['files'][0]
        self.assertEqual(first['inspector_classification'], second['inspector_classification'])
        self.assertEqual(first['comparison']['outcome'], 'agreement')
        self.assertEqual(second['comparison']['outcome'], 'disagreement')
        self.assertFalse(first['comparison']['agreement_proves_correctness'])

    def test_missing_changed_and_unexpected_files_cannot_pass_inspection(self):
        self.add_file('missing.txt', 'Linux flatpak')
        self.add_file('changed.txt', 'Linux flatpak')
        (self.batch / 'files' / 'missing.txt').unlink()
        (self.batch / 'files' / 'changed.txt').write_text('different')
        (self.batch / 'files' / 'unexpected.txt').write_text('unexpected')
        report = self.assess()
        records = {record['relative_path']: record for record in report['files']}
        self.assertEqual(records['missing.txt']['integrity']['status'], 'missing')
        self.assertEqual(records['changed.txt']['integrity']['status'], 'hash_or_size_mismatch')
        self.assertEqual(records['unexpected.txt']['integrity']['status'], 'unexpected')
        for record in records.values():
            self.assertEqual(record['comparison']['outcome'], 'integrity_failure')
            self.assertEqual(record['content']['status'], 'not_examined')
        self.assertEqual(report['status'], 'completed_with_errors')

    def test_symlinks_and_traversal_are_rejected(self):
        self.add_file('link.txt', 'original')
        (self.batch / 'files' / 'link.txt').unlink()
        outside = self.base / 'outside.txt'
        outside.write_text('outside')
        (self.batch / 'files' / 'link.txt').symlink_to(outside)
        report = self.assess()
        self.assertNotEqual(report['files'][0]['integrity']['status'], 'verified')
        self.manifest['files'][0]['relative_path'] = '../outside.txt'
        with self.assertRaises(ValueError):
            inspector.expected_files(self.manifest)

    def test_deferred_formats_hashes_and_disguised_pdf(self):
        self.add_file('scan.pdf', b'%PDF-1.7\nfixture')
        self.add_file('disguised.txt', b'%PDF-1.7\nfixture')
        self.add_file('audio.wav', b'RIFF\x00\xff')
        report = self.assess()
        self.assertEqual(report['summary']['errors'], 0)
        self.assertEqual(report['summary']['analysis_deferred'], 3)
        self.assertEqual(len(report['exact_duplicates']), 1)
        for record in report['files']:
            self.assertEqual(record['integrity']['status'], 'verified')
            self.assertEqual(record['comparison']['outcome'], 'analysis_deferred')

    def test_structured_parsing_provenance_and_malformed_content(self):
        metadata = {'document_id': 'Exact ID ', 'title': 'Original title\n',
                    'source_url': 'https://example.invalid/source', 'extra': {'preserved': True}}
        self.add_file('note.txt', 'Linux flatpak')
        self.add_file('note.source.json', json.dumps(metadata))
        self.add_file('bad.json', '{"nested": [1e999]}')
        self.add_file('table.csv', 'a,b\n1,2\n')
        self.add_file('rows.jsonl', '{"value": "one"}\n{"value": "two"}\n')
        report = self.assess()
        records = {record['relative_path']: record for record in report['files']}
        self.assertEqual(records['note.txt']['provenance']['metadata'], metadata)
        self.assertEqual(records['note.source.json']['content']['format'], 'JSON')
        self.assertEqual(records['bad.json']['content']['status'], 'malformed_content')
        self.assertEqual(records['bad.json']['integrity']['status'], 'verified')
        self.assertEqual(records['bad.json']['comparison']['outcome'], 'insufficient_evidence')
        self.assertEqual(records['table.csv']['content']['columns'], 2)
        self.assertEqual(records['rows.jsonl']['content']['records'], 2)
        json.dumps(report, allow_nan=False)

    def test_valid_provenance_skips_category_comparison_but_document_disagreement_remains(self):
        metadata = {'document_id': 'id', 'title': 'Original title', 'source_url': 'https://example.invalid/doc'}
        original = self.add_file('note.source.json', json.dumps(metadata), 'AI')
        self.add_file('note.txt', 'Audio recording\n\nReaper guitar audio.', 'Linux')
        records = {r['relative_path']: r for r in self.assess()['files']}
        sidecar = records['note.source.json']
        self.assertEqual(sidecar['integrity']['status'], 'verified')
        self.assertEqual(sidecar['content']['status'], 'examined')
        self.assertEqual(sidecar['content']['provenance'], metadata)
        self.assertEqual(sidecar['inspector_classification']['category'], 'OTHER')
        self.assertEqual(sidecar['comparison']['outcome'], 'not_applicable_provenance')
        self.assertFalse(sidecar['human_review_required'])
        self.assertEqual(sidecar['human_review_reasons'], [])
        for key in sidecar['collector_findings']:
            self.assertEqual(sidecar['collector_findings'][key], original[key])
        self.assertEqual(records['note.txt']['comparison']['outcome'], 'disagreement')
        self.assertTrue(records['note.txt']['human_review_required'])

    def test_failed_provenance_does_not_receive_comparison_exemption(self):
        valid = '{"document_id":"id","title":"t","source_url":"url"}'
        self.add_file('malformed.source.json', '{broken', 'AI')
        self.add_file('invalid-fields.source.json', '{}', 'AI')
        self.add_file('corrupted.source.json', valid, 'AI')
        self.add_file('missing.source.json', valid, 'AI')
        self.add_file('unreadable.source.json', valid, 'AI')
        (self.batch / 'files' / 'corrupted.source.json').write_text('changed')
        (self.batch / 'files' / 'missing.source.json').unlink()
        original_read = inspector.read_file

        def denied(root, relative, limit):
            if relative == 'unreadable.source.json':
                raise PermissionError('synthetic sidecar permission denial')
            return original_read(root, relative, limit)

        with patch.object(inspector, 'read_file', side_effect=denied):
            records = {r['relative_path']: r for r in self.assess()['files']}
        for record in records.values():
            self.assertNotEqual(record['comparison']['outcome'], 'not_applicable_provenance')
            self.assertTrue(record['human_review_required'])
            self.assertTrue(record['errors'])
        for name in ('malformed.source.json', 'invalid-fields.source.json'):
            self.assertEqual(records[name]['integrity']['status'], 'verified')
            self.assertEqual(records[name]['content']['status'], 'malformed_content')

    def test_valid_provenance_keeps_other_errors_and_manifest_change_review(self):
        original = self.add_file('note.source.json',
                                 '{"document_id":"id","title":"t","source_url":"url"}', 'AI')
        original['staging']['status'] = 'failed'
        sidecar, = self.assess()['files']
        self.assertEqual(sidecar['comparison']['outcome'], 'not_applicable_provenance')
        self.assertTrue(sidecar['human_review_required'])
        self.assertTrue(any(error['stage'] == 'collector_copy_status' for error in sidecar['errors']))
        manifest, digest = inspector.load_batch(self.batch, 33554432)
        original['category'] = 'Audio'
        self.seal()
        report = inspector.inspect_batch(self.batch, manifest, digest, 2097152, 33554432)
        sidecar, = report['files']
        self.assertEqual(sidecar['comparison']['outcome'], 'collector_manifest_changed')
        self.assertTrue(sidecar['human_review_required'])
        self.assertFalse(report['source_batch']['collector_manifest_unchanged'])
        self.assertEqual(sidecar['collector_findings']['category'], 'AI')

    def test_failed_provenance_is_not_promoted_to_examined(self):
        self.add_file('note.txt', 'Audio recording guitar')
        self.add_file('note.source.json', '{"document_id":"id","title":"t","source_url":"url"}')
        (self.batch / 'files' / 'note.source.json').write_text('changed')
        record = next(r for r in self.assess()['files'] if r['relative_path'] == 'note.txt')
        self.assertEqual(record['provenance']['status'], 'unavailable')
        self.assertTrue(record['human_review_required'])

    def test_relationships_are_based_on_staged_content(self):
        shared = ('one two three four five six seven\n'
                  'eight nine ten eleven twelve thirteen fourteen\n')
        self.add_file('first.txt', shared + 'https://example.invalid/shared\nfirst ending')
        self.add_file('second.txt', shared + 'https://example.invalid/shared\nsecond ending')
        report = self.assess()
        self.assertEqual(len(report['possible_overlaps']), 1)
        self.assertTrue(any(r['kind'] == 'shared_explicit_url' for r in report['relationships']))

    def test_manifest_changes_withhold_comparisons(self):
        self.add_file('note.txt', 'Audio recording guitar', 'Audio')
        self.seal()
        manifest, digest = inspector.load_batch(self.batch, 33554432)
        self.manifest['files'][0]['category'] = 'AI'
        self.seal()
        report = inspector.inspect_batch(self.batch, manifest, digest, 2097152, 33554432)
        self.assertFalse(report['source_batch']['collector_manifest_unchanged'])
        self.assertEqual(report['files'][0]['comparison']['outcome'], 'collector_manifest_changed')
        self.assertEqual(report['files'][0]['collector_findings']['category'], 'Audio')

    def test_permissions_are_explicit_failures(self):
        self.add_file('note.txt', 'Audio recording guitar')
        self.seal()
        manifest, digest = inspector.load_batch(self.batch, 33554432)
        original = inspector.read_file

        def denied(root, relative, limit):
            if relative == 'note.txt':
                raise PermissionError('synthetic permission denial')
            return original(root, relative, limit)

        with patch.object(inspector, 'read_file', side_effect=denied):
            report = inspector.inspect_batch(self.batch, manifest, digest, 2097152, 33554432)
        self.assertEqual(report['files'][0]['comparison']['outcome'], 'integrity_failure')
        self.assertTrue(report['errors'])

    def test_not_selected_files_are_not_mistaken_for_missing(self):
        self.add_file('selected.txt', 'Linux flatpak')
        self.add_file('omitted.txt', 'not selected', selected=False)
        report = self.assess()
        self.assertEqual(report['not_selected_by_collector'], ['omitted.txt'])
        self.assertEqual(report['summary']['files'], 1)

    def test_extra_batch_entries_are_reported_without_examination(self):
        self.add_file('note.txt', 'Audio recording guitar')
        (self.batch / 'stray.txt').write_text('outside files tree')
        report = self.assess()
        self.assertEqual(report['unexpected_batch_entries'], ['stray.txt'])
        self.assertTrue(any(error['stage'] == 'batch_inventory' for error in report['errors']))
        self.assertEqual(report['summary']['files'], 1)

    def test_cli_creates_only_report_and_never_overwrites(self):
        self.add_file('note.txt', 'Audio recording guitar', 'Audio')
        self.seal()
        before = {p.relative_to(self.batch).as_posix(): p.read_bytes()
                  for p in self.batch.rglob('*') if p.is_file()}
        destination = self.base / 'inspection.json'
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(inspector.main([str(self.batch), '--report', str(destination)]), 0)
            output = destination.read_bytes()
            self.assertEqual(inspector.main([str(self.batch), '--report', str(destination)]), 2)
            self.assertEqual(inspector.main([str(self.batch), '--report', str(self.batch / 'new.json')]), 2)
            self.assertEqual(inspector.main([str(self.batch), '--report', str(self.base / 'backups' / 'new.json')]), 2)
        self.assertEqual(destination.read_bytes(), output)
        after = {p.relative_to(self.batch).as_posix(): p.read_bytes()
                 for p in self.batch.rglob('*') if p.is_file()}
        self.assertEqual(before, after)
        self.assertFalse((self.base / 'backups').exists())


if __name__ == '__main__':
    unittest.main()
