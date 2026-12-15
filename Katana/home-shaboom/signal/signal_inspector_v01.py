"""The Signal Inspector v0.1: examine an existing Collector staging batch.

Usage: python3 signal_inspector_v01.py BATCH --report NEW_REPORT.json
Reads staging files only. Creates one report; never copies or modifies sources.
"""

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import io
import itertools
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys


VERSION = '0.1'
TEXT_SUFFIXES = {'.txt', '.md', '.markdown', '.rst', '.log', '.py', '.sh',
                 '.bash', '.js', '.css', '.html'}
STRUCTURED_SUFFIXES = {'.json', '.jsonl', '.csv', '.tsv'}
# Separate from Collector rules: paragraph support, heading support and a
# dominance margin, rather than one point per matching Collector regex.
DOMAINS = {
    'Linux': {'linux', 'bazzite', 'ubuntu', 'fedora', 'systemd', 'flatpak', 'ostree', 'kscreen'},
    'Hardware': {'keyboard', 'pairing', 'bluetooth', 'peripheral', 'bios', 'ryzen', 'cpu', 'ram'},
    'AI': {'llm', 'ollama', 'inference', 'embeddings', 'pretrained', 'models', 'training', 'tokens'},
    'Audio': {'audio', 'recording', 'reaper', 'pipewire', 'jack', 'guitar', 'microphone', 'latency'},
}
COMMAND = re.compile(r'^\s*(?:\$\s+|#!\s*/|(?:sudo|systemctl|flatpak|bluetoothctl|'
                     r'kscreen-doctor|git|python3?|nano|export)\s+)')
PROMPT_SECTION = re.compile(r'^\s*(TASK|RULES|SOURCE DOCUMENT|INSTRUCTIONS):', re.I)
URL = re.compile(r'https?://[^\s<>"\x27)]+')


def finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError('Nonfinite JSON number: ' + value)
    return number


def reject_constant(value):
    raise ValueError('Invalid JSON constant: ' + value)


def parse_json(text):
    return json.loads(text, parse_float=finite_float, parse_constant=reject_constant)


def safe_relative(value):
    if not isinstance(value, str) or not value or '\\' in value:
        raise ValueError('Expected a nonempty POSIX relative file path')
    path = PurePosixPath(value)
    if (path.is_absolute() or Path(value).drive or '..' in path.parts
            or path.as_posix() != value or value == '.'):
        raise ValueError('Unsafe or noncanonical relative path: ' + value)
    return value


def file_signature(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def read_file(root, relative, limit):
    """Hash all bytes, retain at most limit bytes, and reject links/special files."""
    relative = safe_relative(relative)
    path = root
    for part in PurePosixPath(relative).parts:
        path = path / part
        if path.is_symlink():
            raise ValueError('Symbolic links are not accepted: ' + str(path))
    if root.is_symlink():
        raise ValueError('Symbolic link file root is not accepted')
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError('Not a regular staged file')
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
                         | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0))
    with os.fdopen(descriptor, 'rb') as stream:
        if file_signature(os.fstat(stream.fileno())) != file_signature(before):
            raise ValueError('File changed while opening')
        digest = hashlib.sha256()
        retained = bytearray()
        size = 0
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
            size += len(block)
            if len(retained) < limit:
                retained.extend(block[:limit - len(retained)])
        if (file_signature(os.fstat(stream.fileno())) != file_signature(before)
                or file_signature(path.lstat()) != file_signature(before)):
            raise ValueError('File changed while reading')
    return digest.hexdigest(), size, bytes(retained)


def add_error(report, relative, stage, message, record=None):
    error = {'relative_path': relative, 'stage': stage, 'message': str(message)}
    report['errors'].append(error)
    if record is not None:
        record['errors'].append(error)
        record['human_review_reasons'].append(stage + ': ' + str(message))


