"""Source-linked local catalog. No model calls or automatic classification.

Examples:
  python signal_catalog_v01.py --db /tmp/signal.db import pilot-01 pilot-02
  python signal_catalog_v01.py --db /tmp/signal.db get DOCUMENT_ID
  python signal_catalog_v01.py --db /tmp/signal.db search keyboard
  python signal_catalog_v01.py --db /tmp/signal.db tag DOCUMENT_ID hardware
  python signal_catalog_v01.py --db /tmp/signal.db search-tag hardware

Imports reject existing IDs rather than replacing records or their manual tags.
Search uses Unicode casefolded literal substrings; tag lookup uses casefolded
exact matches. JSON output preserves all stored text, including whitespace.
"""

import argparse
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import sys


class CatalogError(Exception):
    """An explicit input or catalog validation failure."""


SCHEMA = {
    'documents': '''CREATE TABLE documents (
        document_id TEXT PRIMARY KEY, title TEXT NOT NULL,
        source_url TEXT NOT NULL, source_path TEXT NOT NULL,
        body TEXT NOT NULL)''',
    'tags': '''CREATE TABLE tags (
        document_id TEXT NOT NULL REFERENCES documents(document_id),
        tag TEXT NOT NULL, PRIMARY KEY (document_id, tag))''',
}


def validate_schema(connection, allow_empty=False):
    """Accept the v0.1 schema, ignoring only SQL whitespace and case.

    Reject extra application objects, including triggers that could change the
    effect of writes. SQLite's internal primary-key indexes are also checked.
    An empty schema may be initialized by import, without migrating anything.
    """
    objects = list(connection.execute(
        'SELECT type, name, tbl_name, sql FROM sqlite_master'))
    if not objects and allow_empty:
        return
    expected = {('table', name) for name in SCHEMA}
    expected.update({('index', 'sqlite_autoindex_documents_1'),
                     ('index', 'sqlite_autoindex_tags_1')})
    if {(row[0], row[1]) for row in objects} != expected:
        raise CatalogError('Incompatible catalog schema: unexpected or missing objects')
    for kind, name, table, sql in objects:
        if kind == 'table':
            normalized = ''.join((sql or '').split()).casefold()
            expected_sql = ''.join(SCHEMA[name].split()).casefold()
            if normalized != expected_sql:
                raise CatalogError(f'Incompatible catalog schema: {name}')
        elif sql is not None or table != name[len('sqlite_autoindex_'):-2]:
            raise CatalogError(f'Incompatible catalog index: {name}')


def preflight_existing(database, allow_empty=False):
    """Inspect an existing file through a read-only connection before writing."""
    uri = Path(database).resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        validate_schema(connection, allow_empty=allow_empty)


def read_batch(directories):
    records = []
    seen = set()
    errors = []
    for directory in directories:
        pilot = Path(directory)
        if not pilot.is_dir():
            errors.append(f"Missing pilot directory: {pilot}")
            continue
        metadata_paths = sorted(pilot.glob('*.source.json'))
        if len(metadata_paths) != 1:
            errors.append(f"{pilot}: expected exactly one .source.json; found {len(metadata_paths)}")
            continue
        metadata_path = metadata_paths[0]
        source = metadata_path.with_name(metadata_path.name[:-len('.source.json')] + '.txt')
        if source.name.startswith(('qwen-', 'signal-')) or source.name in {'report.txt'}:
            errors.append(f"{pilot}: reserved artifact name cannot be a source: {source.name}")
            continue
        try:
            metadata = json.loads(metadata_path.read_text(encoding='utf-8'))
            fields = ('document_id', 'title', 'source_url')
            if not isinstance(metadata, dict) or any(
                not isinstance(metadata.get(field), str) or not metadata[field].strip()
                for field in fields
            ):
                raise CatalogError('metadata requires nonempty string document_id, title, source_url')
            if not source.is_file():
                raise CatalogError(f'missing source pair: {source}')
            # Decode bytes directly to avoid newline translation or truncation.
            body = source.read_bytes().decode('utf-8')
            doc_id = metadata['document_id']
            if doc_id in seen:
                raise CatalogError(f'duplicate document ID in batch: {doc_id}')
            seen.add(doc_id)
            records.append((doc_id, metadata['title'], metadata['source_url'],
                            str(source.resolve()), body))
        except (OSError, UnicodeError, ValueError, CatalogError) as exc:
            errors.append(f'{metadata_path}: {exc}')
    if errors:
        raise CatalogError('\n'.join(errors))
    return records


