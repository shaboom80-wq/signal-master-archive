"""Signal governance core: explicit migration, proposals, and operator decisions.

No authentication is provided. Human decision submission requires explicit
operator authorization; automated callers must use submit_proposals() only.
"""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

import signal_registry_v01 as legacy


SCHEMA_VERSION = 2
BASE_TABLES = {'documents', 'vocabulary', 'tag_assertions', 'ingest_runs'}
GOVERNANCE_TABLES = {'governance_items', 'governance_events'}
STATES = {'candidate', 'confirmed', 'disputed', 'rejected'}
SCHEMA = (
    '''CREATE TABLE governance_items (
        item_id TEXT NOT NULL PRIMARY KEY,
        document_id TEXT NOT NULL REFERENCES documents(document_id),
        vocabulary_id TEXT NOT NULL REFERENCES vocabulary(vocabulary_id),
        created_at TEXT NOT NULL,
        created_by TEXT NOT NULL,
        created_actor_kind TEXT NOT NULL CHECK (created_actor_kind IN ('automated', 'human')),
        creation_request_id TEXT NOT NULL,
        creation_ordinal INTEGER NOT NULL CHECK (creation_ordinal >= 0),
        UNIQUE (document_id, vocabulary_id),
        UNIQUE (creation_request_id, creation_ordinal),
        FOREIGN KEY (item_id, creation_request_id, creation_ordinal)
            REFERENCES governance_events(item_id, request_id, ordinal) DEFERRABLE INITIALLY DEFERRED)''',
    '''CREATE TABLE governance_events (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id TEXT NOT NULL UNIQUE,
        item_id TEXT NOT NULL REFERENCES governance_items(item_id),
        request_id TEXT NOT NULL,
        payload_sha256 TEXT NOT NULL CHECK (length(payload_sha256) = 64
            AND payload_sha256 NOT GLOB '*[^0-9a-f]*'),
        event_count INTEGER NOT NULL CHECK (event_count > 0),
        ordinal INTEGER NOT NULL CHECK (ordinal >= 0 AND ordinal < event_count),
        actor_kind TEXT NOT NULL CHECK (actor_kind IN ('automated', 'human')),
        actor TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('candidate', 'confirmed', 'disputed', 'rejected')),
        reason TEXT NOT NULL,
        expected_human_event_id INTEGER REFERENCES governance_events(sequence),
        evidence_assertion_ids_json TEXT NOT NULL,
        creates_item INTEGER NOT NULL CHECK (creates_item IN (0, 1)),
        created_at TEXT NOT NULL,
        CHECK (actor_kind = 'human' OR state = 'candidate'),
        UNIQUE (request_id, ordinal),
        UNIQUE (request_id, item_id),
        UNIQUE (item_id, request_id, ordinal))''',
    'CREATE INDEX governance_history ON governance_events(item_id, actor_kind, sequence)',
    '''CREATE TRIGGER governance_creation_event BEFORE INSERT ON governance_events
        WHEN (NEW.creates_item = 1 AND NOT EXISTS (
            SELECT 1 FROM governance_items WHERE item_id = NEW.item_id
            AND creation_request_id = NEW.request_id AND creation_ordinal = NEW.ordinal
            AND created_by = NEW.actor AND created_actor_kind = NEW.actor_kind
            AND created_at = NEW.created_at))
        OR (NEW.creates_item = 0 AND EXISTS (
            SELECT 1 FROM governance_items WHERE creation_request_id = NEW.request_id
            AND creation_ordinal = NEW.ordinal))
        BEGIN SELECT RAISE(ABORT, 'Inconsistent governance item creation event'); END''',
)


def trigger_name(table, action):
    return 'governance_no_' + action.lower() + '_' + table


def require_v2(connection):
    tables = {row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    triggers = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
    required_triggers = {trigger_name(table, action) for table in BASE_TABLES | GOVERNANCE_TABLES
                         for action in ('UPDATE', 'DELETE')} | {'governance_creation_event'}
    if (connection.execute('PRAGMA application_id').fetchone()[0] != legacy.APPLICATION_ID
            or connection.execute('PRAGMA user_version').fetchone()[0] != SCHEMA_VERSION
            or tables != BASE_TABLES | GOVERNANCE_TABLES or not required_triggers <= triggers):
        raise ValueError('Expected a migrated Signal registry schema version 2')


def connect_existing(database, writable=True):
    mode = 'rw' if writable else 'ro'
    connection = sqlite3.connect(Path(database).resolve().as_uri() + '?mode=' + mode, uri=True)
    try:
        connection.execute('PRAGMA foreign_keys = ON')
        connection.execute('PRAGMA recursive_triggers = ON')  # REPLACE must also fire delete guards.
    except BaseException:
        connection.close()
        raise
    return connection


def migrate(database):
    """Upgrade an existing v1 registry atomically; never initialize or ingest."""
    with closing(connect_existing(database)) as connection, connection:
        connection.execute('BEGIN IMMEDIATE')
        version = connection.execute('PRAGMA user_version').fetchone()[0]
        if version == SCHEMA_VERSION:
            require_v2(connection)
            return {'schema_version': 2, 'already_migrated': True}
        if version != 1:
            raise ValueError('Only an existing Signal schema v1 can be upgraded to v2')
        legacy.initialize_schema(connection)
        for statement in SCHEMA:
            connection.execute(statement)
        for table in sorted(BASE_TABLES | GOVERNANCE_TABLES):
            for action in ('UPDATE', 'DELETE'):
                connection.execute(f'''CREATE TRIGGER {trigger_name(table, action)}
                    BEFORE {action} ON {table}
                    BEGIN SELECT RAISE(ABORT, 'Append-only Signal history'); END''')
        connection.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')
        require_v2(connection)
    return {'schema_version': 2, 'already_migrated': False}


def item_id(document_id, vocabulary_id):
    return legacy.stable_id('governance-item', document_id, vocabulary_id)


def canonical_json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(',', ':'), allow_nan=False)