def load_batch(batch, max_manifest_bytes):
    digest, size, raw = read_file(batch, 'manifest.json', max_manifest_bytes)
    if size > max_manifest_bytes:
        raise ValueError('Collector manifest exceeds --max-manifest-bytes')
    manifest = parse_json(raw.decode('utf-8'))
    if (not isinstance(manifest, dict) or manifest.get('report_version') != 2
            or manifest.get('mode') != 'collect'
            or manifest.get('tool') != "Shane's Clerical Chaos Collector"
            or not isinstance(manifest.get('files'), list)):
        raise ValueError('Expected a Collector collect-mode report_version 2 manifest')
    # Preserve a serializable original snapshot. No category or classification
    # evidence is read until compare_findings(), after independent examination.
    json.dumps({'collector': manifest}, allow_nan=False)
    return manifest, digest


def expected_files(manifest):
    expected = {}
    skipped = []
    for item in manifest['files']:
        if not isinstance(item, dict) or not isinstance(item.get('staging'), dict):
            raise ValueError('Collector file record lacks staging information')
        relative = safe_relative(item.get('relative_path'))
        if relative in expected or relative in skipped:
            raise ValueError('Duplicate manifest file path: ' + relative)
        if item['staging'].get('status') == 'not_selected':
            skipped.append(relative)
        else:
            expected[relative] = {
                'sha256': item.get('sha256'), 'size_bytes': item.get('size_bytes'),
                'staging_sha256': item['staging'].get('sha256'),
                'collector_copy_status': item['staging'].get('status'),
                'original_source_path': item.get('source_path'),
            }
    return expected, skipped


def actual_files(root, report):
    found = set()
    pending = [root]
    while pending:
        directory = pending.pop()
        try:
            if directory.is_symlink():
                raise ValueError('Symbolic link directory is not traversed')
            with os.scandir(directory) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(Path(entry.path))
                    else:
                        found.add(Path(entry.path).relative_to(root).as_posix())
        except (OSError, ValueError) as exc:
            add_error(report, str(directory), 'inventory', exc)
    return found


def classification(category, status, reason, evidence=None, confidence='limited'):
    return {'category': category, 'status': status, 'reason': reason,
            'confidence': confidence, 'evidence': evidence or [],
            'correctness_verified': False}


def classify_text(text):
    """Content only. No manifest, filename, provenance title, or Collector rules."""
    lines = [(number, line.strip()) for number, line in enumerate(text.splitlines(), 1) if line.strip()]
    commands = [(number, line) for number, line in lines if COMMAND.search(line)]
    sections = {match.group(1).upper() for _, line in lines
                for match in [PROMPT_SECTION.search(line)] if match}
    if (len(commands) >= 2 and len(commands) / max(len(lines), 1) >= 0.6) or len(sections) >= 2:
        return classification('Commands & Prompts', 'classified',
                              'Command-line density >= 60% with at least two lines, or two prompt sections',
                              [{'command_lines': [{'line': n, 'text': line[:200]} for n, line in commands[:10]],
                                'command_lines_total': len(commands), 'nonempty_lines': len(lines),
                                'prompt_sections': sorted(sections)}], 'moderate')
    paragraphs = [part for part in re.split(r'\n\s*\n', text) if part.strip()]
    heading = set(re.findall(r'\w+', lines[0][1].casefold())) if lines else set()
    scores = {}
    evidence = []
    for category, vocabulary in DOMAINS.items():
        support = []
        for number, paragraph in enumerate(paragraphs, 1):
            terms = sorted(set(re.findall(r'\w+', paragraph.casefold())) & vocabulary)
            if len(terms) >= 2:
                support.append({'paragraph': number, 'terms': terms, 'excerpt': paragraph[:200]})
        heading_terms = sorted(heading & vocabulary) if support else []
        scores[category] = len(support) + (2 if heading_terms else 0)
        if support:
            evidence.append({'category': category, 'supporting_paragraphs': len(support),
                             'examples': support[:5], 'heading_terms': heading_terms,
                             'score': scores[category]})
    ranked = sorted(scores, key=lambda category: (-scores[category], category))
    best, second = ranked[:2]
    if not scores[best]:
        return classification('OTHER', 'insufficient_evidence', 'No paragraph contains two distinct domain terms')
    if scores[best] == scores[second] or scores[best] < 1.5 * scores[second]:
        return classification('NEEDS_REVIEW', 'insufficient_evidence',
                              'Mixed topic support; no unique winner with 1.5x dominance', evidence)
    return classification(best, 'classified', 'Paragraph support plus heading weight; unique 1.5x winner',
                          evidence, 'moderate')


