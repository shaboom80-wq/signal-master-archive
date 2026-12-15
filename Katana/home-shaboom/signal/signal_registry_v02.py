"""Version-2-compatible Stage 3A ingest path; never upgrades automatically.

The accepted v0.1 implementation supplies all manifest validation, IDs, legacy
findings, and ingest/idempotence logic unchanged. New databases start at v1.
"""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

import signal_registry_v01 as legacy
from signal_governance_v01 import require_v2


def ingest(database, collector_path, inspector_path):
    database = Path(database).resolve()
    collector_path, inspector_path = Path(collector_path).resolve(), Path(inspector_path).resolve()
    collector, collector_raw, collector_hash = legacy.read_manifest(collector_path)
    inspector, inspector_raw, inspector_hash = legacy.read_manifest(inspector_path)
    batch, run_id, rows = legacy.prepare_import(collector, inspector, collector_hash, inspector_hash)
    protected = [collector_path, inspector_path]
    for key in ('input_root', 'backup_root', 'staging_root', 'staging_run_directory'):
        if isinstance(collector.get(key), str):
            protected.append(Path(collector[key]).resolve())
    if any(database == path or path in database.parents or database in path.parents for path in protected):
        raise ValueError('Registry must be separate from input manifests, Inbox, staging and Backup Bin')
    with closing(sqlite3.connect(str(database))) as connection, connection:
        connection.execute('PRAGMA foreign_keys = ON')
        connection.execute('PRAGMA recursive_triggers = ON')
        connection.execute('BEGIN IMMEDIATE')
        if connection.execute('PRAGMA user_version').fetchone()[0] == 2:
            require_v2(connection)
        else:
            legacy.initialize_schema(connection)
        return legacy.save_import(connection, batch, run_id, rows,
                                  (collector_path, collector_raw, collector_hash),
                                  (inspector_path, inspector_raw, inspector_hash))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, required=True)
    parser.add_argument('--collector', type=Path, required=True)
    parser.add_argument('--inspector', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(ingest(args.db, args.collector, args.inspector)))
        return 0
    except (OSError, ValueError, sqlite3.Error, RecursionError) as exc:
        print(f'Error: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