def canonical_request(request, operation):
    if not isinstance(request, dict) or set(request) != {'contract_version', 'request_id', 'actor', 'operation', 'decisions'}:
        raise ValueError('Request must contain exactly contract_version, request_id, actor, operation, decisions')
    if type(request['contract_version']) is not int or request['contract_version'] != 1 or request['operation'] != operation:
        raise ValueError('Unsupported request contract or incorrect submission interface')
    request_id = legacy.text(request['request_id'], 'request_id')
    actor = legacy.text(request['actor'], 'actor')
    if not isinstance(request['decisions'], list) or not request['decisions']:
        raise ValueError('A request must contain at least one decision')
    fields = {'item_id', 'document_id', 'vocabulary_id', 'create_item', 'state', 'reason',
              'expected_human_event_id', 'evidence_assertion_ids'}
    decisions, seen = [], set()
    for supplied in request['decisions']:
        if not isinstance(supplied, dict) or set(supplied) != fields:
            raise ValueError('Each decision must contain exactly the documented fields')
        decision = dict(supplied)
        for field in ('item_id', 'document_id', 'vocabulary_id', 'reason', 'state'):
            legacy.text(decision[field], field)
        if decision['item_id'] != item_id(decision['document_id'], decision['vocabulary_id']):
            raise ValueError('Governance item ID does not match the exact document/vocabulary pair')
        if decision['item_id'] in seen:
            raise ValueError('Duplicate governance item in request')
        seen.add(decision['item_id'])
        if type(decision['create_item']) is not bool:
            raise ValueError('create_item must be explicitly true or false')
        if decision['state'] not in STATES or (operation == 'proposal' and decision['state'] != 'candidate'):
            raise ValueError('Automated proposals may only create candidate events')
        expected = decision['expected_human_event_id']
        if expected is not None and (type(expected) is not int or expected <= 0):
            raise ValueError('expected_human_event_id must be null or a positive sequence integer')
        evidence = decision['evidence_assertion_ids']
        if not isinstance(evidence, list):
            raise ValueError('evidence_assertion_ids must be an array')
        for assertion in evidence:
            legacy.text(assertion, 'Evidence assertion ID')
        if len(evidence) != len(set(evidence)):
            raise ValueError('Duplicate evidence assertion ID')
        decision['evidence_assertion_ids'] = sorted(evidence)
        decisions.append(decision)
    payload = {'contract_version': 1, 'request_id': request_id, 'actor': actor,
               'operation': operation, 'decisions': sorted(decisions, key=lambda row: row['item_id'])}
    digest = hashlib.sha256(canonical_json(payload).encode('utf-8')).hexdigest()
    return payload, digest


EVENT_COLUMNS = ('event_id', 'item_id', 'request_id', 'payload_sha256', 'event_count', 'ordinal',
                 'actor_kind', 'actor', 'state', 'reason', 'expected_human_event_id',
                 'evidence_assertion_ids_json', 'creates_item')


def event_values(payload, digest, decision, ordinal):
    return (legacy.stable_id('governance-event', payload['request_id'], decision['item_id']),
            decision['item_id'], payload['request_id'], digest, len(payload['decisions']), ordinal,
            'human' if payload['operation'] == 'decision' else 'automated', payload['actor'],
            decision['state'], decision['reason'], decision['expected_human_event_id'],
            canonical_json(decision['evidence_assertion_ids']), int(decision['create_item']))