def string_values(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in string_values(item)]
    if isinstance(value, list):
        return [text for item in value for text in string_values(item)]
    return []


def examine_content(relative, raw, size, limit):
    suffix = PurePosixPath(relative).suffix.lower()
    for signature, hint in ((b'%PDF-', 'PDF'), (b'\x89PNG\r\n\x1a\n', 'PNG'),
                            (b'\xff\xd8\xff', 'JPEG'), (b'GIF8', 'GIF'),
                            (b'RIFF', 'RIFF container'), (b'OggS', 'Ogg container'),
                            (b'ID3', 'ID3-tagged media'), (b'PK\x03\x04', 'ZIP container')):
        if raw.startswith(signature):
            return {'status': 'analysis_deferred', 'signature_hint': hint,
                    'reason': 'Recognized header; no format-specific examiner'}, None, None
    if suffix not in TEXT_SUFFIXES | STRUCTURED_SUFFIXES:
        return {'status': 'analysis_deferred', 'reason': 'No format-specific examiner; suffix is a routing hint only'}, None, None
    if size > limit:
        return {'status': 'analysis_deferred', 'reason': 'Complete content exceeds text analysis limit'}, None, None
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        return {'status': 'analysis_deferred', 'reason': 'Unsupported text encoding'}, None, None
    if '\x00' in text:
        return {'status': 'analysis_deferred', 'reason': 'NUL-containing binary content'}, None, None
    content = {'status': 'examined', 'format': 'utf-8 text', 'characters': len(text),
               'lines': len(text.splitlines()), 'complete': True}
    data = None
    if suffix == '.json':
        data = parse_json(text)
        content.update(format='JSON', root_type=type(data).__name__)
        if isinstance(data, dict):
            content['top_level_keys'] = sorted(data)
        text = '\n\n'.join(string_values(data))
    elif suffix == '.jsonl':
        data = [parse_json(line) for line in text.splitlines() if line.strip()]
        content.update(format='JSONL', records=len(data))
        text = '\n\n'.join(string_values(data))
    elif suffix in {'.csv', '.tsv'}:
        rows = list(csv.reader(io.StringIO(text, newline=''),
                               delimiter='\t' if suffix == '.tsv' else ',', strict=True))
        widths = {len(row) for row in rows if row}
        if len(widths) > 1:
            raise ValueError('Inconsistent column counts in delimited table')
        content.update(format='TSV' if suffix == '.tsv' else 'CSV', rows=len(rows),
                       columns=next(iter(widths), 0))
        text = '\n\n'.join(' '.join(row) for row in rows)
    if relative.endswith('.source.json'):
        if not isinstance(data, dict) or any(not isinstance(data.get(key), str) or not data[key].strip()
                                             for key in ('document_id', 'title', 'source_url')):
            raise ValueError('Provenance sidecar requires nonempty document_id, title and source_url strings')
        content['provenance'] = data
    # Validate the values before embedding them in an output report.
    json.dumps({'files': [{'content': content}]}, allow_nan=False)
    return content, text, data


