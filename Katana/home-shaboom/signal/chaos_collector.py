"""Shane's Clerical Chaos Collector v0.1 (Python standard library only)."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import itertools
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import uuid


VERSION = '0.1'
CATEGORIES = {'Linux', 'Hardware', 'AI', 'Audio', 'Commands & Prompts',
              'OTHER', 'NEEDS_REVIEW'}
DEFAULT_RULES = Path(__file__).with_name('chaos_collector_rules.json')


def fingerprint(info):
    return {'device': info.st_dev, 'inode': info.st_ino,
            'size': info.st_size, 'mtime_ns': info.st_mtime_ns,
            'ctime_ns': info.st_ctime_ns}


@contextmanager
def source_stream(path, expected=None):
    """Open regular files only; reject symlinks and detect ordinary changes."""
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError('Not a regular file; symbolic links and special files are skipped')
    initial = fingerprint(before)
    if expected is not None and initial != expected:
        raise ValueError('Source changed since inventory')
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
                         | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0))
    with os.fdopen(descriptor, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError('Opened source is not a regular file')
        if fingerprint(os.fstat(stream.fileno())) != initial:
            raise ValueError('Source changed while opening')
        yield stream, initial
        if (fingerprint(os.fstat(stream.fileno())) != initial
                or fingerprint(path.lstat()) != initial):
            raise ValueError('Source changed while reading')


def hash_stream(stream):
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b''):
        digest.update(block)
    return digest.hexdigest()


def reject_json_constant(value):
    raise ValueError(f'Invalid JSON numeric constant: {value}')


def finite_json_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f'Nonfinite JSON number: {value}')
    return number


def load_rules(path):
    raw = path.read_bytes()
    rules = json.loads(raw.decode('utf-8'), parse_constant=reject_json_constant,
                       parse_float=finite_json_float)
    if not isinstance(rules, dict) or rules.get('version') != 1:
        raise ValueError('Rules must be an object with version 1')
    extensions = rules.get('text_extensions')
    if (not isinstance(extensions, list) or not extensions
            or any(not isinstance(item, str) or not item.startswith('.')
                   or item != item.lower() for item in extensions)):
        raise ValueError('text_extensions must contain lowercase dotted suffixes')
    categories = rules.get('categories')
    if not isinstance(categories, dict) or set(categories) != CATEGORIES:
        raise ValueError('Rules must define exactly the seven documented categories')
    compiled = {}
    for category, patterns in categories.items():
        if not isinstance(patterns, list) or any(not isinstance(p, str) for p in patterns):
            raise ValueError(f'{category}: patterns must be a list of regular expressions')
        if len(patterns) != len(set(patterns)):
            raise ValueError(f'{category}: duplicate patterns')
        compiled[category] = [(p, re.compile(p, re.IGNORECASE | re.MULTILINE)) for p in patterns]
    if categories['OTHER'] or categories['NEEDS_REVIEW']:
        raise ValueError('OTHER and NEEDS_REVIEW are reserved fallback categories')
    return rules, compiled, hashlib.sha256(raw).hexdigest()


def classify(text, metadata, compiled):
    # Only descriptive metadata is used, never paths or filenames.
    descriptors = {key: metadata[key] for key in ('title', 'description', 'tags')
                   if key in metadata}
    payload = text + '\n' + json.dumps(descriptors, ensure_ascii=False)
    evidence = []
    scores = {}
    for category, patterns in compiled.items():
        hits = []
        for pattern, expression in patterns:
            match = expression.search(payload)
            if match:
                hits.append({'pattern': pattern, 'matched_text': match.group(0)})
        scores[category] = len(hits)
        if hits:
            evidence.append({'category': category, 'matches': hits})
    highest = max(scores.values(), default=0)
    winners = [category for category, score in scores.items() if score == highest and score]
    if not winners:
        return 'OTHER', 'No classification rule matched', evidence
    if len(winners) != 1:
        return 'NEEDS_REVIEW', 'Equal highest rule scores: ' + ', '.join(sorted(winners)), evidence
    return winners[0], 'Unique highest score (one point per matching rule)', evidence


def shingles(text):
    words = re.findall(r'\w+', text.casefold())
    return {tuple(words[i:i + 3]) for i in range(len(words) - 2)}


def add_error(report, path, stage, message, record=None):
    error = {'path': str(path), 'stage': stage, 'message': str(message)}
    report['errors'].append(error)
    if record is not None:
        record['errors'].append(error)


def walk_files(root, report):
    pending = [root]
    while pending:
        directory = pending.pop()
        try:
            with os.scandir(directory) as entries:
                children = sorted(entries, key=lambda entry: entry.name)
            for entry in children:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(Path(entry.path))
                    else:
                        yield Path(entry.path)
                except OSError as exc:
                    add_error(report, entry.path, 'walk', exc)
                    yield Path(entry.path)
        except OSError as exc:
            add_error(report, directory, 'walk', exc)


def inventory(root, report, rules, compiled, max_text_bytes):
    text_sets = {}
    for path in walk_files(root, report):
        relative = path.relative_to(root).as_posix()
        record = {'filename': path.name, 'source_path': str(path),
                  'relative_path': relative, 'extension': path.suffix.lower(),
                  'size_bytes': None, 'sha256': None, 'fingerprint': None,
                  'content_type': 'unsupported', 'text_complete': False,
                  'analysis_status': 'pending',
                  'category': 'NEEDS_REVIEW', 'classification_reason': 'Content unavailable',
                  'classification_verification': 'not_independently_verified',
                  'classification_evidence': [], 'source_metadata': None,
                  'metadata_path': None, 'metadata_sha256': None, 'metadata_status': 'absent',
                  'errors': [], 'backup': {
                      'status': 'not_attempted' if report.get('mode') == 'collect' else 'not_requested'},
                  'staging': {
                      'status': 'not_attempted' if report.get('mode') == 'collect' else 'not_requested'}}
        report['files'].append(record)
        try:
            sidecar = path.with_suffix('.source.json') if not path.name.endswith('.source.json') else None
            if sidecar is not None and (sidecar.exists() or sidecar.is_symlink()):
                record['metadata_path'] = str(sidecar)
            record['size_bytes'] = path.lstat().st_size
            with source_stream(path) as (stream, initial):
                digest = hash_stream(stream)
            record['sha256'] = digest
            record['fingerprint'] = initial
            record['size_bytes'] = initial['size']
            metadata = {}
            if record['metadata_path'] is not None:
                try:
                    with source_stream(sidecar) as (stream, _):
                        raw_metadata = stream.read(max_text_bytes + 1)
                    record['metadata_sha256'] = hashlib.sha256(raw_metadata).hexdigest()
                    if len(raw_metadata) > max_text_bytes:
                        record['metadata_sha256'] = None  # No full hash for a limited read.
                        raise ValueError('Metadata exceeds configured analysis limit')
                    metadata = json.loads(raw_metadata.decode('utf-8'),
                                          parse_constant=reject_json_constant,
                                          parse_float=finite_json_float)
                    if not isinstance(metadata, dict):
                        raise ValueError('Source metadata must be a JSON object')
                    # Check serializability at the same nesting depth as the manifest.
                    json.dumps({'files': [{'source_metadata': metadata}]}, allow_nan=False)
                    record['source_metadata'] = metadata
                    record['metadata_status'] = 'parsed'
                except (OSError, ValueError, RecursionError) as exc:
                    add_error(report, sidecar, 'metadata', exc, record)
                    record['metadata_status'] = 'invalid'
                    record['classification_reason'] = 'Invalid or unreadable source metadata'
            record['analysis_status'] = 'deferred_to_verifier'
            if record['extension'] not in rules['text_extensions']:
                record['classification_reason'] = 'Unsupported content type; analysis deferred'
                continue
            record['content_type'] = 'text/utf-8 candidate (not yet decoded)'
            if record['size_bytes'] > max_text_bytes:
                record['classification_reason'] = 'Text exceeds configured analysis limit; analysis deferred'
                continue
            with source_stream(path, record['fingerprint']) as (stream, _):
                raw = stream.read(max_text_bytes + 1)
                if len(raw) > max_text_bytes:
                    raise ValueError('Text exceeds configured analysis limit')
                if hashlib.sha256(raw).hexdigest() != record['sha256']:
                    raise ValueError('Source content changed since hashing')
            try:
                text = raw.decode('utf-8')
            except UnicodeDecodeError:
                record['classification_reason'] = 'Unsupported text encoding; analysis deferred'
                continue
            if '\x00' in text:
                record['classification_reason'] = 'Binary content with NUL bytes; analysis deferred'
                continue
            record['content_type'] = 'text/utf-8'
            record['text_complete'] = True
            text_sets[relative] = shingles(text)
            if record['metadata_status'] == 'invalid':
                record['analysis_status'] = 'failed'
                continue
            category, reason, evidence = classify(text, metadata, compiled)
            record.update(category=category, classification_reason=reason,
                          classification_evidence=evidence, analysis_status='analyzed')
        except (OSError, ValueError) as exc:
            record['analysis_status'] = 'failed'
            add_error(report, path, 'read', exc, record)
    report['files'].sort(key=lambda record: record['relative_path'])
    return text_sets


def comparisons(report, text_sets, threshold, min_shared):
    groups = {}
    for record in report['files']:
        if record['sha256'] is not None and record['fingerprint'] is not None:
            groups.setdefault(record['sha256'], []).append(record['relative_path'])
    report['exact_duplicates'] = [{'sha256': digest, 'files': paths}
                                  for digest, paths in sorted(groups.items()) if len(paths) > 1]
    hashes = {record['relative_path']: record['sha256'] for record in report['files']}
    for left, right in itertools.combinations(sorted(text_sets), 2):
        if hashes[left] == hashes[right]:
            continue
        first, second = text_sets[left], text_sets[right]
        common = first & second
        union = first | second
        score = len(common) / len(union) if union else 0.0
        if len(common) >= min_shared and score >= threshold:
            report['possible_overlaps'].append({
                'files': [left, right], 'jaccard_score': score,
                'shared_trigrams': len(common), 'union_trigrams': len(union),
                'shared_examples': [' '.join(item) for item in sorted(common)[:10]],
                'interpretation': 'Lexical similarity only; not a semantic or duplicate judgment'})


def selected_files(root, report, selected):
    known = {record['relative_path'] for record in report['files']}
    unknown = set(selected) - known
    if unknown:
        raise ValueError('Selected paths not inventoried (use exact relative paths): ' + ', '.join(sorted(unknown)))
    chosen = set(selected) if selected else known.copy()
    for record in report['files']:
        if record['relative_path'] in chosen and record['metadata_path'] is not None:
            companion = Path(record['metadata_path']).relative_to(root).as_posix()
            if companion not in known:
                raise ValueError(f'Associated metadata was not inventoried: {companion}')
            chosen.add(companion)
    return chosen


def copy_batch(root, output_root, report, selected, kind, batch_name):
    """Make independent, verified Inbox copies for staging or backup."""
    output_root.mkdir(parents=True, exist_ok=True)
    run_dir = output_root / batch_name
    run_dir.mkdir()  # Exclusive creation; never reuse another run's files.
    report[kind + '_run_directory'] = str(run_dir)
    files_dir = run_dir / 'files' if kind == 'staging' else run_dir
    if kind == 'staging':
        files_dir.mkdir()
        report['staging_manifest'] = str(run_dir / 'manifest.json')
    for record in report['files']:
        relative = record['relative_path']
        if relative not in selected:
            record[kind] = {'status': 'not_selected'}
            continue
        destination = files_dir / Path(relative)
        record[kind] = {'status': 'failed', 'destination': str(destination)}
        try:
            if record['sha256'] is None or record['fingerprint'] is None:
                raise ValueError('No reliable inventory hash; source not copied')
            destination.parent.mkdir(parents=True, exist_ok=True)
            with source_stream(root / relative, record['fingerprint']) as (source, _):
                with destination.open('xb') as target:
                    copied = hashlib.sha256()
                    for block in iter(lambda: source.read(1024 * 1024), b''):
                        target.write(block)
                        copied.update(block)
                    target.flush()
                    os.fsync(target.fileno())
                if copied.hexdigest() != record['sha256']:
                    raise ValueError('Source hash changed during copying')
            with destination.open('rb') as target:
                verified = hash_stream(target)
            if verified != record['sha256']:
                raise ValueError(f'{kind} verification hash mismatch')
            record[kind].update(status='verified', sha256=verified)
        except (OSError, ValueError) as exc:
            # Keep failed copies identifiable in the report; never remove originals.
            add_error(report, root / relative, kind, exc, record)
            record[kind]['error'] = str(exc)


def outside_input(path, root, label):
    if paths_overlap(path, root):
        raise ValueError(f'{label} must not overlap the Inbox')


def paths_overlap(first, second):
    return first == second or first in second.parents or second in first.parents


def finish_report(report):
    report['finished_at'] = datetime.now(timezone.utc).isoformat()
    report['status'] = 'complete' if not report['errors'] else 'completed_with_errors'
    report['summary'] = {
        'files': len(report['files']),
        'categories': {category: sum(record['category'] == category for record in report['files'])
                       for category in sorted(CATEGORIES)},
        'duplicate_groups': len(report['exact_duplicates']),
        'possible_overlaps': len(report['possible_overlaps']),
        'errors': len(report['errors']),
        'verified_backups': sum(record['backup']['status'] == 'verified' for record in report['files']),
        'verified_staging_copies': sum(record['staging']['status'] == 'verified' for record in report['files'])}


def write_manifest(report, output):
    json.dump(report, output, ensure_ascii=True, indent=2, allow_nan=False)
    output.write('\n')
    output.flush()
    os.fsync(output.fileno())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('inspect', 'collect'))
    parser.add_argument('input', type=Path)
    parser.add_argument('--report', type=Path, required=True, help='New JSON report path outside input')
    parser.add_argument('--backup', type=Path, help='Explicit Backup Bin directory (required for collect)')
    parser.add_argument('--staging', type=Path, help='Separate Mode 2 staging directory (required for collect)')
    parser.add_argument('--select', action='append', default=[], metavar='RELATIVE_PATH',
                        help='Collect only these exact relative paths; repeat as needed. Default: all files')
    parser.add_argument('--rules', type=Path, default=DEFAULT_RULES)
    parser.add_argument('--max-text-bytes', type=int, default=2 * 1024 * 1024)
    parser.add_argument('--similarity-threshold', type=float, default=0.5)
    parser.add_argument('--min-shared-trigrams', type=int, default=5)
    args = parser.parse_args(argv)
    try:
        root = args.input.resolve(strict=True)
        if not root.is_dir():
            raise ValueError('Input must be a directory')
        if args.mode == 'collect' and (args.backup is None or args.staging is None):
            raise ValueError('collect requires --backup and --staging')
        if args.mode == 'inspect' and args.select:
            raise ValueError('inspect does not accept --select')
        if (args.max_text_bytes < 1 or args.min_shared_trigrams < 1
                or not 0 < args.similarity_threshold <= 1):
            raise ValueError('Analysis limits must be positive; similarity threshold must be in (0, 1]')
        report_path = args.report.resolve()
        outside_input(report_path, root, 'Report')
        backup_root = args.backup.resolve() if args.backup is not None else None
        staging_root = args.staging.resolve() if args.staging is not None else None
        for destination, label in ((backup_root, 'Backup Bin'), (staging_root, 'Staging')):
            if destination is not None:
                outside_input(destination, root, label)
                if report_path == destination or report_path in destination.parents:
                    raise ValueError('Report file cannot be an output directory or its ancestor')
        if backup_root is not None and staging_root is not None and paths_overlap(backup_root, staging_root):
            raise ValueError('Staging and Backup Bin must not overlap')
        rules_path = args.rules.resolve(strict=True)
        rules, compiled, rules_hash = load_rules(rules_path)
        report = {'tool': "Shane's Clerical Chaos Collector", 'version': VERSION,
                  'report_version': 2, 'mode': args.mode, 'input_root': str(root),
                  'backup_root': str(backup_root) if backup_root is not None else None,
                  'staging_root': str(staging_root) if staging_root is not None else None,
                  'staging_manifest': None,
                  'staging_manifest_status': 'not_attempted' if args.mode == 'collect' else 'not_requested',
                  'started_at': datetime.now(timezone.utc).isoformat(),
                  'rules_path': str(rules_path), 'rules_sha256': rules_hash, 'rules': rules,
                  'parameters': {'max_text_bytes': args.max_text_bytes,
                                 'similarity_threshold': args.similarity_threshold,
                                 'min_shared_trigrams': args.min_shared_trigrams,
                                 'selected_paths': args.select},
                  'similarity_method': 'Jaccard of unique Unicode-casefolded word trigrams; all eligible pairs',
                  'files': [], 'exact_duplicates': [], 'possible_overlaps': [], 'errors': []}
        # Exclusive creation prevents overwriting a previous report or source file.
        with report_path.open('x', encoding='utf-8') as output:
            try:
                text_sets = inventory(root, report, rules, compiled, args.max_text_bytes)
                comparisons(report, text_sets, args.similarity_threshold, args.min_shared_trigrams)
                if args.mode == 'collect':
                    chosen = selected_files(root, report, args.select)
                    report['collected_paths'] = sorted(chosen)
                    batch_name = datetime.now().astimezone().strftime('%Y-%m-%d_%H%M%S') + '_' + uuid.uuid4().hex
                    report['batch_name'] = batch_name
                    for kind, destination in (('staging', staging_root), ('backup', backup_root)):
                        try:
                            copy_batch(root, destination, report, chosen, kind, batch_name)
                        except (OSError, ValueError) as exc:
                            add_error(report, destination, kind, exc)
                            if kind == 'staging' and report['staging_manifest'] is None:
                                report['staging_manifest_status'] = 'failed'
            except (OSError, ValueError) as exc:
                add_error(report, root, 'operation', exc)
            if report['staging_manifest'] is not None:
                report['staging_manifest_status'] = 'written'
                finish_report(report)
                try:
                    with Path(report['staging_manifest']).open('x', encoding='utf-8') as manifest:
                        write_manifest(report, manifest)
                except (OSError, ValueError) as exc:
                    report['staging_manifest_status'] = 'failed'
                    add_error(report, report['staging_manifest'], 'staging_manifest', exc)
            finish_report(report)
            write_manifest(report, output)
        print(json.dumps({'report': str(report_path), 'status': report['status'], **report['summary']}))
        return 1 if report['errors'] else 0
    except (OSError, ValueError, re.error, RecursionError) as exc:
        print(f'Error: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