def import_batch(database, directories):
    records = read_batch(directories)
    existing = Path(database).exists()
    if existing:
        preflight_existing(database, allow_empty=True)
    # Existing paths must remain existing; do not recreate one removed after preflight.
    target = Path(database).resolve().as_uri() + '?mode=rw' if existing else database
    with closing(sqlite3.connect(target, uri=existing)) as connection, connection:
        connection.execute('PRAGMA foreign_keys = ON')
        connection.execute('BEGIN IMMEDIATE')
        # Recheck under the write lock, before any schema or record changes.
        validate_schema(connection, allow_empty=True)
        for sql in SCHEMA.values():
            connection.execute(sql.replace('CREATE TABLE ', 'CREATE TABLE IF NOT EXISTS ', 1))
        duplicates = [record[0] for record in records if connection.execute(
            'SELECT 1 FROM documents WHERE document_id = ?', (record[0],)
        ).fetchone()]
        if duplicates:
            raise CatalogError('Duplicate document IDs already in catalog: ' + ', '.join(duplicates))
        connection.executemany('INSERT INTO documents VALUES (?, ?, ?, ?, ?)', records)
    return len(records)


@contextmanager
def open_existing(database, writable=False):
    if writable:
        preflight_existing(database)
    mode = 'rw' if writable else 'ro'
    with closing(sqlite3.connect(
        Path(database).resolve().as_uri() + f'?mode={mode}', uri=True
    )) as connection, connection:
        connection.row_factory = sqlite3.Row
        if writable:
            connection.execute('PRAGMA foreign_keys = ON')
            connection.execute('BEGIN IMMEDIATE')
        validate_schema(connection)
        yield connection


def get_records(connection, doc_id=None, query=None, tag=None):
    if doc_id is not None:
        rows = connection.execute('SELECT * FROM documents WHERE document_id = ?', (doc_id,))
    else:
        rows = connection.execute('SELECT * FROM documents ORDER BY document_id')
    result = []
    for row in rows:
        record = dict(row)
        record['tags'] = [item[0] for item in connection.execute(
            'SELECT tag FROM tags WHERE document_id = ? ORDER BY tag', (row['document_id'],))]
        if query is not None and not any(query.casefold() in record[field].casefold()
                                         for field in ('title', 'body')):
            continue
        if tag is not None and not any(tag.casefold() == value.casefold() for value in record['tags']):
            continue
        result.append(record)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--db', required=True, help='Explicit SQLite database path')
    commands = parser.add_subparsers(dest='command', required=True)
    importer = commands.add_parser('import', help='Atomically import explicitly selected pilots')
    importer.add_argument('pilots', nargs='+')
    getter = commands.add_parser('get', help='Retrieve by exact document ID')
    getter.add_argument('document_id')
    search = commands.add_parser('search', help='Literal case-insensitive title/body search')
    search.add_argument('query')
    tagger = commands.add_parser('tag', help='Add one or more manually supplied tags')
    tagger.add_argument('document_id')
    tagger.add_argument('tags', nargs='+')
    tag_search = commands.add_parser('search-tag', help='Case-insensitive exact tag search')
    tag_search.add_argument('tag')
    args = parser.parse_args(argv)
    try:
        if args.command == 'import':
            print(json.dumps({'imported': import_batch(args.db, args.pilots)}))
            return 0
        with open_existing(args.db, writable=args.command == 'tag') as connection:
            if args.command == 'tag':
                if any(not tag.strip() for tag in args.tags):
                    raise CatalogError('Tags must not be blank')
                if not connection.execute('SELECT 1 FROM documents WHERE document_id = ?',
                                          (args.document_id,)).fetchone():
                    raise CatalogError(f'Document ID not found: {args.document_id}')
                connection.executemany('INSERT OR IGNORE INTO tags VALUES (?, ?)',
                                       [(args.document_id, tag) for tag in args.tags])
                result = get_records(connection, doc_id=args.document_id)
            elif args.command == 'get':
                result = get_records(connection, doc_id=args.document_id)
                if not result:
                    raise CatalogError(f'Document ID not found: {args.document_id}')
            elif args.command == 'search':
                result = get_records(connection, query=args.query)
            else:
                result = get_records(connection, tag=args.tag)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (CatalogError, sqlite3.Error, OSError) as exc:
        print(f'Error: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