def inspect_one(root, relative, expectation, report, limit):
    record = {'relative_path': relative, 'staged_path': str(root / relative),
              'original_source_path': expectation.get('original_source_path'),
              'integrity': {'status': 'pending', 'expected_sha256': expectation['sha256']},
              'content': {'status': 'not_examined'},
              'inspector_classification': classification('NEEDS_REVIEW', 'integrity_failure',
                                                       'Integrity has not been established', confidence='none'),
              'provenance': None, 'errors': [], 'human_review_reasons': []}
    report['files'].append(record)
    digest = expectation['sha256']
    if not isinstance(digest, str) or not re.fullmatch(r'[0-9a-fA-F]{64}', digest):
        record['integrity']['status'] = 'invalid_expectation'
        add_error(report, relative, 'integrity', 'Missing or invalid expected SHA-256', record)
        return None, None
    try:
        actual, size, raw = read_file(root, relative, limit)
        record['integrity'].update(actual_sha256=actual, size_bytes=size)
        stage_hash = expectation.get('staging_sha256')
        if (actual != digest.lower() or (stage_hash is not None and stage_hash != actual)
                or (expectation['size_bytes'] is not None and expectation['size_bytes'] != size)):
            record['integrity']['status'] = 'hash_or_size_mismatch'
            raise ValueError('Staged bytes or manifest hash/size claims disagree')
        record['integrity']['status'] = 'verified'
    except FileNotFoundError as exc:
        record['integrity']['status'] = 'missing'
        add_error(report, relative, 'integrity', exc, record)
        return None, None
    except (OSError, ValueError) as exc:
        if record['integrity']['status'] == 'pending':
            record['integrity']['status'] = 'unreadable_or_unsafe'
        add_error(report, relative, 'integrity', exc, record)
        return None, None
    if expectation['collector_copy_status'] != 'verified':
        add_error(report, relative, 'collector_copy_status',
                  'Collector did not mark this copy verified; independent bytes were checked', record)
    try:
        content, text, data = examine_content(relative, raw, size, limit)
        record['content'] = content
        if content['status'] == 'analysis_deferred':
            record['inspector_classification'] = classification('NEEDS_REVIEW', 'analysis_deferred',
                                                               content['reason'], confidence='none')
        elif relative.endswith('.source.json'):
            record['inspector_classification'] = classification('OTHER', 'classified',
                'Parsed provenance record; not treated as the document body',
                [{'format': 'JSON provenance', 'fields': sorted(data)}])
        else:
            record['inspector_classification'] = classify_text(text)
        if record['inspector_classification']['status'] != 'classified':
            record['human_review_reasons'].append(record['inspector_classification']['reason'])
        return text, data
    except (ValueError, csv.Error, RecursionError) as exc:
        record['content'] = {'status': 'malformed_content', 'reason': str(exc)}
        record['inspector_classification'] = classification('NEEDS_REVIEW', 'insufficient_evidence',
                                                           'Content parsing failed', confidence='none')
        add_error(report, relative, 'content', exc, record)
        return None, None


def relationships(report, texts, parsed):
    records = {record['relative_path']: record for record in report['files']}
    hashes = {}
    for relative, record in records.items():
        if record['integrity']['status'] == 'verified':
            hashes.setdefault(record['integrity']['actual_sha256'], []).append(relative)
    report['exact_duplicates'] = [{'sha256': digest, 'files': sorted(paths),
                                   'evidence': 'Independently computed staged-byte hashes'}
                                  for digest, paths in sorted(hashes.items()) if len(paths) > 1]
    bodies = {relative: text for relative, text in texts.items() if not relative.endswith('.source.json')}
    lines = {relative: {' '.join(re.findall(r'\w+', line.casefold())) for line in text.splitlines()
                       if len(re.findall(r'\w+', line)) >= 6} for relative, text in bodies.items()}
    urls = {relative: {url.rstrip('.,;:') for url in URL.findall(text)} for relative, text in bodies.items()}
    for left, right in itertools.combinations(sorted(bodies), 2):
        common = lines[left] & lines[right]
        denominator = min(len(lines[left]), len(lines[right]))
        score = len(common) / denominator if denominator else 0.0
        if (len(common) >= 2 and score >= 0.3
                and records[left]['integrity']['actual_sha256'] != records[right]['integrity']['actual_sha256']):
            report['possible_overlaps'].append({'files': [left, right], 'shared_lines': len(common),
                'shorter_document_line_coverage': score, 'examples': sorted(common)[:5],
                'assessment': 'Tentative relationship based on literal normalized lines; no semantic claim'})
        shared_urls = urls[left] & urls[right]
        if shared_urls:
            report['relationships'].append({'kind': 'shared_explicit_url', 'files': [left, right],
                'evidence': sorted(shared_urls), 'assessment': 'Direct URL occurrence; topical relationship is tentative'})
    identities = {}
    for relative, record in records.items():
        if relative.endswith('.source.json') or record['integrity']['status'] != 'verified':
            continue
        sidecar = str(PurePosixPath(relative).with_suffix('.source.json'))
        if sidecar not in records:
            record['provenance'] = {'status': 'absent', 'expected_relative_path': sidecar}
            continue
        metadata_record = records[sidecar]
        if (metadata_record['integrity']['status'] != 'verified'
                or metadata_record['content']['status'] != 'examined' or sidecar not in parsed):
            record['provenance'] = {'status': 'unavailable', 'relative_path': sidecar}
            add_error(report, relative, 'provenance', 'Associated sidecar did not pass integrity and content checks', record)
            continue
        metadata = parsed[sidecar]
        record['provenance'] = {'status': 'examined', 'relative_path': sidecar,
                                'sha256': metadata_record['integrity']['actual_sha256'], 'metadata': metadata,
                                'limitation': 'Identity claims read from local bytes; remote authenticity not checked'}
        identities.setdefault(metadata['document_id'], []).append(relative)
        report['relationships'].append({'kind': 'provenance_for', 'files': [relative, sidecar],
                                        'evidence': 'Matching stem and independently checked provenance JSON'})
    for identity, paths in sorted(identities.items()):
        if len(paths) > 1:
            report['relationships'].append({'kind': 'shared_source_identity', 'files': sorted(paths),
                'document_id': identity, 'assessment': 'Same declared identity; not proof of duplicate content'})