def validate_item(connection, decision):
    document, vocabulary = decision['document_id'], decision['vocabulary_id']
    if not connection.execute('SELECT 1 FROM documents WHERE document_id=?', (document,)).fetchone():
        raise ValueError('Unknown governed document: ' + document)
    if not connection.execute('SELECT 1 FROM vocabulary WHERE vocabulary_id=?', (vocabulary,)).fetchone():
        raise ValueError('Unknown vocabulary ID; governance does not create vocabulary terms')
    existing = connection.execute('''SELECT document_id, vocabulary_id FROM governance_items
        WHERE item_id=?''', (decision['item_id'],)).fetchone()
    if decision['create_item']:
        if existing is not None:
            raise ValueError('Item already exists; a new request cannot claim its creation')
    elif existing is None or tuple(existing) != (document, vocabulary):
        raise ValueError('Existing governance item identity is missing or inconsistent')
    human = connection.execute('''SELECT sequence FROM governance_events
        WHERE item_id=? AND actor_kind='human' ORDER BY sequence DESC LIMIT 1''', (decision['item_id'],)).fetchone()
    if decision['expected_human_event_id'] != (human[0] if human else None):
        raise ValueError('Stale human-decision precondition for item: ' + decision['item_id'])
    for assertion in decision['evidence_assertion_ids']:
        found = connection.execute('SELECT document_id FROM tag_assertions WHERE assertion_id=?', (assertion,)).fetchone()
        if found is None or found[0] != document:
            raise ValueError('Evidence assertion is missing or belongs to another document: ' + assertion)


def submit_request(database, request, operation, *, human_authorized=False):
    if operation == 'decision' and human_authorized is not True:
        raise PermissionError('Human decisions require explicit operator authorization')
    if operation not in {'proposal', 'decision'}:
        raise ValueError('Unknown operation')
    payload, digest = canonical_request(request, operation)
    with closing(connect_existing(database)) as connection, connection:
        connection.execute('BEGIN IMMEDIATE')
        require_v2(connection)
        previous = connection.execute('SELECT sequence, ' + ', '.join(EVENT_COLUMNS)
            + ' FROM governance_events WHERE request_id=? ORDER BY ordinal', (payload['request_id'],)).fetchall()
        if previous:
            if len(previous) != len(payload['decisions']) or any(
                tuple(row[1:]) != event_values(payload, digest, decision, ordinal)
                for ordinal, (row, decision) in enumerate(zip(previous, payload['decisions']))):
                raise ValueError('Conflicting request-ID reuse or incomplete/corrupt stored request')
            return {'request_id': payload['request_id'], 'payload_sha256': digest,
                    'already_applied': True, 'event_sequences': [row[0] for row in previous]}
        # Check every item, assertion and precondition before writing any event.
        for decision in payload['decisions']:
            validate_item(connection, decision)
        sequences = []
        for ordinal, decision in enumerate(payload['decisions']):
            timestamp = datetime.now(timezone.utc).isoformat()
            actor_kind = 'human' if operation == 'decision' else 'automated'
            if decision['create_item']:
                connection.execute('''INSERT INTO governance_items
                    (item_id, document_id, vocabulary_id, created_at, created_by,
                     created_actor_kind, creation_request_id, creation_ordinal)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
                    (decision['item_id'], decision['document_id'], decision['vocabulary_id'], timestamp,
                     payload['actor'], actor_kind, payload['request_id'], ordinal))
            cursor = connection.execute('INSERT INTO governance_events (' + ', '.join(EVENT_COLUMNS)
                + ', created_at) VALUES (' + ', '.join('?' for _ in range(len(EVENT_COLUMNS) + 1)) + ')',
                (*event_values(payload, digest, decision, ordinal), timestamp))
            sequences.append(cursor.lastrowid)
    return {'request_id': payload['request_id'], 'payload_sha256': digest,
            'already_applied': False, 'event_sequences': sequences}


def submit_proposals(database, request):
    return submit_request(database, request, 'proposal')


def apply_human_decisions(database, request, *, human_authorized=False):
    return submit_request(database, request, 'decision', human_authorized=human_authorized)


def effective_state(database, governed_item_id):
    with closing(connect_existing(database, writable=False)) as connection:
        require_v2(connection)
        row = connection.execute('''SELECT sequence, event_id, state, actor_kind FROM governance_events
            WHERE item_id=? ORDER BY (actor_kind='human') DESC, sequence DESC LIMIT 1''',
            (governed_item_id,)).fetchone()
        if row is None:
            raise ValueError('No recorded governance history for item: ' + governed_item_id)
        return {'item_id': governed_item_id, 'event_sequence': row[0], 'event_id': row[1],
                'state': row[2], 'actor_kind': row[3],
                'latest_human_event_id': row[0] if row[3] == 'human' else None}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for command in ('migrate', 'propose', 'decide', 'status'):
        sub = commands.add_parser(command)
        sub.add_argument('--db', type=Path, required=True)
        if command in {'propose', 'decide'}:
            sub.add_argument('--request', type=Path, required=True)
        if command == 'decide':
            sub.add_argument('--human-approved', action='store_true', required=True,
                             help='Operator acknowledgment, not authentication')
        if command == 'status':
            sub.add_argument('--item', required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == 'migrate':
            result = migrate(args.db)
        elif args.command == 'status':
            result = effective_state(args.db, args.item)
        else:
            request, _, _ = legacy.read_manifest(args.request)
            if args.command == 'propose':
                result = submit_proposals(args.db, request)
            else:
                result = apply_human_decisions(args.db, request, human_authorized=args.human_approved)
        print(json.dumps(result))
        return 0
    except (OSError, ValueError, sqlite3.Error, RecursionError) as exc:
        print(f'Error: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
