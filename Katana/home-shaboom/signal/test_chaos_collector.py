"""Standard-library regression checks; fixtures and outputs use temporary folders.

Run explicitly with: python3 -B -m unittest -v test_chaos_collector
No restored pilot, catalog, or v0.4 files are used by these checks.
"""

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest

import chaos_collector as collector


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='chaos-collector-test-')
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.source = self.base / 'source'
        self.source.mkdir()

    def invoke(self, mode='inspect', options=(), report='report.json'):
        options = list(options)
        if mode == 'collect' and '--staging' not in options:
            options += ['--staging', self.base / 'staging']
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = collector.main([mode, str(self.source), '--report', str(self.base / report),
                                   *map(str, options)])
        path = self.base / report
        return code, json.loads(path.read_text()) if path.exists() else None

    def test_inspect_content_rules_identity_and_exact_duplicates(self):
        body = b'Linux Bazzite flatpak systemctl\r\n'
        (self.source / 'arbitrary.txt').write_bytes(body)
        (self.source / 'different.txt').write_bytes(body)
        metadata = {'document_id': 'Exact ID ', 'title': 'Original title\n',
                    'source_url': 'https://example.invalid/doc', 'extra': {'keep': True}}
        (self.source / 'arbitrary.source.json').write_text(json.dumps(metadata))
        code, report = self.invoke()
        self.assertEqual(code, 0)
        record = next(r for r in report['files'] if r['filename'] == 'arbitrary.txt')
        self.assertEqual(record['category'], 'Linux')
        self.assertEqual(record['source_metadata'], metadata)
        self.assertEqual(record['sha256'], hashlib.sha256(body).hexdigest())
        self.assertEqual(len(report['exact_duplicates']), 1)
        self.assertEqual(report['exact_duplicates'][0]['files'], ['arbitrary.txt', 'different.txt'])
        self.assertEqual((self.source / 'arbitrary.txt').read_bytes(), body)
        self.assertFalse((self.base / 'staging').exists())
        self.assertEqual(record['classification_verification'], 'not_independently_verified')

    def test_collect_preserves_relative_paths_bytes_and_never_reuses_runs(self):
        for folder, body in [('first', b'one\r\n'), ('second', b'two\n')]:
            (self.source / folder).mkdir()
            (self.source / folder / 'same.txt').write_bytes(body)
        backup = self.base / 'bin'
        code, first = self.invoke('collect', ['--backup', backup])
        self.assertEqual(code, 0)
        code, second = self.invoke('collect', ['--backup', backup], 'second.json')
        self.assertEqual(code, 0)
        self.assertNotEqual(first['backup_run_directory'], second['backup_run_directory'])
        for report in (first, second):
            self.assertEqual(report['summary']['verified_backups'], 2)
            self.assertEqual(report['summary']['verified_staging_copies'], 2)
            self.assertRegex(Path(report['backup_run_directory']).name,
                             r'^\d{4}-\d{2}-\d{2}_\d{6}_[0-9a-f]{32}$')
            self.assertNotEqual(report['staging_run_directory'], report['backup_run_directory'])
            handoff = json.loads(Path(report['staging_manifest']).read_text())
            self.assertEqual(handoff['files'], report['files'])
            self.assertEqual(handoff['rules_sha256'], report['rules_sha256'])
            self.assertEqual(handoff['staging_manifest_status'], 'written')
            for record in report['files']:
                for kind in ('backup', 'staging'):
                    self.assertEqual(Path(record[kind]['destination']).read_bytes(),
                                     (self.source / record['relative_path']).read_bytes())
                    self.assertEqual(record[kind]['sha256'], record['sha256'])
                self.assertNotEqual(record['backup']['destination'], record['staging']['destination'])
        original_report = (self.base / 'report.json').read_bytes()
        code, _ = self.invoke('collect', ['--backup', backup])
        self.assertEqual(code, 2)
        self.assertEqual((self.base / 'report.json').read_bytes(), original_report)
        self.assertEqual(len(list(backup.iterdir())), 2)

    def test_binary_invalid_metadata_large_text_and_symlink_are_reported(self):
        (self.source / 'binary.bin').write_bytes(b'\x00\xff\x01')
        (self.source / 'invalid.txt').write_bytes(b'\xff')
        (self.source / 'document.txt').write_text('Linux')
        (self.source / 'document.source.json').write_text('{broken')
        (self.source / 'large.txt').write_text('x' * 100)
        (self.source / 'link.txt').symlink_to(self.source / 'document.txt')
        code, report = self.invoke(options=['--max-text-bytes', 50])
        self.assertEqual(code, 1)
        by_name = {r['filename']: r for r in report['files']}
        for name in ('document.txt', 'link.txt'):
            self.assertEqual(by_name[name]['category'], 'NEEDS_REVIEW')
            self.assertTrue(by_name[name]['errors'])
        for name in ('binary.bin', 'invalid.txt', 'large.txt'):
            self.assertEqual(by_name[name]['analysis_status'], 'deferred_to_verifier')
            self.assertFalse(by_name[name]['errors'])
        self.assertIsNone(by_name['link.txt']['sha256'])
        self.assertFalse(by_name['large.txt']['text_complete'])

    def test_lexical_similarity_is_separate_from_exact_duplicates(self):
        text = 'alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu'
        (self.source / 'first.txt').write_text(text)
        (self.source / 'copy.txt').write_text(text)
        (self.source / 'similar.txt').write_text(text + ' nu')
        code, report = self.invoke()
        self.assertEqual(code, 0)
        self.assertEqual(len(report['exact_duplicates']), 1)
        self.assertEqual(len(report['possible_overlaps']), 2)
        for pair in report['possible_overlaps']:
            self.assertIn('similar.txt', pair['files'])
            self.assertGreaterEqual(pair['jaccard_score'], 0.5)
            self.assertTrue(pair['shared_examples'])

    def test_selection_and_output_location_validation(self):
        (self.source / 'keep.txt').write_text('keep')
        (self.source / 'leave.txt').write_text('leave')
        code, report = self.invoke('collect', ['--backup', self.base / 'bin', '--select', 'keep.txt'])
        self.assertEqual(code, 0)
        self.assertEqual(report['summary']['verified_backups'], 1)
        code, report = self.invoke('collect', ['--backup', self.source / 'bin'], 'nested.json')
        self.assertEqual(code, 2)
        self.assertIsNone(report)
        self.assertFalse((self.source / 'bin').exists())
        code, report = self.invoke(report='source/nested-report.json')
        self.assertEqual(code, 2)
        self.assertIsNone(report)
        code, report = self.invoke('collect', ['--backup', self.base / 'other-bin',
                                             '--select', '../outside.txt'], 'unknown.json')
        self.assertEqual(code, 1)
        self.assertFalse((self.base / 'other-bin').exists())
        self.assertEqual(report['summary']['verified_backups'], 0)

    def test_changed_source_is_not_backed_up_as_verified(self):
        source = self.source / 'note.txt'
        source.write_text('original')
        rules, compiled, _ = collector.load_rules(collector.DEFAULT_RULES)
        report = {'files': [], 'errors': []}
        collector.inventory(self.source, report, rules, compiled, 1024)
        source.write_text('changed and longer')
        collector.copy_batch(self.source, self.base / 'bin', report, {'note.txt'},
                             'backup', '2026-11-02_081500_test')
        self.assertEqual(report['files'][0]['backup']['status'], 'failed')
        self.assertTrue(report['errors'])

    def test_nonfinite_metadata_is_reported_without_poisoning_manifests(self):
        for index, literal in enumerate(('1e999', '-1e999', 'NaN', 'Infinity', '-Infinity')):
            source = self.source / f'document{index}.txt'
            source.write_text('Linux')
            source.with_suffix('.source.json').write_text('{"nested": [{"value": ' + literal + '}]}')
        code, report = self.invoke('collect', ['--backup', self.base / 'bin'])
        self.assertEqual(code, 1)
        json.dumps(report, allow_nan=False)
        handoff = json.loads(Path(report['staging_manifest']).read_text())
        json.dumps(handoff, allow_nan=False)
        for record in report['files']:
            self.assertEqual(record['backup']['status'], 'verified')
            self.assertEqual(record['staging']['status'], 'verified')
            if record['filename'].endswith('.txt'):
                self.assertEqual(record['metadata_status'], 'invalid')
                self.assertIsNone(record['source_metadata'])
                self.assertTrue(any(error['stage'] == 'metadata' for error in record['errors']))

    def test_unsupported_files_and_selected_provenance_are_copied_without_errors(self):
        body = b'%PDF-fixture\x00\xff'
        for name in ('scan.pdf', 'copy.pdf'):
            (self.source / name).write_bytes(body)
        metadata = {'document_id': 'pdf-id', 'title': 'Scan', 'extra': {'preserved': True}}
        (self.source / 'scan.source.json').write_text(json.dumps(metadata))
        code, report = self.invoke('collect', ['--backup', self.base / 'bin', '--select', 'scan.pdf'])
        self.assertEqual(code, 0)
        self.assertEqual(report['collected_paths'], ['scan.pdf', 'scan.source.json'])
        self.assertEqual(len(report['exact_duplicates']), 1)
        self.assertEqual(report['summary']['verified_backups'], 2)
        self.assertEqual(report['summary']['verified_staging_copies'], 2)
        for record in report['files']:
            if record['filename'].endswith('.pdf'):
                self.assertEqual(record['analysis_status'], 'deferred_to_verifier')
                self.assertFalse(record['errors'])
            if record['filename'] == 'scan.pdf':
                self.assertEqual(record['source_metadata'], metadata)
            if record['filename'] == 'copy.pdf':
                self.assertEqual(record['backup']['status'], 'not_selected')

    def test_boundaries_reject_overlapping_destinations_and_common_parent(self):
        for backup, staging in ((self.base / 'bin', self.base / 'bin'),
                                (self.base / 'bin', self.base / 'bin' / 'stage'),
                                (self.source / 'bin', self.base / 'stage')):
            code, report = self.invoke('collect', ['--backup', backup, '--staging', staging])
            self.assertEqual(code, 2)
            self.assertIsNone(report)
            self.assertFalse(backup.exists())
            self.assertFalse(staging.exists())
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = collector.main(['inspect', str(self.base), '--backup', str(self.base / 'bin'),
                                   '--staging', str(self.base / 'stage'),
                                   '--report', str(self.base.parent / (self.base.name + '-unused.json'))])
        self.assertEqual(code, 2)
        self.assertFalse((self.base.parent / (self.base.name + '-unused.json')).exists())

    def test_inspect_archive_with_disjoint_configured_outputs(self):
        archive = self.source / 'archive'
        archive.mkdir()
        (archive / 'note.txt').write_text('ordinary text')
        # Explicit archive selection is allowed; configured roots remain separate.
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = collector.main(['inspect', str(archive), '--backup', str(self.base / 'new-bin'),
                                   '--staging', str(self.base / 'new-stage'),
                                   '--report', str(self.base / 'archive.json')])
        self.assertEqual(code, 0)
        self.assertFalse((self.base / 'new-bin').exists())
        self.assertFalse((self.base / 'new-stage').exists())

    def test_staging_failure_does_not_suppress_independent_backup(self):
        (self.source / 'note.txt').write_bytes(b'original\r\n')
        blocked = self.base / 'blocked-stage'
        blocked.write_text('existing file, not a directory')
        code, report = self.invoke('collect', ['--backup', self.base / 'bin', '--staging', blocked])
        self.assertEqual(code, 1)
        self.assertEqual(report['summary']['verified_backups'], 1)
        self.assertEqual(report['summary']['verified_staging_copies'], 0)
        self.assertEqual(report['staging_manifest_status'], 'failed')
        self.assertTrue(any(error['stage'] == 'staging' for error in report['errors']))

    def test_collect_requires_explicit_staging_before_outputs_are_created(self):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = collector.main(['collect', str(self.source), '--backup', str(self.base / 'bin'),
                                   '--report', str(self.base / 'missing-stage.json')])
        self.assertEqual(code, 2)
        self.assertFalse((self.base / 'missing-stage.json').exists())
        self.assertFalse((self.base / 'bin').exists())

    def test_rule_ties_and_no_hits(self):
        compiled = {category: [] for category in collector.CATEGORIES}
        compiled['AI'] = [('shared', collector.re.compile('shared'))]
        compiled['Hardware'] = [('shared', collector.re.compile('shared'))]
        self.assertEqual(collector.classify('shared', {}, compiled)[0], 'NEEDS_REVIEW')
        self.assertEqual(collector.classify('unmatched', {}, compiled)[0], 'OTHER')


if __name__ == '__main__':
    unittest.main()
