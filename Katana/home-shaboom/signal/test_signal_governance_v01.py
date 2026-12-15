"""Synthetic governance tests; not executed during implementation.

When authorized: python3 -B -m unittest -v test_signal_governance_v01
Reuses Stage 3A synthetic fixture builders, never real manifests or databases.
"""

from contextlib import closing
import copy
from datetime import datetime, timezone
import json
import sqlite3
import unittest
from unittest.mock import patch

import signal_governance_v01 as governance
import signal_registry_v01 as legacy
import signal_registry_v02 as compatible
import test_signal_registry_v01 as legacy_tests


class Stage3ACompatibilityTests(legacy_tests.RegistryTests):
    """Run all unchanged Stage 3A checks through the new ingest entry point."""

    def setUp(self):
        super().setUp()
        replacement = patch.object(legacy, 'ingest', compatible.ingest)
        replacement.start()
        self.addCleanup(replacement.stop)


class GovernanceTests(unittest.TestCase):
    def setUp(self):
        self.fixture = legacy_tests.RegistryTests('test_initial_twenty_records_and_schema_version')
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.db = self.fixture.db
        # Ensure the same visible legacy label exists in two separate namespaces.
        self.fixture.inspector['files'][0]['inspector_classification']['category'] = 'AI'
        self.fixture.seal()
        legacy.ingest(self.db, self.fixture.collector_path, self.fixture.inspector_path)
        with closing(sqlite3.connect(self.db)) as connection:
            self.document = connection.execute("SELECT document_id FROM documents WHERE relative_path='pilot-01/document.txt'").fetchone()[0]
            self.other_document = connection.execute("SELECT document_id FROM documents WHERE relative_path='pilot-02/document.txt'").fetchone()[0]
            self.sidecar_document = connection.execute("SELECT document_id FROM documents WHERE relative_path='pilot-01/document.source.json'").fetchone()[0]
            self.collector_term = connection.execute("SELECT vocabulary_id FROM vocabulary WHERE namespace='legacy/collector' AND label='AI'").fetchone()[0]
            self.inspector_term = connection.execute("SELECT vocabulary_id FROM vocabulary WHERE namespace='legacy/inspector' AND label='AI'").fetchone()[0]
            self.evidence = [row[0] for row in connection.execute(
                'SELECT assertion_id FROM tag_assertions WHERE document_id=? ORDER BY producer', (self.document,))]

    def snapshot(self, tables=None):
        with closing(sqlite3.connect(self.db)) as connection:
            return {table: connection.execute('SELECT * FROM ' + table + ' ORDER BY 1').fetchall()
                    for table in sorted(tables or governance.BASE_TABLES)}

    def action(self, vocabulary=None, document=None, *, create=True, state='candidate', expected=None, evidence=None):
        document = document or self.document
        vocabulary = vocabulary or self.collector_term
        return {'item_id': governance.item_id(document, vocabulary), 'document_id': document,
                'vocabulary_id': vocabulary, 'create_item': create, 'state': state,
                'reason': 'Explicit synthetic reasoning', 'expected_human_event_id': expected,
                'evidence_assertion_ids': list(self.evidence if evidence is None else evidence)}

    def request(self, request_id, decisions, operation='proposal'):
        return {'contract_version': 1, 'request_id': request_id, 'actor': 'test-operator' if operation == 'decision' else 'test-proposer',
                'operation': operation, 'decisions': decisions}

    def propose(self, request_id='seed', actions=None):
        return governance.submit_proposals(self.db, self.request(request_id, actions or [self.action()]))

    def decide(self, request_id, state, expected=None, vocabulary=None):
        action = self.action(vocabulary, create=False, state=state, expected=expected)
        return governance.apply_human_decisions(self.db, self.request(request_id, [action], 'decision'), human_authorized=True)

    def raw_event(self, connection, payload, digest, ordinal=0, overrides=None):
        values = list(governance.event_values(payload, digest, payload['decisions'][ordinal], ordinal))
        for column, value in (overrides or {}).items():
            values[governance.EVENT_COLUMNS.index(column)] = value
        connection.execute('INSERT INTO governance_events (' + ', '.join(governance.EVENT_COLUMNS)
            + ', created_at) VALUES (' + ', '.join('?' for _ in range(len(values) + 1)) + ')',
            (*values, datetime.now(timezone.utc).isoformat()))

    def test_migration_preserves_all_stage3a_data_and_is_repeatable(self):
        before = self.snapshot()
        self.assertFalse(governance.migrate(self.db)['already_migrated'])
        self.assertEqual(self.snapshot(), before)
        self.assertTrue(governance.migrate(self.db)['already_migrated'])
        with closing(sqlite3.connect(self.db)) as connection:
            self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], 2)
            self.assertEqual(connection.execute('PRAGMA foreign_key_check').fetchall(), [])
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM governance_items').fetchone()[0], 0)
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM governance_events').fetchone()[0], 0)

    def test_migration_failure_rolls_back_schema_and_version(self):
        before = self.snapshot()
        with patch.object(governance, 'SCHEMA', governance.SCHEMA + ('INVALID SQL',)):
            with self.assertRaises(sqlite3.Error):
                governance.migrate(self.db)
        self.assertEqual(self.snapshot(), before)
        with closing(sqlite3.connect(self.db)) as connection:
            self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT name FROM sqlite_master WHERE name='governance_items'").fetchall(), [])

    def test_v2_ingest_preserves_legacy_idempotence_and_governance(self):
        governance.migrate(self.db)
        self.propose()
        accepted = self.decide('confirm', 'confirmed')
        before = self.snapshot(governance.BASE_TABLES | governance.GOVERNANCE_TABLES)
        result = compatible.ingest(self.db, self.fixture.collector_path, self.fixture.inspector_path)
        self.assertTrue(result['already_ingested'])
        self.assertEqual(self.snapshot(governance.BASE_TABLES | governance.GOVERNANCE_TABLES), before)
        self.fixture.inspector['files'][0]['inspector_classification']['reason'] = 'New independent snapshot'
        self.fixture.seal()
        result = compatible.ingest(self.db, self.fixture.collector_path, self.fixture.inspector_path)
        self.assertFalse(result['already_ingested'])
        self.assertEqual(result['new_documents'], 0)
        status = governance.effective_state(self.db, self.action()['item_id'])
        self.assertEqual(status['state'], 'confirmed')
        self.assertEqual(status['latest_human_event_id'], accepted['event_sequences'][0])
        with self.assertRaises(ValueError):
            legacy.ingest(self.db, self.fixture.collector_path, self.fixture.inspector_path)

    def test_namespaces_stay_separate_and_creation_is_explicitly_audited(self):
        governance.migrate(self.db)
        before = self.snapshot()
        actions = [self.action(), self.action(self.inspector_term)]
        self.propose(actions=actions)
        self.assertNotEqual(actions[0]['item_id'], actions[1]['item_id'])
        self.assertEqual(self.snapshot(), before)
        with closing(sqlite3.connect(self.db)) as connection:
            creations = connection.execute('''SELECT i.item_id, i.vocabulary_id, e.creates_item,
                i.created_by=e.actor, i.created_at=e.created_at FROM governance_items i
                JOIN governance_events e ON i.creation_request_id=e.request_id AND i.creation_ordinal=e.ordinal''').fetchall()
        self.assertEqual(len(creations), 2)
        self.assertEqual({row[1] for row in creations}, {self.collector_term, self.inspector_term})
        self.assertTrue(all(row[2:] == (1, 1, 1) for row in creations))
        with self.assertRaises(ValueError):
            self.propose('recreate')
        with self.assertRaises(ValueError):
            self.propose('unknown-item', [self.action(document=self.other_document, create=False, evidence=[])])

    def test_multiple_evidence_references_may_span_producers_but_not_documents(self):
        governance.migrate(self.db)
        self.propose()
        with closing(sqlite3.connect(self.db)) as connection:
            encoded = connection.execute('SELECT evidence_assertion_ids_json FROM governance_events').fetchone()[0]
            other_evidence = connection.execute('SELECT assertion_id FROM tag_assertions WHERE document_id=?', (self.other_document,)).fetchone()[0]
            sidecar_evidence = connection.execute('SELECT assertion_id FROM tag_assertions WHERE document_id=?', (self.sidecar_document,)).fetchone()[0]
        self.assertEqual(json.loads(encoded), sorted(self.evidence))
        for invalid in ([other_evidence], [sidecar_evidence], ['missing-id'], [self.evidence[0]] * 2):
            with self.subTest(evidence=invalid), self.assertRaises(ValueError):
                self.propose('invalid-evidence', [self.action(create=False, evidence=invalid)])
        with self.assertRaises(ValueError):
            self.propose('new-vocabulary', [self.action(vocabulary='unknown-term')])

    def test_item_creation_requires_its_own_matching_event(self):
        governance.migrate(self.db)
        self.propose()
        update = self.propose('later-candidate', [self.action(create=False)])
        self.assertTrue(update['event_sequences'])
        new_item = self.action(self.inspector_term)
        with closing(governance.connect_existing(self.db)) as connection:
            for request_id in ('never-recorded', 'later-candidate'):
                with self.subTest(request_id=request_id), self.assertRaises(sqlite3.IntegrityError), connection:
                    connection.execute('BEGIN IMMEDIATE')
                    connection.execute('''INSERT INTO governance_items
                        (item_id, document_id, vocabulary_id, created_at, created_by,
                         created_actor_kind, creation_request_id, creation_ordinal)
                        VALUES (?, ?, ?, ?, ?, 'automated', ?, 0)''',
                        (new_item['item_id'], self.document, self.inspector_term,
                         datetime.now(timezone.utc).isoformat(), 'test-proposer', request_id))

    def test_authority_interfaces_and_database_candidate_constraint(self):
        governance.migrate(self.db)
        self.propose()
        for state in ('confirmed', 'disputed', 'rejected'):
            with self.subTest(state=state), self.assertRaises(ValueError):
                self.propose('cannot-decide', [self.action(create=False, state=state)])
        human = self.request('human', [self.action(create=False, state='confirmed')], 'decision')
        with self.assertRaises(PermissionError):
            governance.apply_human_decisions(self.db, human)
        with self.assertRaises(ValueError):
            governance.submit_proposals(self.db, human)
        forged = self.request('forged-role', [self.action(create=False)])
        forged['actor_kind'] = 'human'
        with self.assertRaises(ValueError):
            governance.submit_proposals(self.db, forged)
        payload, digest = governance.canonical_request(self.request('raw', [self.action(create=False)]), 'proposal')
        with closing(governance.connect_existing(self.db)) as connection:
            with self.assertRaises(sqlite3.IntegrityError), connection:
                self.raw_event(connection, payload, digest, overrides={'state': 'confirmed'})

    def test_ordered_human_history_and_automation_cannot_override_it(self):
        governance.migrate(self.db)
        self.propose()
        expected, sequences = None, []
        for index, state in enumerate(('confirmed', 'disputed', 'candidate', 'rejected')):
            result = self.decide('decision-' + str(index), state, expected)
            expected = result['event_sequences'][0]
            sequences.append(expected)
            self.assertEqual(governance.effective_state(self.db, self.action()['item_id'])['state'], state)
        automatic = self.propose('new-evidence', [self.action(create=False, expected=expected)])
        self.assertGreater(automatic['event_sequences'][0], sequences[-1])
        effective = governance.effective_state(self.db, self.action()['item_id'])
        self.assertEqual(effective['state'], 'rejected')
        self.assertEqual(effective['latest_human_event_id'], expected)
        self.assertEqual(sequences, sorted(set(sequences)))

    def test_whole_request_retries_are_canonical_and_conflicts_rejected(self):
        governance.migrate(self.db)
        request = self.request('whole', [self.action(), self.action(self.inspector_term)])
        first = governance.submit_proposals(self.db, request)
        retry = copy.deepcopy(request)
        retry['decisions'].reverse()
        for action in retry['decisions']:
            action['evidence_assertion_ids'].reverse()
        repeated = governance.submit_proposals(self.db, retry)
        self.assertTrue(repeated['already_applied'])
        self.assertEqual(repeated['event_sequences'], first['event_sequences'])
        for altered in ('reason', 'incomplete', 'actor'):
            changed = copy.deepcopy(request)
            if altered == 'reason':
                changed['decisions'][0]['reason'] += ' changed'
            elif altered == 'incomplete':
                changed['decisions'].pop()
            else:
                changed['actor'] = 'another actor'
            with self.subTest(altered=altered), self.assertRaises(ValueError):
                governance.submit_proposals(self.db, changed)
        with self.assertRaises(ValueError):
            governance.submit_proposals(self.db, self.request('empty', []))

    def test_human_retry_precedes_stale_checks_and_reaffirmation_is_a_new_event(self):
        governance.migrate(self.db)
        self.propose()
        request = self.request('confirm-once', [self.action(create=False, state='confirmed')], 'decision')
        first = governance.apply_human_decisions(self.db, request, human_authorized=True)
        repeated = governance.apply_human_decisions(self.db, request, human_authorized=True)
        self.assertTrue(repeated['already_applied'])
        self.assertEqual(repeated['event_sequences'], first['event_sequences'])
        reaffirmed = self.decide('confirm-again', 'confirmed', first['event_sequences'][0])
        self.assertGreater(reaffirmed['event_sequences'][0], first['event_sequences'][0])

    def test_stale_batch_precondition_rejects_every_decision(self):
        governance.migrate(self.db)
        self.propose(actions=[self.action(), self.action(self.inspector_term)])
        self.decide('changed-by-reviewer', 'disputed', vocabulary=self.inspector_term)
        before = self.snapshot(governance.GOVERNANCE_TABLES)
        stale = self.request('stale-review', [self.action(create=False, state='confirmed'),
                            self.action(self.inspector_term, create=False, state='rejected')], 'decision')
        with self.assertRaises(ValueError):
            governance.apply_human_decisions(self.db, stale, human_authorized=True)
        self.assertEqual(self.snapshot(governance.GOVERNANCE_TABLES), before)

    def test_mid_batch_failure_rolls_back_items_and_events_then_retry_succeeds(self):
        governance.migrate(self.db)
        request = self.request('atomic', [self.action(), self.action(self.inspector_term)])
        before = self.snapshot(governance.BASE_TABLES | governance.GOVERNANCE_TABLES)
        with closing(governance.connect_existing(self.db)) as connection, connection:
            connection.execute('''CREATE TRIGGER fail_second BEFORE INSERT ON governance_events
                WHEN NEW.request_id='atomic' AND NEW.ordinal=1
                BEGIN SELECT RAISE(ABORT, 'forced second-event failure'); END''')
        with self.assertRaises(sqlite3.IntegrityError):
            governance.submit_proposals(self.db, request)
        self.assertEqual(self.snapshot(governance.BASE_TABLES | governance.GOVERNANCE_TABLES), before)
        with closing(governance.connect_existing(self.db)) as connection:
            connection.execute('DROP TRIGGER fail_second')
        self.assertFalse(governance.submit_proposals(self.db, request)['already_applied'])

    def test_incomplete_stored_request_is_rejected_not_resumed(self):
        governance.migrate(self.db)
        self.propose(actions=[self.action(), self.action(self.inspector_term)])
        request = self.request('externally-partial', [self.action(create=False),
                                                   self.action(self.inspector_term, create=False)])
        payload, digest = governance.canonical_request(request, 'proposal')
        # Simulate an external writer violating the complete-request contract.
        with closing(governance.connect_existing(self.db)) as connection, connection:
            self.raw_event(connection, payload, digest)
        before = self.snapshot(governance.GOVERNANCE_TABLES)
        with self.assertRaises(ValueError):
            governance.submit_proposals(self.db, request)
        self.assertEqual(self.snapshot(governance.GOVERNANCE_TABLES), before)

    def test_append_only_protection_covers_governance_and_original_findings(self):
        governance.migrate(self.db)
        self.propose()
        columns = {'documents': 'document_id', 'vocabulary': 'vocabulary_id',
                   'tag_assertions': 'assertion_id', 'ingest_runs': 'ingest_run_id',
                   'governance_items': 'item_id', 'governance_events': 'sequence'}
        before = self.snapshot(set(columns))
        with closing(governance.connect_existing(self.db)) as connection:
            for table, column in columns.items():
                for sql in ('UPDATE ' + table + ' SET ' + column + '=' + column,
                            'DELETE FROM ' + table, 'INSERT OR REPLACE INTO ' + table + ' SELECT * FROM ' + table):
                    with self.subTest(sql=sql), self.assertRaises(sqlite3.IntegrityError), connection:
                        connection.execute(sql)
        self.assertEqual(self.snapshot(set(columns)), before)

    def test_unknown_schema_versions_are_rejected(self):
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute('PRAGMA user_version=999')
        before = self.snapshot()
        with self.assertRaises(ValueError):
            governance.migrate(self.db)
        with self.assertRaises(ValueError):
            self.propose()
        with self.assertRaises(ValueError):
            compatible.ingest(self.db, self.fixture.collector_path, self.fixture.inspector_path)
        self.assertEqual(self.snapshot(), before)


if __name__ == '__main__':
    unittest.main()