def compare_findings(report, manifest, unchanged):
    """First access to Collector classifications, after all independent findings."""
    original = {item['relative_path']: item for item in manifest['files']}
    for record in report['files']:
        collector = original.get(record['relative_path'])
        record['collector_findings'] = ({key: collector.get(key) for key in (
            'category', 'classification_reason', 'classification_evidence',
            'classification_verification', 'analysis_status', 'errors')} if collector is not None else None)
        own = record['inspector_classification']
        if record['integrity']['status'] != 'verified':
            outcome = 'integrity_failure'
        elif not unchanged:
            outcome = 'collector_manifest_changed'
        elif (record['content']['status'] == 'examined'
              and isinstance(record['content'].get('provenance'), dict)):
            outcome = 'not_applicable_provenance'
        elif own['status'] == 'analysis_deferred':
            outcome = 'analysis_deferred'
        elif own['status'] != 'classified' or collector is None or not isinstance(collector.get('category'), str):
            outcome = 'insufficient_evidence'
        else:
            outcome = 'agreement' if own['category'] == collector['category'] else 'disagreement'
        record['comparison'] = {'outcome': outcome, 'agreement_proves_correctness': False}
        if outcome not in {'agreement', 'not_applicable_provenance'}:
            record['human_review_reasons'].append('Comparison: ' + outcome)
        record['human_review_required'] = bool(record['human_review_reasons'])


def inspect_batch(batch, manifest, manifest_hash, limit, manifest_limit):
    expected, skipped = expected_files(manifest)
    root = batch / 'files'
    report = {'tool': 'The Signal Inspector', 'version': VERSION, 'report_version': 1,
        'started_at': datetime.now(timezone.utc).isoformat(),
        'source_batch': {'path': str(batch), 'collector_manifest': str(batch / 'manifest.json'),
                         'collector_manifest_sha256': manifest_hash, 'batch_name': manifest.get('batch_name')},
        'methods': {'classification': 'paragraph-domain-v1', 'domain_terms': {k: sorted(v) for k, v in DOMAINS.items()},
                    'command_density': 0.6, 'paragraph_min_distinct_terms': 2, 'heading_weight': 2,
                    'dominance_margin': 1.5, 'overlap': 'At least 2 shared normalized lines of 6+ words; shorter-line coverage >= 0.3'},
        'parameters': {'max_text_bytes': limit, 'max_manifest_bytes': manifest_limit},
        'not_selected_by_collector': skipped, 'unexpected_batch_entries': [],
        'files': [], 'errors': [], 'exact_duplicates': [],
        'possible_overlaps': [], 'relationships': []}
    try:
        for entry in sorted(batch.iterdir()):
            if entry.name not in {'files', 'manifest.json'}:
                report['unexpected_batch_entries'].append(entry.name)
                add_error(report, entry.name, 'batch_inventory', 'Unexpected batch entry; not examined')
    except OSError as exc:
        add_error(report, str(batch), 'batch_inventory', exc)
    texts, parsed = {}, {}
    for relative, expectation in sorted(expected.items()):
        text, data = inspect_one(root, relative, expectation, report, limit)
        if text is not None:
            texts[relative] = text
        if data is not None:
            parsed[relative] = data
    for relative in sorted(actual_files(root, report) - set(expected)):
        record = {'relative_path': relative, 'staged_path': str(root / relative),
                  'integrity': {'status': 'unexpected'}, 'content': {'status': 'not_examined'},
                  'inspector_classification': classification('NEEDS_REVIEW', 'integrity_failure',
                                                           'No expected staged-file identity', confidence='none'),
                  'provenance': None, 'human_review_reasons': [], 'errors': []}
        report['files'].append(record)
        add_error(report, relative, 'inventory', 'Unexpected file; content was not trusted or examined', record)
    relationships(report, texts, parsed)
    unchanged = False
    try:
        current_hash, _, _ = read_file(batch, 'manifest.json', 0)
        unchanged = current_hash == manifest_hash
        if not unchanged:
            raise ValueError('Collector manifest changed during inspection; comparisons withheld')
    except (OSError, ValueError) as exc:
        add_error(report, 'manifest.json', 'manifest_stability', exc)
    report['source_batch']['collector_manifest_unchanged'] = unchanged
    compare_findings(report, manifest, unchanged)
    report['files'].sort(key=lambda item: item['relative_path'])
    report['finished_at'] = datetime.now(timezone.utc).isoformat()
    report['deferred_operations'] = [{'relative_path': r['relative_path'], 'reason': r['content'].get('reason')}
                                     for r in report['files'] if r['content']['status'] == 'analysis_deferred']
    report['summary'] = {'files': len(report['files']),
        'integrity_verified': sum(r['integrity']['status'] == 'verified' for r in report['files']),
        'content_examined': sum(r['content']['status'] == 'examined' for r in report['files']),
        'analysis_deferred': len(report['deferred_operations']),
        'human_review_required': sum(r['human_review_required'] for r in report['files']), 'errors': len(report['errors'])}
    report['status'] = ('completed_with_errors' if report['errors'] else
                        'completed_with_review' if report['summary']['human_review_required'] else 'complete')
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('batch', type=Path, help='Existing Collector batch with files/ and manifest.json')
    parser.add_argument('--report', type=Path, required=True, help='New JSON report outside the batch')
    parser.add_argument('--max-text-bytes', type=int, default=2 * 1024 * 1024)
    parser.add_argument('--max-manifest-bytes', type=int, default=32 * 1024 * 1024)
    args = parser.parse_args(argv)
    try:
        if args.max_text_bytes < 1 or args.max_manifest_bytes < 1:
            raise ValueError('Byte limits must be positive')
        batch = args.batch.resolve(strict=True)
        if not batch.is_dir():
            raise ValueError('Batch must be a directory')
        manifest, digest = load_batch(batch, args.max_manifest_bytes)
        expected_files(manifest)  # Reject malformed path/record structure before reserving output.
        destination = args.report.resolve()
        protected = [batch]
        for key in ('input_root', 'backup_root'):
            if isinstance(manifest.get(key), str):
                protected.append(Path(manifest[key]).resolve())
        if any(destination == root or root in destination.parents or destination in root.parents for root in protected):
            raise ValueError('Report must be outside the staging batch, original Inbox and Backup Bin')
        # Reserve only the explicitly requested report. Never create output folders.
        with destination.open('x', encoding='utf-8') as output:
            report = inspect_batch(batch, manifest, digest, args.max_text_bytes, args.max_manifest_bytes)
            json.dump(report, output, ensure_ascii=True, indent=2, allow_nan=False)
            output.write('\n')
            output.flush()
            os.fsync(output.fileno())
        print(json.dumps({'report': str(destination), 'status': report['status'], **report['summary']}))
        return 1 if report['errors'] else 0
    except (OSError, ValueError, csv.Error, RecursionError) as exc:
        print(f'Error: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
